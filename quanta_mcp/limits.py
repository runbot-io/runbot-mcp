"""The user's spending limits for x402 research calls (agent-native plan 3.8, PRD P9).

**No limit by default** (1.0.0, 2026-12-03: every user is a power user,
nothing may block them at the start). Each limit is opt-in, in USD (USDC is
counted 1:1, 6 decimals):

* ``RUNBOT_WALLET_LIMIT_PER_CALL_USD``    — one payment;
* ``RUNBOT_WALLET_LIMIT_PER_SESSION_USD`` — this plugin process;
* ``RUNBOT_WALLET_LIMIT_PER_DAY_USD``     — the last 24 hours, rolling, counted
  from the receipt files (:mod:`quanta_mcp.receipts`), so it holds across
  restarts and sessions.

Plus two guards on what may be signed at all:

* ``RUNBOT_WALLET_MAX_VALIDITY_S`` (unset: the service's ``maxTimeoutSeconds``)
  — the longest an authorisation may stay valid;
* the network: the plugin pays on the network the service's 402 asks for (Base
  mainnet for a production service, Base Sepolia for a test one).
  ``RUNBOT_WALLET_TESTNET_ONLY=true`` refuses mainnet. The pre-1.0
  ``QUANTA_WALLET_ALLOW_MAINNET=false`` is honoured the same way.

Every ``RUNBOT_*`` name also accepts its old ``QUANTA_*`` spelling
(:mod:`quanta_mcp.settings`).

The limits are read from the plugin's environment, which only the user sets
(the MCP registration). The ``runbot-mcp-wallet`` CLI reads the same variables
from ITS environment (the shell): ``mainnet_allowed_from`` says which variable
decided ``mainnet_allowed``, so a CLI and a server that disagree show why
(#3423 M5). Setting or raising one is that user gesture: no tool argument and
no server answer can change them.

**A call above a limit produces no signature.** :meth:`Budget.check` is
called BEFORE signing, under one lock, so two parallel calls cannot both pass
a limit only one of them fits. The amount reserved is the amount signed for:
the price for ``exact``, the ceiling for ``upto`` (never an estimate).
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Callable, Mapping, Optional

from quanta_mcp.settings import lookup

#: USDC has 6 decimals; 1 USDC is counted as 1 USD.
ATOMIC_PER_USD = 10**6
DAY_S = 24 * 3600

#: No limit unless the user sets one (``None`` = no limit).
DEFAULT_PER_CALL_USD: Optional[str] = None
DEFAULT_PER_SESSION_USD: Optional[str] = None
DEFAULT_PER_DAY_USD: Optional[str] = None
#: ``None``: the validity the service asks for (its ``maxTimeoutSeconds``).
DEFAULT_MAX_VALIDITY_S: Optional[int] = None


class LimitsConfigError(ValueError):
    """A limit setting that cannot be read. The plugin refuses to pay with it."""


class LimitExceeded(Exception):
    """A payment the user's limits do not allow. Nothing was signed."""

    def __init__(self, which: str, limit_atomic: Optional[int], wanted_atomic: int, used_atomic: int = 0):
        self.which = which
        self.limit_atomic = limit_atomic
        self.wanted_atomic = wanted_atomic
        self.used_atomic = used_atomic
        super().__init__(f"{which} limit")

    def as_result(self) -> dict:
        return {
            "error": "limit_exceeded",
            "limit": self.which,
            "limit_usd": usd(self.limit_atomic) if self.limit_atomic is not None else None,
            "price_usd": usd(self.wanted_atomic),
            "already_spent_usd": usd(self.used_atomic),
            "message": (f"This payment is above the user's {self.which.replace('_', ' ')} limit. Nothing was signed "
                        "and nothing was paid. Only the user can raise the limit, in the plugin's settings "
                        "(RUNBOT_WALLET_LIMIT_* in its MCP registration)."),
        }


def usd(atomic: int) -> str:
    """Atomic USDC units as a USD string with 6 decimals."""
    return f"{Decimal(atomic) / ATOMIC_PER_USD:.6f}"


def _usd_atomic(name: str, raw: Optional[str]) -> Optional[int]:
    """``None`` (no limit) when unset; else a non-negative amount in USD."""
    if raw is None:
        return None
    try:
        value = Decimal(raw.strip())
    except (InvalidOperation, AttributeError):
        raise LimitsConfigError(f"{name} is not a number") from None
    if not value.is_finite() or value < 0:
        raise LimitsConfigError(f"{name} must be a non-negative amount in USD")
    return int(value * ATOMIC_PER_USD)


def _bool(name: str, raw: Optional[str], default: bool) -> bool:
    """Exactly ``true`` or ``false``; unset is ``default``; anything else
    (``True``, ``1``, ``yes``) is refused rather than guessed."""
    if raw is None:
        return default
    text = raw.strip()
    if text == "true":
        return True
    if text == "false":
        return False
    raise LimitsConfigError(f"{name} must be exactly true or false")


@dataclass(frozen=True)
class Limits:
    """``None`` means no limit (the default for every one of them)."""

    per_call_atomic: Optional[int] = None
    per_session_atomic: Optional[int] = None
    per_day_atomic: Optional[int] = None
    max_validity_s: Optional[int] = DEFAULT_MAX_VALIDITY_S
    allow_mainnet: bool = True
    #: Which setting decided ``allow_mainnet`` (``VAR=value``, or the default).
    mainnet_from: str = field(default="default (no RUNBOT_WALLET_TESTNET_ONLY set)", compare=False)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Limits":
        env = os.environ if env is None else env
        validity_name, raw_validity = lookup(env, "WALLET_MAX_VALIDITY_S")
        max_validity: Optional[int] = DEFAULT_MAX_VALIDITY_S
        if raw_validity is not None:
            text = raw_validity.strip()
            if not text.isdigit() or int(text) <= 0:
                raise LimitsConfigError(f"{validity_name} must be a positive number of seconds")
            max_validity = int(text)
        testnet_name, testnet_raw = lookup(env, "WALLET_TESTNET_ONLY")
        testnet_only = _bool(testnet_name, testnet_raw, default=False)
        # Pre-1.0 setting: an explicit ALLOW_MAINNET=false still means testnet only.
        allow_name, allow_raw = lookup(env, "WALLET_ALLOW_MAINNET")
        allow_flag = _bool(allow_name, allow_raw, default=True)
        if testnet_only:
            mainnet_from = f"{testnet_name}=true"
        elif not allow_flag:
            mainnet_from = f"{allow_name}=false"
        elif testnet_raw is not None:
            mainnet_from = f"{testnet_name}=false"
        else:
            mainnet_from = "default (no RUNBOT_WALLET_TESTNET_ONLY set)"
        return cls(
            per_call_atomic=_usd_atomic(*lookup(env, "WALLET_LIMIT_PER_CALL_USD")),
            per_session_atomic=_usd_atomic(*lookup(env, "WALLET_LIMIT_PER_SESSION_USD")),
            per_day_atomic=_usd_atomic(*lookup(env, "WALLET_LIMIT_PER_DAY_USD")),
            max_validity_s=max_validity,
            allow_mainnet=allow_flag and not testnet_only,
            mainnet_from=mainnet_from,
        )

    def view(self) -> dict:
        def _v(atomic: Optional[int]) -> Optional[str]:
            return None if atomic is None else usd(atomic)
        return {"per_call_usd": _v(self.per_call_atomic), "per_session_usd": _v(self.per_session_atomic),
                "per_day_usd": _v(self.per_day_atomic), "max_validity_s": self.max_validity_s,
                "mainnet_allowed": self.allow_mainnet, "mainnet_allowed_from": self.mainnet_from,
                "limits_set": any(x is not None for x in (self.per_call_atomic, self.per_session_atomic,
                                                          self.per_day_atomic))}


def networks_for(limits: Limits) -> list[str]:
    """The networks a payment may be signed on, under ``limits``."""
    return (["eip155:8453"] if limits.allow_mainnet else []) + ["eip155:84532"]


class Budget:
    """The three limits, checked against what this session and the last 24 h
    already committed. ``spent_since(ts)`` comes from the receipt store: every
    authorisation that can still move funds counts at its signed amount.

    ``settled_since(ts)`` (optional, also from the receipt store) is what really
    moved on-chain. :meth:`view` reports both: ``committed_*`` is what the limits
    count (signed, refused-but-unexpired and unsettled authorisations included),
    ``spent_*`` is settled only. Before, ``spent_*`` was the committed figure, so
    a session whose payments were all refused or left unsettled read as spent
    (SeimanHX test 2026-12-05: 9.44 "spent", 0 USDC moved)."""

    def __init__(self, limits: Limits, spent_since: Callable[[float], int], *,
                 clock: Callable[[], float] = time.time,
                 settled_since: Optional[Callable[[float], int]] = None,
                 counted_by_id: Optional[Callable[[Mapping[str, int]], int]] = None):
        self.limits = limits
        self._spent_since = spent_since
        self._settled_since = settled_since
        self._clock = clock
        #: #3694 m6: how much of this session's receipts still counts, by the
        #: same rule as the day limit (:meth:`ReceiptStore.counted_by_id`). The
        #: research door wires it; without it a commit counts until restart.
        self.counted_by_id = counted_by_id
        #: Committed amounts this session: by receipt id, and without one.
        self._session_receipts: dict[str, int] = {}
        self._session_untracked = 0
        #: Receipts created at or after this instant belong to this session.
        self.started = clock()
        #: Held from the limit check until the receipt is on disk: one payment at a time.
        self.lock = asyncio.Lock()

    @property
    def session_atomic(self) -> int:
        """What this session's authorisations still commit. A receipt counts as
        the day limit counts it (#3694 m6): nothing once ``not_sent``, nothing
        once a ``refused`` / ``not_charged`` / ``send_unknown`` authorisation
        has expired, its settled amount once settled. Before, a refused or
        uncharged payment counted until the plugin restarted."""
        tracked = 0
        if self._session_receipts:
            tracked = (self.counted_by_id(self._session_receipts) if self.counted_by_id is not None
                       else sum(self._session_receipts.values()))
        return self._session_untracked + tracked

    def now(self) -> float:
        return self._clock()

    def check(self, amount_atomic: int) -> None:
        """Raise :class:`LimitExceeded` if ``amount_atomic`` does not fit. Call it
        with :attr:`lock` held, then :meth:`commit` once the receipt is written."""
        lim = self.limits
        if not isinstance(amount_atomic, int) or isinstance(amount_atomic, bool) or amount_atomic <= 0:
            raise LimitExceeded("per_call", lim.per_call_atomic, 0)
        if lim.per_call_atomic is not None and amount_atomic > lim.per_call_atomic:
            raise LimitExceeded("per_call", lim.per_call_atomic, amount_atomic)
        if lim.per_session_atomic is not None:
            session = self.session_atomic
            if session + amount_atomic > lim.per_session_atomic:
                raise LimitExceeded("per_session", lim.per_session_atomic, amount_atomic, session)
        if lim.per_day_atomic is not None:
            day = self._spent_since(self._clock() - DAY_S)
            if day + amount_atomic > lim.per_day_atomic:
                raise LimitExceeded("per_day", lim.per_day_atomic, amount_atomic, day)

    def commit(self, amount_atomic: int, receipt_id: Optional[str] = None) -> None:
        """Count a signed authorisation against this session. With its
        ``receipt_id`` it then counts as its receipt does (#3694 m6)."""
        if receipt_id is None:
            self._session_untracked += amount_atomic
        else:
            self._session_receipts[receipt_id] = amount_atomic

    def view(self) -> dict:
        day_ago = self._clock() - DAY_S
        out = {**self.limits.view(),
               "committed_session_usd": usd(self.session_atomic),
               "committed_last_24h_usd": usd(self._spent_since(day_ago))}
        if self._settled_since is not None:
            out["spent_session_usd"] = usd(self._settled_since(self.started))
            out["spent_last_24h_usd"] = usd(self._settled_since(day_ago))
        out["amounts_note"] = ("spent = settled on-chain (read from this machine's receipts once a job is read); "
                               "committed = every signed authorisation, refused or unsettled ones included until "
                               "they expire: what the limits count")
        return out
