"""Local payment receipts, one file per paid job (agent-native plan 3.8, PRD P10).

Runbot keeps no spend view and no ledger (PRD §17.1): the receipt files on the
user's machine are the user's own record, next to the blockchain itself.

Where: ``RUNBOT_WALLET_RECEIPTS_DIR``, default
``$XDG_DATA_HOME/runbot-mcp/receipts`` (``~/.local/share/runbot-mcp/receipts``).
A pre-1.0 ``quanta-mcp`` receipts directory is kept in use when it exists and
the new one does not, so earlier receipts still count.
The directory is mode 0700 and each file 0600, written atomically
(:func:`quanta_mcp.files.write_private`, the same on Windows).

A receipt is created BEFORE the signature leaves the machine (state
``signed``), so a crash between signing and the answer still leaves a record
that counts against the daily limit. It is then updated as the job goes:

==================  =========================================================
``signed``          signed and being sent
``not_sent``        signed in memory only, discarded before sending
``send_unknown``    sending failed twice (the same payment resent once): the
                    service may or may not hold it
``refused``         the service refused the payment (nothing settled)
``authorised``      accepted: the job runs; settled only if it succeeds
``settled``         the service settled it: ``transaction`` and
                    ``amount_settled_atomic`` are set
``unconfirmed``     the result was released but the settle is unconfirmed
``payment_required`` the job succeeded, the settle failed: pay again
``not_charged``     the job failed, was cancelled or expired: never settled
==================  =========================================================

Fields: ``receipt_id``, ``job_id``, ``tool``, ``resource``, ``scheme``,
``network``, ``asset``, ``pay_to``, ``amount_signed_atomic`` /
``amount_signed_usd``, ``amount_settled_atomic``, ``transaction``,
``strategy_hash``, ``created_at``, ``valid_before``, ``settled_at``,
``updated_at``, ``state``. Never a key, a signature or the payment header.

**What counts against the daily limit** (:meth:`ReceiptStore.spent_since`):
a settled receipt counts its settled amount; ``not_sent`` counts nothing;
``refused``, ``not_charged`` and ``send_unknown`` count nothing once their
authorisation has expired; everything else counts the signed amount (the
authorisation can still move funds until ``valid_before``). An unreadable
receipt file makes the count fail: the plugin then refuses to sign rather than
guess.

``send_unknown`` is released at expiry (#3423 lot 4A). Before, it counted for
the whole rolling 24 h, so one network cut blocked the user's own budget long
after the authorisation could move anything. Accepted residual: if the service
did receive it, ran the job and settled it before ``valid_before`` while both
sends lost their answer, that amount stops counting at expiry. The plugin
resends the same payment once and the service answers that resend with the
job, so this takes two lost answers in a row. The receipt file is kept.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional

from quanta_mcp.files import write_private
from quanta_mcp.limits import usd
from quanta_mcp.settings import setting

STATES = frozenset({"signed", "not_sent", "send_unknown", "refused", "authorised", "settled", "unconfirmed",
                    "payment_required", "not_charged"})
#: States whose authorisation, once expired, is known to have moved nothing.
_EXPIRED_FREE = frozenset({"refused", "not_charged", "send_unknown"})
#: The only fields a receipt carries.
FIELDS = ("receipt_id", "job_id", "tool", "resource", "scheme", "network", "asset", "pay_to",
          "amount_signed_atomic", "amount_signed_usd", "amount_settled_atomic", "transaction", "strategy_hash",
          "created_at", "valid_before", "settled_at", "updated_at", "state")
_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_UINT_RE = re.compile(r"^[0-9]{1,78}$")


def settled_amount(scheme: Any, signed_atomic: int, reported: Any) -> Optional[int]:
    """The settled amount to TRUST, or ``None`` (then the signed amount counts).

    ``exact`` always settles its full amount, so a reported amount is ignored.
    ``upto`` may settle less: the reported amount is used only if it is an
    unsigned integer between 0 and the signed ceiling. Never raises: the value
    comes from the service and must not lift, lower or break the day limit."""
    if scheme != "upto":
        return None
    text = reported if isinstance(reported, str) else (str(reported) if isinstance(reported, int)
                                                       and not isinstance(reported, bool) else "")
    if not _UINT_RE.fullmatch(text):
        return None
    value = int(text)
    return value if 0 <= value <= signed_atomic else None


class ReceiptError(RuntimeError):
    """A receipt that cannot be written or read. Payments stop until fixed."""


def default_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    env = os.environ if env is None else env
    explicit = setting(env, "WALLET_RECEIPTS_DIR")
    if explicit:
        return Path(explicit).expanduser()
    base = Path(env.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share"))
    current, legacy = base / "runbot-mcp" / "receipts", base / "quanta-mcp" / "receipts"
    if not current.exists() and legacy.is_dir():
        return legacy
    return current


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class ReceiptStore:
    def __init__(self, directory: Path, *, clock: Callable[[], float] = time.time):
        self.dir = Path(directory)
        self._clock = clock

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def _path(self, receipt_id: str) -> Path:
        if not _ID_RE.fullmatch(receipt_id):
            raise ReceiptError("not a receipt id")
        return self.dir / f"{receipt_id}.json"

    def _write(self, receipt: dict) -> None:
        self._ensure_dir()
        path = self._path(receipt["receipt_id"])
        write_private(path, json.dumps(receipt, indent=2, sort_keys=True), prefix=".receipt-")

    def create(self, *, tool: str, resource: str, scheme: str, network: str, asset: str, pay_to: str,
               amount_atomic: int, valid_before: int) -> dict:
        now = self._clock()
        receipt: dict[str, Any] = {
            "receipt_id": secrets.token_hex(8), "job_id": None, "tool": tool, "resource": resource,
            "scheme": scheme, "network": network, "asset": asset, "pay_to": pay_to,
            "amount_signed_atomic": str(amount_atomic), "amount_signed_usd": usd(amount_atomic),
            "amount_settled_atomic": None, "transaction": None, "strategy_hash": None,
            "created_at": _iso(now), "valid_before": int(valid_before), "settled_at": None,
            "updated_at": _iso(now), "state": "signed",
        }
        try:
            self._write(receipt)
        except OSError as exc:
            raise ReceiptError(f"cannot write the receipt in {self.dir} ({type(exc).__name__})") from None
        return receipt

    def update(self, receipt: dict, **fields: Any) -> dict:
        unknown = set(fields) - set(FIELDS)
        if unknown:
            raise ReceiptError(f"not receipt fields: {sorted(unknown)}")
        if "state" in fields and fields["state"] not in STATES:
            raise ReceiptError(f"not a receipt state: {fields['state']!r}")
        updated = {**receipt, **fields, "updated_at": _iso(self._clock())}
        try:
            self._write(updated)
        except OSError as exc:
            raise ReceiptError(f"cannot update the receipt in {self.dir} ({type(exc).__name__})") from None
        receipt.clear()
        receipt.update(updated)
        return receipt

    def all(self) -> list[dict]:
        """Every receipt. Raises :class:`ReceiptError` on an unreadable file."""
        if not self.dir.exists():
            return []
        out = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                receipt = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise ReceiptError(f"receipt {path.name} is unreadable: payments stop until it is fixed") from None
            if not isinstance(receipt, dict) or receipt.get("state") not in STATES:
                raise ReceiptError(f"receipt {path.name} is not a receipt: payments stop until it is fixed")
            try:
                datetime.fromisoformat(str(receipt["created_at"]).replace("Z", "+00:00"))
                int(receipt["amount_signed_atomic"])
                int(receipt["valid_before"])
            except (KeyError, TypeError, ValueError):
                raise ReceiptError(f"receipt {path.name} is damaged: payments stop until it is fixed") from None
            out.append(receipt)
        return out

    @contextlib.contextmanager
    def process_lock(self) -> Iterator[None]:
        """An advisory lock on the receipts directory, held from the limit
        check until the new receipt is on disk, so two plugin processes
        sharing this directory cannot both pass the day limit. POSIX only
        (``fcntl``); elsewhere the in-process lock alone applies."""
        try:
            import fcntl
        except ImportError:
            yield
            return
        self._ensure_dir()
        fd = os.open(self.dir / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def for_job(self, job_id: str) -> list[dict]:
        return [r for r in self.all() if r.get("job_id") == job_id]

    @staticmethod
    def counted_atomic(receipt: dict, now: float) -> int:
        state = receipt["state"]
        if state == "not_sent":
            return 0
        signed = int(receipt["amount_signed_atomic"])
        if state == "settled":
            trusted = settled_amount(receipt.get("scheme"), signed, receipt.get("amount_settled_atomic"))
            return signed if trusted is None else trusted
        if state in _EXPIRED_FREE and now >= int(receipt["valid_before"]):
            return 0
        return signed

    def counted_by_id(self, committed: Mapping[str, int]) -> int:
        """What the receipts ``committed`` (id → amount committed) still count,
        by :meth:`counted_atomic` (#3694 m6: the session limit follows the
        day limit's rule). A receipt file that is gone counts its committed
        amount: never less than was signed, on a guess."""
        now = self._clock()
        found = {r["receipt_id"]: r for r in self.all() if r.get("receipt_id") in committed}
        return sum(self.counted_atomic(found[rid], now) if rid in found else amount
                   for rid, amount in committed.items())

    def spent_since(self, since_ts: float) -> int:
        """Atomic units committed by receipts created at or after ``since_ts``."""
        now = self._clock()
        total = 0
        for receipt in self.all():
            created = datetime.fromisoformat(receipt["created_at"].replace("Z", "+00:00")).timestamp()
            if created >= since_ts:
                total += self.counted_atomic(receipt, now)
        return total

    def settled_since(self, since_ts: float) -> int:
        """Atomic units actually SETTLED (moved on-chain) by receipts created at
        or after ``since_ts``: only ``settled`` receipts, at their trusted settled
        amount. What the user reads as "spent"; the limits keep counting
        :meth:`spent_since` (an unsettled authorisation can still move funds)."""
        total = 0
        for receipt in self.all():
            if receipt["state"] != "settled":
                continue
            created = datetime.fromisoformat(receipt["created_at"].replace("Z", "+00:00")).timestamp()
            if created >= since_ts:
                total += self.counted_atomic(receipt, 0.0)
        return total
