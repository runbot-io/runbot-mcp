"""The user's x402 wallet: key storage and signing (agent-native plan 3.8, PRD P9).

**The key stays on the user's machine.** It is read from the OS keychain
(the ``keyring`` library: macOS Keychain, Windows Credential Locker, the Secret
Service on a Linux desktop) under service ``runbot-mcp``, user
``x402-wallet`` (a key stored by a pre-1.0 ``quanta-mcp`` under service
``quanta-mcp`` is still read). Where no keychain exists (a headless Linux box),
the user chooses a file explicitly with ``RUNBOT_WALLET_KEY_FILE``: on POSIX it
must be mode 0600 and owned by the user, or the plugin refuses to read it (on
Windows the mode bits say nothing and the file's ACL rules:
:mod:`quanta_mcp.files`). There is no silent fallback from the keychain to a file.

The key is loaded for one signature and dropped. It is never logged, never
put in a tool result, a receipt or an error message, and never sent: only the
signed authorisation leaves the machine, to the research service, which
stores no wallet (PRD §17.1).

**What may be signed** (:func:`check_requirement`): the ``exact`` scheme
(:data:`SIGNABLE_SCHEMES`; ``upto`` is coded but off until the service offers
it, #3694 n8), USDC on Base mainnet (``eip155:8453``) or Base Sepolia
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
new key), ``ack``, ``address``, ``status``, ``receipts``. A key is never an argument.
``set-key`` never replaces a stored key silently: with a key already there it
prints that key's address and stops, unless ``--replace`` (#3694 B1).

**The legal acknowledgement** (#3389 A3): ``set-key`` prints the legal notice
and stores the key only once the user types the confirmation word; ``ack``
does the same without touching the key (a key file written by hand, or a new
notice version). The record ``{version, at}`` is stored beside the key
(keychain entry ``runbot-mcp/x402-wallet-legal-ack``, or ``<key file>.legal-ack.json``
mode 600), and a paid research call without an acknowledgement of the notice
in force is refused locally (:mod:`quanta_mcp.research`). The confirmation
word is read from a terminal only: piped input is refused (#3694 m5), so an
assistant running a shell command cannot type it for the user. Still a
reminder, not a control: anything that skips this CLI skips it.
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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from quanta_mcp.files import readable_by_others, write_private
from quanta_mcp.settings import setting

SCHEME_EXACT, SCHEME_UPTO = "exact", "upto"
SCHEMES = (SCHEME_EXACT, SCHEME_UPTO)
#: The schemes this plugin signs (#3694 n8): ``exact`` only. ``upto`` (Permit2)
#: stays coded and tested, but off until the service sells it (expert.ask):
#: a scheme nobody offers is attack surface, not a feature.
SIGNABLE_SCHEMES: tuple[str, ...] = (SCHEME_EXACT,)
X402_VERSION = 2

KEYRING_SERVICE = "runbot-mcp"
#: Where a pre-1.0 ``quanta-mcp`` stored the key: still read, never written.
LEGACY_KEYRING_SERVICE = "quanta-mcp"
KEYRING_USER = "x402-wallet"
#: Beside the key in the keychain: the user's acknowledgement of the legal
#: notice (#3389 A3), ``{"version", "at"}`` as JSON. Not a secret.
KEYRING_ACK_USER = "x402-wallet-legal-ack"
#: Beside a key FILE: ``<key file>`` + this suffix, mode 600 like the key.
ACK_FILE_SUFFIX = ".legal-ack.json"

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


class NoKeyError(WalletError):
    """No key is stored at all (no key file, nothing in the keychain): the
    wallet is not set up, as opposed to a key that cannot be read."""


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
    if scheme not in SIGNABLE_SCHEMES:
        raise PaymentRefused("scheme_not_supported", f"The payment scheme {scheme!r} is not supported "
                                                     f"(this plugin signs {', '.join(SIGNABLE_SCHEMES)} only).")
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
            raise NoKeyError(f"no wallet key file at {self.key_file}: run runbot-mcp-wallet set-key") from None
        if not stat.S_ISREG(st.st_mode):
            raise WalletError(f"{self.key_file} is not a regular file")
        if readable_by_others(st):  # POSIX bits only: Windows reports 0o666 for any file (quanta_mcp.files)
            raise WalletError(f"{self.key_file} is readable by others: chmod 600 it (the key is not read)")
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise WalletError(f"{self.key_file} is not owned by this user (the key is not read)")

    def load(self) -> str:
        if self.key_file is not None:
            self._check_file()
            key = self.key_file.read_text(encoding="utf-8").strip()
        else:
            kr = self._kr()
            try:
                key = kr.get_password(KEYRING_SERVICE, KEYRING_USER) \
                    or kr.get_password(LEGACY_KEYRING_SERVICE, KEYRING_USER)
            except Exception as exc:  # noqa: BLE001 — keyring raises per-backend types; reported, never hidden
                raise WalletError(f"the OS keychain cannot be read ({type(exc).__name__}); on a machine without "
                                  "one, set RUNBOT_WALLET_KEY_FILE to a mode-600 file") from None
            if not key:
                raise NoKeyError("no wallet key in the OS keychain: run runbot-mcp-wallet set-key")
        if not _KEY_RE.fullmatch(key):
            raise WalletError(f"the wallet key in {self.where()} is not a 32-byte hex private key")
        return key

    # ------------------------------------------- legal acknowledgement (A3)
    def ack_where(self) -> str:
        if self.key_file is not None:
            return f"file {self._ack_file()}"
        return f"OS keychain ({KEYRING_SERVICE}/{KEYRING_ACK_USER})"

    def _ack_file(self) -> Path:
        assert self.key_file is not None
        return self.key_file.with_name(self.key_file.name + ACK_FILE_SUFFIX)

    def load_ack(self) -> Optional[dict]:
        """The stored acknowledgement, ``None`` when there is none or it is not
        a JSON object. Raises :class:`WalletError` when the store cannot be
        read at all (a keychain error, an unreadable file)."""
        if self.key_file is not None:
            try:
                text = self._ack_file().read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise WalletError(f"{self._ack_file()} cannot be read ({type(exc).__name__})") from None
        else:
            kr = self._kr()
            try:
                text = kr.get_password(KEYRING_SERVICE, KEYRING_ACK_USER)
            except Exception as exc:  # noqa: BLE001 — keyring raises per-backend types; reported, never hidden
                raise WalletError(f"the OS keychain cannot be read ({type(exc).__name__})") from None
            if not text:
                return None
        try:
            ack = json.loads(text)
        except ValueError:
            return None
        return ack if isinstance(ack, dict) else None

    def store_ack(self, record: dict) -> None:
        text = json.dumps(record, sort_keys=True)
        if self.key_file is not None:
            self.key_file.parent.mkdir(parents=True, exist_ok=True)
            write_private(self._ack_file(), text + "\n", prefix=".legal-ack-")
            return
        kr = self._kr()
        try:
            kr.set_password(KEYRING_SERVICE, KEYRING_ACK_USER, text)
        except Exception as exc:  # noqa: BLE001 — keyring raises per-backend types; reported, never hidden
            raise WalletError(f"the OS keychain cannot be written ({type(exc).__name__}); on a machine without "
                              "one, set RUNBOT_WALLET_KEY_FILE to a mode-600 file") from None

    def store(self, key: str) -> None:
        key = key.strip()
        if not _KEY_RE.fullmatch(key):
            raise WalletError("not a 32-byte hex private key")
        if self.key_file is not None:
            self.key_file.parent.mkdir(parents=True, exist_ok=True)
            write_private(self.key_file, key + "\n", prefix=".wallet-")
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


#: ``balanceOf(address)`` selector (ERC-20).
_BALANCE_OF = "0x70a08231"


def _rpc(rpc_url: str, method: str, params: list) -> Any:
    """One JSON-RPC call. Raises :class:`WalletError` naming what failed, never
    the URL (an RPC URL often carries the provider's API key)."""
    import httpx
    try:
        r = httpx.post(rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=15,
                       headers={"user-agent": "runbot-mcp-wallet"})
        body = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise WalletError(f"RUNBOT_WALLET_RPC_URL did not answer {method} ({type(exc).__name__})") from None
    if not isinstance(body, dict) or "result" not in body:
        raise WalletError(f"RUNBOT_WALLET_RPC_URL refused {method} (HTTP {r.status_code})")
    return body["result"]


def _hex_int(value: Any, what: str) -> int:
    try:
        return int(value, 16)
    except (TypeError, ValueError):
        raise WalletError(f"RUNBOT_WALLET_RPC_URL answered an unreadable {what}") from None


def _rpc_chain_id(rpc_url: str) -> int:
    """The chain id ``rpc_url`` serves; :class:`WalletError` naming what failed
    when it does not answer (#3694 m8: it was a bare ``KeyError``)."""
    return _hex_int(_rpc(rpc_url, "eth_chainId", []), "chain id")


#: #3694 m8: the next step when the optional RPC fails while signing.
RPC_NEXT_STEP = ("retry, or unset RUNBOT_WALLET_RPC_URL in the plugin's registration (an exact payment is signed "
                 "without it; the RPC only reads the balance)")


def rpc_network(rpc_url: str) -> Network:
    """The network ``rpc_url`` serves, among the ones this plugin pays on."""
    chain_id = _rpc_chain_id(rpc_url)
    for network in NETWORKS.values():
        if network.chain_id == chain_id:
            return network
    raise WalletError(f"RUNBOT_WALLET_RPC_URL serves chain {chain_id}, not a network this plugin pays on "
                      f"({', '.join(NETWORKS)})")


def usdc_balance_atomic(rpc_url: str, network: Network, address: str) -> int:
    """The USDC balance of ``address`` on ``network``, in atomic units (6 decimals)."""
    if not is_address(address):
        raise WalletError("not an address")
    data = _BALANCE_OF + address[2:].lower().rjust(64, "0")
    return _hex_int(_rpc(rpc_url, "eth_call", [{"to": network.asset, "data": data}, "latest"]), "balance")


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
            try:
                chain_id = _rpc_chain_id(self.rpc_url)
            except WalletError as exc:
                raise WalletError(f"{exc}: {RPC_NEXT_STEP}") from None
            if chain_id != network.chain_id:
                raise WalletError(f"RUNBOT_WALLET_RPC_URL is not a {network.id} RPC: set a {network.id} RPC, or "
                                  "unset it")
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

#: Why ``status`` here can differ from ``quanta_wallet_status`` (#3423 M5): both
#: read the same RUNBOT_WALLET_* variables, each from its OWN environment.
SETTINGS_NOTE = ("this shell's environment. The MCP server reads the same RUNBOT_WALLET_* variables from its own "
                 "registration (the env block of its MCP config), which this command does not see: set them here "
                 "too, or ask quanta_wallet_status, to see what the server applies.")


def backup_line(keys: KeyStore) -> str:
    """#3472 row 5: after ``set-key --generate``, where the new key lives and
    how to back it up. Never the key itself: the user reads it from their own
    keychain app or key file (there is no export command)."""
    if keys.key_file is not None:
        how = f"it lives only in the file {keys.key_file}: copy that file somewhere safe and offline"
    else:
        how = (f"it lives only in your OS keychain (service {KEYRING_SERVICE}, account {KEYRING_USER}; this "
               "command has no export): open it with your keychain app (macOS Keychain Access, Windows Credential "
               "Manager, Seahorse on Linux) and keep a copy somewhere safe and offline")
    return f"BACK UP THIS KEY NOW: {how}. Losing the key loses the funds sent to this address."


def _short(address: str) -> str:
    # ASCII only: a Windows console (cp1252) shows an ellipsis character as garbage (#3423 M4).
    return address[:6] + "..." + address[-4:]


def _console_never_crashes() -> None:
    """A character the console cannot encode is replaced, never a crash (#3423 M4)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def _stdin_is_terminal() -> bool:
    """#3694 m5: the confirmation word and the key are typed by a person at a
    terminal, never piped (``echo agree | runbot-mcp-wallet ack``)."""
    stdin = sys.stdin
    try:
        return stdin is not None and stdin.isatty()
    except (AttributeError, ValueError, OSError):
        return False


NOT_A_TERMINAL = ("this command must be run by the user in a terminal: it reads the confirmation word (and a key) "
                  "typed at the keyboard, never from a pipe or a script. Nothing was stored")


def _existing_key(keys: KeyStore) -> Optional[str]:
    """#3694 B1: ``None`` when no key is stored, else what is there (the full
    address, or why the stored key cannot be read). Also tests the key store
    before anything else (#3694 m4): an unusable keychain raises here, before
    the notice is printed."""
    if keys.key_file is None:
        keys._kr()  # no usable OS keychain: WalletError now, not after "agree"
    try:
        key = keys.load()
    except NoKeyError:
        return None
    except WalletError as exc:
        return f"a key that cannot be read ({exc})"
    try:
        return f"address {_account(key).address}"
    finally:
        del key


def _confirm_notice() -> bool:
    """Print the full legal notice and read the confirmation word (#3389 A3).
    No terminal input (EOF) is a refusal."""
    from quanta_mcp import legal
    print(f"LEGAL NOTICE ({legal.NOTICE_VERSION})\n\n{legal.notice_full('en')}\n")
    try:
        typed = input(legal.ACK_PROMPT)
    except EOFError:
        typed = ""
    return legal.ack_confirmed(typed)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _store_ack(keys: KeyStore) -> str:
    from quanta_mcp import legal
    keys.store_ack(legal.ack_record(_now_iso()))
    return f"legal notice {legal.NOTICE_VERSION} acknowledged (stored in {keys.ack_where()})"


def _ack_view(keys: KeyStore) -> dict:
    from quanta_mcp import legal
    try:
        ack = keys.load_ack()
    except WalletError as exc:
        return {"current": False, "error": str(exc), "notice_version": legal.NOTICE_VERSION}
    return {"current": legal.ack_is_current(ack), "acknowledged_version": legal.ack_version(ack),
            "at": ack.get("at") if ack else None, "notice_version": legal.NOTICE_VERSION,
            "stored_in": keys.ack_where()}


def main(argv: Optional[list[str]] = None) -> int:
    from quanta_mcp import __version__
    from quanta_mcp.limits import Budget, Limits, LimitsConfigError, networks_for
    from quanta_mcp.receipts import ReceiptError, ReceiptStore, default_dir

    parser = argparse.ArgumentParser(prog="runbot-mcp-wallet", description="The runbot-mcp x402 wallet.")
    parser.add_argument("--version", "-V", action="version", version=f"runbot-mcp-wallet {__version__}")  # #3695 n2
    sub = parser.add_subparsers(dest="cmd", required=True)
    sk = sub.add_parser("set-key", help="store the wallet key (hidden prompt; never an argument)")
    sk.add_argument("--generate", action="store_true", help="create a NEW key instead of typing one")
    sk.add_argument("--replace", action="store_true",
                    help="replace a key already stored (its funds are lost unless that key is backed up)")
    sub.add_parser("ack", help="read the legal notice and acknowledge it (needed before a paid call)")
    ad = sub.add_parser("address", help="the wallet's address (to fund it)")
    ad.add_argument("--full", action="store_true", help="print the whole address")
    sub.add_parser("status", help="where the key is, the limits and what was spent")
    sub.add_parser("receipts", help="the local payment receipts")
    args = parser.parse_args(argv)
    _console_never_crashes()
    keys = KeyStore.from_env()
    try:
        if args.cmd in ("set-key", "ack") and not _stdin_is_terminal():
            print(f"runbot-mcp-wallet: {NOT_A_TERMINAL}", file=sys.stderr)
            return 2
        existing = None
        if args.cmd == "set-key":
            # #3694 B1 + m4: the key store is read BEFORE the notice; a key
            # already there is never replaced silently.
            existing = _existing_key(keys)
            if existing is not None and not args.replace:
                print(f"runbot-mcp-wallet: a wallet key is already stored in {keys.where()}: {existing}. "
                      "set-key would replace it, and the funds on that address are lost unless that key is "
                      "backed up. Nothing was changed. To keep using it, there is nothing to do (a new legal "
                      "notice is acknowledged with: runbot-mcp-wallet ack). To replace it on purpose, back it up "
                      "first, then run: runbot-mcp-wallet set-key --replace", file=sys.stderr)
                return 2
        elif args.cmd == "ack":
            keys.load_ack()  # #3694 m4: an unreadable store fails now, not after "agree"
        if args.cmd in ("set-key", "ack") and not _confirm_notice():
            from quanta_mcp.legal import ACK_WORD
            print(f'runbot-mcp-wallet: not confirmed (type "{ACK_WORD}"): nothing was stored', file=sys.stderr)
            return 2
        if args.cmd == "ack":
            print(_store_ack(keys))
            return 0
        if args.cmd == "set-key":
            if args.generate:
                from eth_account import Account
                key = Account.create().key.hex()
            else:
                key = getpass.getpass("wallet private key (hex, hidden): ")
            if existing is not None:
                print(f"replacing the stored key ({existing}) as asked by --replace")
            keys.store(key)
            del key
            print(f"stored in {keys.where()}; address {_short(Wallet(keys).address())}")
            print(_store_ack(keys))
            if args.generate:
                print(backup_line(keys))
            return 0
        if args.cmd == "address":
            address = Wallet(keys).address()
            print(address if args.full else _short(address))
            return 0
        store = ReceiptStore(default_dir())
        if args.cmd == "status":
            limits = Limits.from_env()
            budget = Budget(limits, store.spent_since, settled_since=store.settled_since)
            print(json.dumps({"key": keys.where(), "legal_ack": _ack_view(keys), "receipts": str(store.dir),
                              **budget.view(),
                              "networks": networks_for(limits), "settings_read_from": SETTINGS_NOTE}, indent=2))
            return 0
        receipts = store.all()
        if not receipts:
            print(f"no receipts yet in {store.dir} (a receipt is written for each paid call)")
            return 0
        from quanta_mcp.research import explorer_url
        for r in receipts:
            line = {k: r.get(k) for k in ("created_at", "tool", "job_id", "state", "amount_signed_usd",
                                          "amount_settled_atomic", "transaction", "network")}
            url = explorer_url(r.get("network"), r.get("transaction"))
            if url:
                line["explorer_url"] = url
            print(json.dumps(line))
        return 0
    except (WalletError, LimitsConfigError, ReceiptError) as exc:
        print(f"runbot-mcp-wallet: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
