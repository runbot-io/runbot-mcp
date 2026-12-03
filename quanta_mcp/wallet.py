"""The user's x402 wallet: key storage and signing (agent-native plan 3.8, PRD P9).

**The key stays on the user's machine.** It is read from the OS keychain
(the ``keyring`` library: macOS Keychain, Windows Credential Locker, the Secret
Service on a Linux desktop) under service ``runbot-mcp``, user
``x402-wallet`` (a key stored by a pre-1.0 ``quanta-mcp`` under service
``quanta-mcp`` is still read). Where no keychain exists (a headless Linux box),
the user chooses a file explicitly with ``RUNBOT_WALLET_KEY_FILE``: it must be mode
0600 and owned by the user, or the plugin refuses to read it. There is no
silent fallback from the keychain to a file.

The key is loaded for one signature and dropped. It is never logged, never
put in a tool result, a receipt or an error message, and never sent: only the
signed authorisation leaves the machine, to the research service, which
stores no wallet (PRD §17.1).

**What may be signed** (:func:`check_requirement`): the ``exact`` and ``upto``
schemes, USDC on Base mainnet (``eip155:8453``) or Base Sepolia
(``eip155:84532``), whichever the service's 402 asks for. Mainnet is refused
only when the user sets ``RUNBOT_WALLET_TESTNET_ONLY=true``. Any other network
or asset is refused. Signing goes through the upstream x402 SDK
(``x402[evm]==2.15.0``, the version the S2 spike measured, #3190), and the
signed payload is checked again BEFORE it is sent (:func:`signed_facts`): the
amount signed must be exactly the amount the limits approved (the price for
``exact``, the ceiling for ``upto``), to the requested recipient, within the
allowed validity.

The x402 SDK and ``eth_account`` are imported lazily, inside the signing
call: the hosted MCP endpoint imports ``quanta_mcp.server`` and never signs.

CLI (``runbot-mcp-wallet``): ``set-key`` (hidden prompt; ``--generate`` makes a
new key), ``address``, ``status``, ``receipts``. A key is never an argument.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import logging
import os
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from quanta_mcp.settings import setting

SCHEME_EXACT, SCHEME_UPTO = "exact", "upto"
SCHEMES = (SCHEME_EXACT, SCHEME_UPTO)
X402_VERSION = 2

KEYRING_SERVICE = "runbot-mcp"
#: Where a pre-1.0 ``quanta-mcp`` stored the key: still read, never written.
LEGACY_KEYRING_SERVICE = "quanta-mcp"
KEYRING_USER = "x402-wallet"

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_KEY_RE = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")
_UINT_RE = re.compile(r"^[0-9]{1,78}$")

# The SDK logs typed-data domains and messages (the payer's address) at INFO /
# DEBUG; nothing of a payment belongs in the MCP client's log.
logging.getLogger("x402").setLevel(logging.WARNING)


@dataclass(frozen=True)
class Network:
    id: str
    chain_id: int
    asset: str
    asset_name: str
    asset_version: str
    mainnet: bool


BASE_SEPOLIA = Network("eip155:84532", 84532, "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "USDC", "2", False)
BASE_MAINNET = Network("eip155:8453", 8453, "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "USD Coin", "2", True)
NETWORKS = {n.id: n for n in (BASE_SEPOLIA, BASE_MAINNET)}


class WalletError(RuntimeError):
    """The wallet cannot sign (no key, bad key file, SDK missing). The message
    never contains the key."""


class PaymentRefused(ValueError):
    """A payment requirement this plugin will not sign. Nothing was signed."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def as_result(self) -> dict:
        return {"error": self.code, "message": self.message + " Nothing was signed and nothing was paid."}


def is_address(value: Any) -> bool:
    return isinstance(value, str) and _ADDRESS_RE.fullmatch(value) is not None


def _uint(value: Any) -> Optional[int]:
    text = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return int(text) if _UINT_RE.fullmatch(text) else None


def check_requirement(req: Any, *, allow_mainnet: bool, max_validity_s: Optional[int]) -> Network:
    """The network of a ``PaymentRequirements`` dict this plugin may sign, or
    :class:`PaymentRefused`. Pure: nothing is signed here."""
    if not isinstance(req, dict):
        raise PaymentRefused("payment_unreadable", "The service's payment requirement is not an object.")
    scheme = req.get("scheme")
    if scheme not in SCHEMES:
        raise PaymentRefused("scheme_not_supported", f"The payment scheme {scheme!r} is not supported "
                                                     "(exact and upto only).")
    network = NETWORKS.get(req.get("network"))
    if network is None:
        raise PaymentRefused("network_not_allowed", f"The network {req.get('network')!r} is not allowed "
                                                    "(Base mainnet and Base Sepolia only).")
    if network.mainnet and allow_mainnet is not True:
        raise PaymentRefused("mainnet_refused", f"{network.id} is a MAINNET (real money). The user set "
                                                "RUNBOT_WALLET_TESTNET_ONLY=true, so it is refused.")
    asset = req.get("asset")
    if not (isinstance(asset, str) and asset.lower() == network.asset.lower()):
        raise PaymentRefused("asset_not_allowed", f"Only USDC is paid on {network.id}.")
    extra = req.get("extra") if isinstance(req.get("extra"), dict) else {}
    if extra.get("name") != network.asset_name or extra.get("version") != network.asset_version:
        raise PaymentRefused("asset_not_allowed", f"The token domain is not {network.id}'s USDC.")
    if not is_address(req.get("payTo")):
        raise PaymentRefused("payment_unreadable", "The payment recipient is not an address.")
    amount = _uint(req.get("amount"))
    if amount is None or amount <= 0:
        raise PaymentRefused("payment_unreadable", "The payment amount is not a positive integer.")
    timeout = req.get("maxTimeoutSeconds")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise PaymentRefused("payment_unreadable", "The payment validity is not a positive number of seconds.")
    if max_validity_s is not None and timeout > max_validity_s:
        raise PaymentRefused("validity_too_long", f"The service asks for an authorisation valid {timeout} s; the "
                                                  f"user allows at most {max_validity_s} s "
                                                  "(RUNBOT_WALLET_MAX_VALIDITY_S).")
    if scheme == SCHEME_UPTO and not is_address(extra.get("facilitatorAddress")):
        raise PaymentRefused("payment_unreadable", "An upto payment names no facilitator address.")
    return network


@dataclass(frozen=True)
class SignedFacts:
    """What a signed payload commits to, read back from the payload itself."""
    scheme: str
    amount: int
    pay_to: str
    valid_before: int


def signed_facts(scheme: str, inner: dict) -> SignedFacts:
    """Read the signed amount, recipient and deadline from the SDK's payload.
    Raises :class:`WalletError` when the payload has an unexpected shape."""
    if isinstance(inner.get("authorization"), dict) and scheme == SCHEME_EXACT:
        auth = inner["authorization"]
        amount, to, before = _uint(auth.get("value")), auth.get("to"), _uint(auth.get("validBefore"))
    elif isinstance(inner.get("permit2Authorization"), dict):
        auth = inner["permit2Authorization"]
        permitted = auth.get("permitted") if isinstance(auth.get("permitted"), dict) else {}
        witness = auth.get("witness") if isinstance(auth.get("witness"), dict) else {}
        amount, to, before = _uint(permitted.get("amount")), witness.get("to"), _uint(auth.get("deadline"))
    else:
        raise WalletError("the signed payload has no authorisation for its scheme")
    if amount is None or before is None or not is_address(to):
        raise WalletError("the signed payload is malformed")
    return SignedFacts(scheme, amount, to, before)


@dataclass(frozen=True)
class Signed:
    header: str
    facts: SignedFacts

    def __repr__(self) -> str:  # the header is a bearer of value: never in a repr
        return f"Signed(scheme={self.facts.scheme!r}, amount={self.facts.amount})"


def _backend_name(backend: Any) -> str:
    return f"{type(backend).__module__}.{type(backend).__name__}"


def _is_refused(backend: Any) -> bool:
    name = _backend_name(backend)
    return name.startswith("keyring.backends.fail.") or (
        name.startswith("keyrings.alt.") and "plaintext" in type(backend).__name__.lower())


def refused_backend(keyring_module: Any) -> Optional[str]:
    """The name of the active keyring backend when it is the ``fail`` backend
    or a ``keyrings.alt`` plaintext file, else ``None``. A chainer is refused
    only when every backend it chains is."""
    get = getattr(keyring_module, "get_keyring", None)
    if get is None:
        return None
    backend = get()
    chained = getattr(backend, "backends", None)
    if isinstance(chained, (list, tuple)) and chained:
        return _backend_name(backend) if all(_is_refused(b) for b in chained) else None
    return _backend_name(backend) if _is_refused(backend) else None


class KeyStore:
    """The OS keychain, or an explicit 0600 file. Never both, never silently."""

    def __init__(self, key_file: Optional[Path] = None, *, keyring_module: Any = None):
        self.key_file = Path(key_file).expanduser() if key_file else None
        self._keyring = keyring_module

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "KeyStore":
        env = os.environ if env is None else env
        return cls(setting(env, "WALLET_KEY_FILE"))

    def __repr__(self) -> str:
        return f"KeyStore({self.where()})"

    def _kr(self):
        if self._keyring is None:
            try:
                import keyring
            except ImportError:
                raise WalletError("the keyring library is not installed (pip install 'runbot-mcp[wallet]'), "
                                  "or set RUNBOT_WALLET_KEY_FILE to a mode-600 file") from None
            self._keyring = keyring
        refused = refused_backend(self._keyring)
        if refused:
            raise WalletError(f"the keyring backend {refused} is not an OS keychain (it stores nothing or stores "
                              "in clear); set RUNBOT_WALLET_KEY_FILE to a mode-600 file instead")
        return self._keyring

    def where(self) -> str:
        return f"file {self.key_file}" if self.key_file else f"OS keychain ({KEYRING_SERVICE}/{KEYRING_USER})"

    def _check_file(self) -> None:
        assert self.key_file is not None
        try:
            st = self.key_file.stat()
        except FileNotFoundError:
            raise WalletError(f"no wallet key file at {self.key_file}: run runbot-mcp-wallet set-key") from None
        if not stat.S_ISREG(st.st_mode):
            raise WalletError(f"{self.key_file} is not a regular file")
        if st.st_mode & 0o077:
            raise WalletError(f"{self.key_file} is readable by others: chmod 600 it (the key is not read)")
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise WalletError(f"{self.key_file} is not owned by this user (the key is not read)")

    def load(self) -> str:
        if self.key_file is not None:
            self._check_file()
            key = self.key_file.read_text().strip()
        else:
            kr = self._kr()
            try:
                key = kr.get_password(KEYRING_SERVICE, KEYRING_USER) \
                    or kr.get_password(LEGACY_KEYRING_SERVICE, KEYRING_USER)
            except Exception as exc:  # noqa: BLE001 — keyring raises per-backend types; reported, never hidden
                raise WalletError(f"the OS keychain cannot be read ({type(exc).__name__}); on a machine without "
                                  "one, set RUNBOT_WALLET_KEY_FILE to a mode-600 file") from None
            if not key:
                raise WalletError("no wallet key in the OS keychain: run runbot-mcp-wallet set-key")
        if not _KEY_RE.fullmatch(key):
            raise WalletError(f"the wallet key in {self.where()} is not a 32-byte hex private key")
        return key

    def store(self, key: str) -> None:
        key = key.strip()
        if not _KEY_RE.fullmatch(key):
            raise WalletError("not a 32-byte hex private key")
        if self.key_file is not None:
            self.key_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.key_file.parent, prefix=".wallet-", suffix=".tmp")
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(key + "\n")
                os.replace(tmp, self.key_file)
            except BaseException:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
                raise
            return
        kr = self._kr()
        try:
            kr.set_password(KEYRING_SERVICE, KEYRING_USER, key)
        except Exception as exc:  # noqa: BLE001 — keyring raises per-backend types; reported, never hidden
            raise WalletError(f"the OS keychain cannot be written ({type(exc).__name__}); on a machine without "
                              "one, set RUNBOT_WALLET_KEY_FILE to a mode-600 file") from None


def _account(key: str):
    try:
        from eth_account import Account
    except ImportError:
        raise WalletError("signing needs the wallet extra: pip install 'runbot-mcp[wallet]'") from None
    try:
        return Account.from_key(key)
    except Exception:  # noqa: BLE001 — eth_account error text may quote the key: replaced, not hidden
        raise WalletError("the stored wallet key is not a valid private key") from None


def _rpc_chain_id(rpc_url: str) -> int:
    import httpx
    r = httpx.post(rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}, timeout=15,
                   headers={"user-agent": "runbot-mcp-wallet"})
    return int(r.json()["result"], 16)


class Wallet:
    """Signs one x402 payment requirement with the user's key."""

    def __init__(self, keys: KeyStore, *, rpc_url: Optional[str] = None):
        self.keys = keys
        #: Optional: lets the SDK read the Permit2 allowance and sign the
        #: facilitator-sponsored EIP-2612 permit for ``upto`` (no ETH needed).
        self.rpc_url = rpc_url

    def __repr__(self) -> str:
        return f"Wallet({self.keys.where()})"

    def address(self) -> str:
        return _account(self.keys.load()).address

    def sign(self, req: dict, network: Network, *, resource: Optional[dict] = None,
             extensions: Optional[dict] = None, max_validity_s: Optional[int], now: Optional[float] = None) -> Signed:
        """Sign ``req`` (already passed by :func:`check_requirement`). The
        signed payload is read back and must commit to exactly ``req``'s amount
        and recipient, within ``max_validity_s`` (``None``: the requirement's own
        ``maxTimeoutSeconds``); otherwise nothing is returned."""
        try:
            from x402.mechanisms.evm.exact import ExactEvmClientScheme
            from x402.mechanisms.evm.signers import (
                EthAccountSigner,
                EthAccountSignerWithRPC,
            )
            from x402.mechanisms.evm.upto import UptoEvmClientScheme
            from x402.schemas import PaymentPayload, PaymentRequirements, ResourceInfo
        except ImportError:
            raise WalletError("signing needs the wallet extra: pip install 'runbot-mcp[wallet]'") from None
        model = PaymentRequirements.model_validate(req)
        acct = _account(self.keys.load())
        if self.rpc_url:
            if _rpc_chain_id(self.rpc_url) != network.chain_id:
                raise WalletError(f"RUNBOT_WALLET_RPC_URL is not a {network.id} RPC")
            signer: Any = EthAccountSignerWithRPC(acct, self.rpc_url)
            exts = extensions if isinstance(extensions, dict) else None
        else:
            signer, exts = EthAccountSigner(acct), None
        del acct
        if model.scheme == SCHEME_UPTO:
            inner = UptoEvmClientScheme(signer).create_payment_payload(model, exts)
        else:
            inner = ExactEvmClientScheme(signer).create_payment_payload(model, exts)
        del signer
        ext = inner.pop("__extensions", None)
        facts = signed_facts(model.scheme, inner)
        now = time.time() if now is None else now
        if facts.amount != int(req["amount"]):
            raise WalletError("the signed amount differs from the approved amount: not sent")
        if facts.pay_to.lower() != req["payTo"].lower():
            raise WalletError("the signed recipient differs from the requested one: not sent")
        bound = max_validity_s if max_validity_s is not None else int(req["maxTimeoutSeconds"])
        if facts.valid_before > now + bound + 60:
            raise WalletError("the signed validity is longer than the user allows: not sent")
        for sponsored in (ext or {}).values():
            info = sponsored.get("info") if isinstance(sponsored, dict) else None
            value = info.get("value", info.get("amount")) if isinstance(info, dict) else None
            if value is not None and _uint(value) is not None and int(value) > facts.amount:
                raise WalletError("a sponsored approval exceeds the signed ceiling: not sent")
        res = ResourceInfo.model_validate(resource) if isinstance(resource, dict) and resource.get("url") else None
        payload = PaymentPayload(x402_version=X402_VERSION, payload=inner, accepted=model, extensions=ext,
                                 resource=res)
        wire = payload.model_dump(mode="json", by_alias=True, exclude_none=True)
        header = base64.b64encode(json.dumps(wire, separators=(",", ":")).encode()).decode()
        return Signed(header, facts)


# --------------------------------------------------------------------------- CLI


def _short(address: str) -> str:
    return address[:6] + "…" + address[-4:]


def main(argv: Optional[list[str]] = None) -> int:
    from quanta_mcp.limits import Budget, Limits, LimitsConfigError
    from quanta_mcp.receipts import ReceiptError, ReceiptStore, default_dir

    parser = argparse.ArgumentParser(prog="runbot-mcp-wallet", description="The runbot-mcp x402 wallet.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sk = sub.add_parser("set-key", help="store the wallet key (hidden prompt; never an argument)")
    sk.add_argument("--generate", action="store_true", help="create a NEW key instead of typing one")
    ad = sub.add_parser("address", help="the wallet's address (to fund it)")
    ad.add_argument("--full", action="store_true", help="print the whole address")
    sub.add_parser("status", help="where the key is, the limits and what was spent")
    sub.add_parser("receipts", help="the local payment receipts")
    args = parser.parse_args(argv)
    keys = KeyStore.from_env()
    try:
        if args.cmd == "set-key":
            if args.generate:
                from eth_account import Account
                key = Account.create().key.hex()
            else:
                key = getpass.getpass("wallet private key (hex, hidden): ")
            keys.store(key)
            del key
            print(f"stored in {keys.where()}; address {_short(Wallet(keys).address())}")
            return 0
        if args.cmd == "address":
            address = Wallet(keys).address()
            print(address if args.full else _short(address))
            return 0
        store = ReceiptStore(default_dir())
        if args.cmd == "status":
            budget = Budget(Limits.from_env(), store.spent_since)
            print(json.dumps({"key": keys.where(), "receipts": str(store.dir), **budget.view()}, indent=2))
            return 0
        for r in store.all():
            print(json.dumps({k: r.get(k) for k in ("created_at", "tool", "job_id", "state", "amount_signed_usd",
                                                    "amount_settled_atomic", "transaction", "network")}))
        return 0
    except (WalletError, LimitsConfigError, ReceiptError) as exc:
        print(f"runbot-mcp-wallet: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
