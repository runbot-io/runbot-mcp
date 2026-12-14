"""The x402 client of Runbot's research service (agent-native plan 3.8).

Configured by ``RUNBOT_RESEARCH_URL`` (pre-1.0: ``QUANTA_RESEARCH_URL``), the
research service's base URL (``https://``; ``http://`` on a loopback host only). Without it the plugin has
no research tools and never signs anything.

One paid call (:meth:`ResearchDoor.call`):

1. ``POST /research/skills/{skill_id}`` with ``{"input": …}``, unpaid;
2. on **402**, read the challenge (the body's ``x402``, else the
   ``PAYMENT-REQUIRED`` header) and pick the first requirement this plugin may
   sign (:func:`quanta_mcp.wallet.check_requirement`: scheme, network
   allowlist, USDC, validity);
   Without the user's local acknowledgement of the legal notice in force
   (``runbot-mcp-wallet ack``, #3389 A3) the call stops here, refused with
   the notice: nothing is signed, no receipt. A reminder, not a control;
3. under the budget lock: check the user's limits (:mod:`quanta_mcp.limits`).
   **Above a limit: no signature**, the call ends with ``limit_exceeded``;
4. write the receipt (state ``signed``), sign, re-check the signed payload,
   send the same request with ``X-PAYMENT``. One call signs at most one
   authorisation. If the send fails at the transport level (a network cut:
   the answer is lost, the service may hold the payment), the SAME signed
   payment is sent ONCE more: the service answers a replay with the job that
   authorisation already opened, never a second job (#3423 lot 4A). If that
   fails too, the receipt is ``send_unknown`` and is returned; it stops
   counting against the limits at the authorisation's expiry.

``quote_only=True`` (#3423 lot 4A) stops after step 2: the 402's quote and
requirements are returned with what the plugin WOULD do (the requirement it
would pick, and whether the user's limits allow it), and nothing is signed,
written or sent.

Then ``GET /research/jobs/{job_id}`` (:meth:`ResearchDoor.job`) updates the
receipt from the job's payment state (``settled`` with the transaction,
``not_charged`` when the job failed), and ``POST /research/jobs/{job_id}/pay``
(:meth:`ResearchDoor.pay`) pays a withheld result again through the same steps
2–4, with its own receipt.

Nothing of the payment is logged. Tool results carry the receipt's public
fields, never the header or the key.

Research-only mode (#3281 A6): with ``RUNBOT_RESEARCH_URL`` alone (no
``RUNBOT_A2A_URL`` / ``RUNBOT_A2A_TOKEN_FILE``) the plugin has no account and
no token. :meth:`ResearchDoor.register` with ``research_only=True`` then also
adds ``quanta_start`` and ``quanta_tour``, the service's two free tools, and
``quanta_start`` carries the local ``payment_choice``: x402 from the user's
own wallet within its limits, or partner credits through a partner account
(``RUNBOT_PARTNER_DOC_URL``, optional, is where the plugin points for that,
else the https link the service's ``start`` offers as ``partner.doc_url``;
unset, no URL is ever invented).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
from typing import Any, Mapping, Optional, Union

import httpx

from urllib.parse import urlsplit

from quanta_mcp import legal
from quanta_mcp.limits import ATOMIC_PER_USD, Budget, LimitExceeded, Limits, networks_for, usd
from quanta_mcp.receipts import ReceiptError, ReceiptStore, default_dir, settled_amount
from quanta_mcp.settings import lookup, setting
from quanta_mcp.wallet import (
    BASE_MAINNET,
    BASE_SEPOLIA,
    KeyStore,
    RPC_NEXT_STEP,
    NoKeyError,
    PaymentRefused,
    Wallet,
    WalletError,
    check_requirement,
    rpc_network,
    usdc_balance_atomic,
)

_SKILL_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
#: rj_ + 43 url-safe characters (the service's jobs.new_job_id).
JOB_ID_CHARS = 46
_JOB_RE = re.compile(r"^rj_[A-Za-z0-9_-]{43}$")
_PATH_RE = re.compile(r"^/research/(skills/[a-z][a-z0-9_.]{0,63}|jobs/rj_[A-Za-z0-9_-]{43}(/pay)?)$")
PAYMENT_HEADER = "X-PAYMENT"
PAYMENT_REQUIRED_HEADER = "payment-required"
MAX_CHALLENGE_BYTES = 64 * 1024
#: Job states in which the job ended without success: nothing is settled.
_UNSUCCESSFUL = frozenset({"failed", "cancelled", "expired"})

logger = logging.getLogger(__name__)
_RECEIPT_PUBLIC = ("receipt_id", "state", "scheme", "network", "amount_signed_usd", "amount_settled_atomic",
                   "transaction", "job_id", "created_at")
#: #3472 row 9: the block explorer of each network the plugin pays on.
_EXPLORERS = {BASE_MAINNET.id: "https://basescan.org/tx/", BASE_SEPOLIA.id: "https://sepolia.basescan.org/tx/"}
_TX_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
#: The service's code when expert.ask is not open on it (backend services/research/expert.py).
EXPERT_NOT_WIRED = "research_expert_not_wired"
EXPERT_NOT_WIRED_TEXT = "expert.ask is not open yet on this service. Nothing was quoted, signed or charged."


def explorer_url(network: Any, transaction: Any) -> Optional[str]:
    """The block-explorer page of a settled payment's transaction (#3472 row 9):
    basescan on Base mainnet, sepolia.basescan on Base Sepolia. ``None`` when
    there is no transaction, it is not a tx hash, or the network is not one
    this plugin pays on (never a guessed link)."""
    base = _EXPLORERS.get(network) if isinstance(network, str) else None
    if base is None or not isinstance(transaction, str) or not _TX_RE.fullmatch(transaction):
        return None
    return base + transaction


def funding_line(allow_mainnet: bool, address: Optional[str]) -> str:
    """#3472 row 6: what to send to the wallet, and where. Only USDC, never ETH:
    a payment is a signed USDC authorisation, the gas is not the user's."""
    if allow_mainnet:
        what = f"USDC on Base only (contract {BASE_MAINNET.asset}), no ETH needed"
    else:
        what = (f"test USDC on Base Sepolia only (contract {BASE_SEPOLIA.asset}), no ETH needed "
                "(mainnet is off: RUNBOT_WALLET_TESTNET_ONLY)")
    return f"{what}; send it to {address}" if address else f"{what}; create the key first (runbot-mcp-wallet set-key)"

CALL_DESCRIPTION = (
    "Run one Runbot research skill: quanta_start lists the skills and their prices, quanta_tour's essentials "
    "give each one's input. Example: quanta_research_call(\"backtest.run\", {\"strategy\": <the strategy file "
    "as a JSON object>, \"start\": \"2026-09-01\", \"end\": \"2026-11-30\"}), with quote_only=true first; "
    "strategy.validate takes the same file as {\"document\": <file>} or {\"strategy\": <file>}. A paid skill is "
    "paid per call in USDC with x402 from the USER's own local wallet, within the USER's limits (per call, per "
    "session, per day); a call above a limit is refused locally and nothing is signed. You cannot raise a limit: "
    "only the user can, in the plugin settings. quote_only=true gets the price and the payment requirements of a "
    "paid skill WITHOUT signing anything (show it to the user before paying); it also says whether the user's "
    "limits allow it. Then pay with max_usd set to the price the user accepted (would_pay.max_usd_to_pass): if "
    "the service asks more at payment time, the call is refused (above_max_usd) and nothing is signed; max_usd "
    "is optional and there is no default ceiling. Without quote_only, a paid call signs and returns the job "
    "(202, payment authorised); it is "
    "settled only if the job succeeds — follow it with quanta_research_job. If the network cuts after signing, "
    "the same payment is resent once and the service returns the job it already opened (never a second charge); "
    "otherwise the receipt says send_unknown. Each payment leaves a receipt file on the user's machine. "
    "A paid call needs the user's acknowledgement of the legal notice on this machine: without it the call is "
    "refused locally (legal_ack_required, with the notice; nothing signed) and the USER runs runbot-mcp-wallet ack.")
JOB_DESCRIPTION = (
    "Read a research job by its job_id: its state and, once it succeeded and was settled, its result and the "
    "payment receipt (transaction, and explorer_url: its block-explorer page). The job_id alone reads a paid "
    "result (no wallet, no account): keep it private. A failed job is never charged. "
    "If the result is withheld because its payment could not be settled, call quanta_research_pay(job_id). A backtest result lists every trade, paged: "
    "the default read has the summary (total_return_pct, max_drawdown_pct, win_rate, profit_factor, sharpe_ratio, "
    "... the same keys as each optimisation variant's summary), the engine's scalar metrics, the monthly aggregate "
    "and the first trades; read the rest with part=\"trades\", offset=next_offset (limit up to 500), and the "
    "equity curve (at most 200 points) with part=\"equity\". The summary is measured over window.ran "
    "(summary_covers: one day past the billed end). A position still open at the end is the last trade with "
    "status \"open\" and no exit or pnl; win_rate, profit_factor and total_trades count closed trades only. "
    "summary.runbot_score is the 0-100 score, metrics.runbotScoreTotalPerf the engine's dollar result; "
    "metrics.nbAlerts counts orders, not trades. A failed job may carry engine_reason, the engine's own "
    "reason. A finished job and its result stay readable 24 h "
    "after it finished; a job still running expires at its run deadline (5 h after it started).")
PAY_DESCRIPTION = (
    "Pay again for a research job whose result is withheld (its first settle was refused). Signed from the "
    "user's wallet within the user's limits, like quanta_research_call. Pass max_usd: the price the user "
    "accepted; a higher price is refused, nothing signed.")
START_DESCRIPTION = (
    "Free, no wallet, no token: CALL THIS FIRST. What Runbot's research service does and never does, the "
    "price list of its paid tools, the payment state and the next step, plus 'payment_choice': how this user "
    "can pay (x402 from their own wallet within their limits, or partner credits through a partner account). "
    "On a first run (payment_choice.first_run true) show payment_choice.user_message to the user and let "
    "them choose before any paid call. 'local_wallet' is what this machine has: the key (keychain or file) "
    "and, when RUNBOT_WALLET_RPC_URL is set, its USDC balance; an unread balance is said, never guessed; "
    "'fund_with' says what to send to the address (USDC on Base only, no ETH needed). "
    "Optional wallet: \"no_wallet\" | \"empty\" | \"funded\" | \"partner_credits\" as the user told you "
    "(it wins over the local reading).")
TOUR_DESCRIPTION = (
    "Free, no wallet, no token: how to write a valid strategy file and call the paid tools, the markets, the "
    "indicator catalogue and how research works, from the service's shipped tour. Without parts: the "
    "essentials (a minimal valid template per contract type, the market codes, the indicator names) and a "
    "directory of the parts with their sizes (a few kB). Optional parts: a list among essentials, markets, "
    "catalogue, schema, showcase, each returned whole. The catalogue is large: read an indicator's configs "
    "with quanta_research_call(\"tour\", {\"indicators\": [\"Supertrend\"]}).")
STATUS_DESCRIPTION = (
    "The user's x402 wallet settings: the limits, what this session and the last 24 h committed, the allowed "
    "networks and where the receipts are. Never the key.")

#: #3423 lot 4B: the skills, the refusals answered before any signature, and the
#: named exit to live trading (kept apart from the base text above).
CALL_DESCRIPTION += (
    " Skills: markets.read and strategy.validate (free), backtest.run, backtest.what_if, optimize.run (paid). A "
    "paid call whose strategy the engine would refuse, or whose indicator market is not a markets.read code, is "
    "refused before anything is signed (invalid_strategy, unknown_indicator_market, "
    "contract_feed_indicator_market; strategy.validate names the same). optimize.run needs duration_secs (120 to "
    "3600, the search bought) and takes speed \"1\", \"2\" or \"4\" (faster, at a premium): its inputs are in "
    "the tour's essentials.paid_tools.optimize_run. Research never trades live: "
    "a deploy or live request answers live_trading_at_partner with the partner's link and the steps to import the "
    "validated strategy file there.")

#: #3695 m3 / m14: how an agent reads a failure and paces its polling.
FAILURE_SENTENCE = (
    " A refusal is an ordinary answer, not an MCP error: test its code field. A refusal made on this machine "
    "carries code and error (the same value, e.g. limit_exceeded, legal_ack_required, above_max_usd); one "
    "from the service carries code and the HTTP status (400 and above).")
#: Seconds between two reads of a running job (#3695 m14), by skill; any other: DEFAULT_POLL_AFTER_S.
POLL_AFTER_S = {"optimize.run": 30}
DEFAULT_POLL_AFTER_S = 10
POLL_SENTENCE = (
    f" Read a queued or running job again no sooner than its poll_after_s ({DEFAULT_POLL_AFTER_S} s, "
    f"{POLL_AFTER_S['optimize.run']} s for optimize.run, which runs duration_secs / speed seconds).")
#: #3695 m15: carried by every paid result the plugin returns.
PAST_RESULTS_NOTE = ("Results on past data: past results do not predict future results. This is research, not "
                     "investment advice.")
#: Skills whose answer is not a result on past data (no note).
FREE_SKILLS = frozenset({"strategy.validate", "markets.read", "start", "tour"})
CALL_DESCRIPTION += FAILURE_SENTENCE + POLL_SENTENCE
JOB_DESCRIPTION += FAILURE_SENTENCE + POLL_SENTENCE + (
    " A paid result carries past_results_note: show it with the figures.")
PAY_DESCRIPTION += FAILURE_SENTENCE


PARTNER_DOC_ENV = "RUNBOT_PARTNER_DOC_URL"


def _dollars(atomic: int) -> str:
    """``$1.00`` / ``$0.125``: two decimals at least, never a rounded-away cent."""
    from decimal import Decimal
    text = format((Decimal(atomic) / ATOMIC_PER_USD).normalize(), "f")
    whole, _, frac = text.partition(".")
    return f"${whole}.{frac.ljust(2, '0')}"


def partner_doc_url(env: Mapping[str, str]) -> Optional[str]:
    """The partner doc the plugin points to for credits, or ``None`` when unset.
    A set value must be a plain ``https://`` URL: the assistant shows it to the
    user as a link, so it is checked at start like every other setting."""
    from quanta_mcp.client import ConfigError
    name, value = lookup(env, "PARTNER_DOC_URL")
    raw = (value or "").strip()
    if not raw:
        return None
    if plain_https(raw) is None:
        raise ConfigError(f"{name} must be a plain https:// URL")
    return raw


def plain_https(raw: Any) -> Optional[str]:
    """``raw`` when it is a plain ``https://`` URL (no credentials, no
    whitespace), else ``None``. Used for the user's setting and for the
    partner link the service's ``start`` offers (#3423 §7)."""
    if not isinstance(raw, str) or not raw or len(raw) > 2048:
        return None
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password \
            or any(c.isspace() for c in raw):
        return None
    return raw


def _decode_header(value: str) -> Optional[dict]:
    if not value or len(value) > MAX_CHALLENGE_BYTES:
        return None
    try:
        obj = json.loads(base64.b64decode(value.strip(), validate=True))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def challenge_of(response: httpx.Response) -> Optional[dict]:
    """The ``PaymentRequired`` of a 402: the body's ``x402`` (the research
    door), the body itself, or the ``PAYMENT-REQUIRED`` header."""
    body: Any = None
    try:
        body = response.json()
    except ValueError:
        body = None
    for candidate in ((body or {}).get("x402") if isinstance(body, dict) else None, body,
                      _decode_header(response.headers.get(PAYMENT_REQUIRED_HEADER, ""))):
        if isinstance(candidate, dict) and candidate.get("x402Version") == 2 \
                and isinstance(candidate.get("accepts"), list):
            return candidate
    return None


def _body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"code": "not_json", "message": "The research service answered something that is not JSON."}



def _bad_job_id(job_id: object) -> str:
    """Why ``job_id`` is not one (#3423 retest 5c minor: a truncated id copied
    from a summary read as plain "not an id")."""
    if isinstance(job_id, str) and job_id.startswith("rj_") and len(job_id.rstrip(".\u2026")) < JOB_ID_CHARS:
        return (f"Not a research job id: it looks truncated (an id is {JOB_ID_CHARS} characters, rj_ and 43 more). "
                "Use the full job_id from the answer or the receipt.")
    return "Not a research job id."


def _receipt_warning(exc: Exception) -> dict:
    """#3694 m7: a receipt that could not be read or written, named beside the
    service's answer instead of replacing it."""
    return {"error": "receipts_unreadable",
            "message": f"{exc}. The service's answer above is complete; the local receipt is not up to date. Fix "
                       "or move the damaged file in the receipts directory (runbot-mcp-wallet receipts names it)."}


def _warnings(warnings: list) -> dict:
    return {"receipt_warnings": warnings} if warnings else {}


_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_OPEN_JOB_STATES = frozenset({"queued", "running"})


def coded(out: Any) -> Any:
    """#3695 m3: a local refusal (``{"error": <code>, ...}``) also carries
    ``code``, the field the service's own refusals use, so one field tells an
    agent that a call failed. ``error`` is kept (older callers read it); a
    ``code`` already there wins. A nested ``refusal`` (quote_only) gets the same."""
    if not isinstance(out, dict):
        return out
    err = out.get("error")
    if "code" not in out and isinstance(err, str) and _CODE_RE.fullmatch(err):
        out = {**out, "code": err}
    if isinstance(out.get("refusal"), dict):
        out = {**out, "refusal": coded(out["refusal"])}
    return out


def paced(out: Any, skill: Optional[str] = None) -> Any:
    """#3695 m14 / m15: a queued or running job says when to read it again
    (``poll_after_s``); a paid job's result carries the past-results note."""
    if not isinstance(out, dict) or not isinstance(out.get("job_id"), str):
        return out
    tool = out.get("tool") if isinstance(out.get("tool"), str) else skill
    if out.get("state") in _OPEN_JOB_STATES:
        out = {**out, "poll_after_s": POLL_AFTER_S.get(tool, DEFAULT_POLL_AFTER_S)}
    if out.get("result") is not None and tool not in FREE_SKILLS:
        out = {**out, "past_results_note": PAST_RESULTS_NOTE}
    return out


def max_usd_atomic(max_usd: Any) -> Optional[int]:
    """#3694 M1: the caller's optional ``max_usd`` in atomic USDC. ``None``
    when not given (no ceiling: there is no default one). Raises
    :class:`ValueError` when it is not a positive amount."""
    if max_usd is None:
        return None
    from decimal import Decimal, InvalidOperation
    if isinstance(max_usd, bool) or not isinstance(max_usd, (int, float, str)):
        raise ValueError("max_usd must be an amount in USD, e.g. the quoted price \"0.25\"")
    try:
        value = Decimal(str(max_usd).strip())
    except InvalidOperation:
        raise ValueError("max_usd must be an amount in USD, e.g. the quoted price \"0.25\"") from None
    atomic = int(value * ATOMIC_PER_USD) if value.is_finite() else 0
    if atomic <= 0:
        raise ValueError("max_usd must be a positive amount in USD (at least 0.000001)")
    return atomic


def _validity_note(quote: Any, authorisation_s: int, user_max_s: Optional[int]) -> str:
    """#3694 m9: the quote carries two durations that mean different things."""
    held = quote.get("validity_s") if isinstance(quote, dict) else None
    price = (f"quote.validity_s ({held} s) is how long this PRICE is held; " if isinstance(held, int)
             and not isinstance(held, bool) else "")
    cap = (f"the user caps it at {user_max_s} s (RUNBOT_WALLET_MAX_VALIDITY_S)" if user_max_s is not None
           else "the user can cap it with RUNBOT_WALLET_MAX_VALIDITY_S (a longer one is then refused, nothing "
                "signed)")
    return (f"{price}the payment authorisation signed would stay valid {authorisation_s} s, long enough for the job "
            f"to queue, run and be settled when it succeeds; until it expires an unsettled authorisation counts "
            f"against the limits; {cap}.")


def _bad_max_usd(exc: ValueError) -> dict:
    return {"error": "invalid_max_usd", "signed": False,
            "message": f"{exc}. Nothing was signed and nothing was paid."}


def _above_max(amount: int, max_atomic: int) -> dict:
    return {"error": "above_max_usd", "signed": False, "price_usd": usd(amount), "max_usd": usd(max_atomic),
            "message": f"The service asks {usd(amount)} USD now, above the max_usd {usd(max_atomic)} this call "
                       "allowed (the price the user accepted). Nothing was signed and nothing was paid. Quote "
                       "again (quote_only=true), show the new price to the user, and pay only if they accept it."}


class ResearchDoor:
    #: #3389 A3: a paid call needs the user's local acknowledgement of the
    #: legal notice in force (``runbot-mcp-wallet ack``). A reminder, not a
    #: control (:mod:`quanta_mcp.legal`).
    require_legal_ack: bool = True

    def __init__(self, base_url: str, wallet: Wallet, budget: Budget, receipts: ReceiptStore, *,
                 transport: Optional[httpx.AsyncBaseTransport] = None, partner_doc: Optional[str] = None):
        from quanta_mcp.client import ConfigError, check_base_url
        try:
            self.base_url = check_base_url(base_url).rstrip("/")
        except ConfigError:
            raise ConfigError("RUNBOT_RESEARCH_URL must be a plain https:// base URL "
                              "(http:// on a loopback host only)") from None
        self.wallet = wallet
        self.budget = budget
        self.receipts = receipts
        if budget.counted_by_id is None:
            # #3694 m6: this session's commitments count as their receipts do.
            budget.counted_by_id = receipts.counted_by_id
        self._transport = transport
        self.partner_doc = partner_doc

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> Optional["ResearchDoor"]:
        """``None`` when ``RUNBOT_RESEARCH_URL`` is unset (no research tools)."""
        env = os.environ if env is None else env
        url = setting(env, "RESEARCH_URL")
        if not url:
            return None
        receipts = ReceiptStore(default_dir(env))
        budget = Budget(Limits.from_env(env), receipts.spent_since, settled_since=receipts.settled_since)
        wallet = Wallet(KeyStore.from_env(env), rpc_url=setting(env, "WALLET_RPC_URL"))
        return cls(url, wallet, budget, receipts, partner_doc=partner_doc_url(env))

    def url(self, path: str) -> str:
        """The only URLs this door reaches: a research skill, a job, a job's pay."""
        if not _PATH_RE.fullmatch(path):
            raise ValueError("not a research door path")
        return self.base_url + path

    def _client(self) -> httpx.AsyncClient:
        from quanta_mcp.client import USER_AGENT
        return httpx.AsyncClient(transport=self._transport, follow_redirects=False,
                                 timeout=60.0, headers={"user-agent": USER_AGENT})

    # ------------------------------------------------------------ payment
    async def _paid_request(self, http: httpx.AsyncClient, method: str, path: str, body: Optional[dict], *,
                            tool: str, first: httpx.Response, max_atomic: Optional[int] = None) -> dict:
        """``first`` is the unpaid 402. Signs at most ONE authorisation.
        ``max_atomic`` (#3694 M1, the caller's ``max_usd``): a requirement
        above it is refused before any limit, receipt or signature."""
        refusal = await self._legal_ack_refusal()
        if refusal is not None:
            first_body = _body(first)
            return {**refusal, "status": 402,
                    "quote": first_body.get("quote") if isinstance(first_body, dict) else None}
        challenge = challenge_of(first)
        if challenge is None:
            return {"error": "payment_unreadable", "status": 402,
                    "message": "The service asked for a payment this plugin cannot read. Nothing was signed."}
        limits = self.budget.limits
        refusals: list[dict] = []
        chosen = None
        for req in challenge["accepts"]:
            try:
                network = check_requirement(req, allow_mainnet=limits.allow_mainnet,
                                            max_validity_s=limits.max_validity_s)
            except PaymentRefused as refused:
                refusals.append(refused.as_result())
                continue
            chosen = (req, network)
            break
        if chosen is None:
            out = refusals[0] if refusals else {"error": "payment_unreadable",
                                                "message": "The service offered no payment option. Nothing was "
                                                           "signed and nothing was paid."}
            first_body = _body(first)
            return {**out, "status": 402, "quote": first_body.get("quote") if isinstance(first_body, dict) else None}
        req, network = chosen
        amount = int(req["amount"])
        if max_atomic is not None and amount > max_atomic:
            first_body = _body(first)
            return {**_above_max(amount, max_atomic), "status": 402,
                    "quote": first_body.get("quote") if isinstance(first_body, dict) else None}
        warnings: list[dict] = []
        async with self.budget.lock:
            try:
                # Check + receipt under the cross-process lock: once the receipt
                # (state "signed") is on disk, another plugin process counts it.
                with self.receipts.process_lock():
                    self.budget.check(amount)
                    receipt = self.receipts.create(
                        tool=tool, resource=path, scheme=req["scheme"], network=network.id, asset=req["asset"],
                        pay_to=req["payTo"], amount_atomic=amount,
                        valid_before=int(self.budget.now()) + int(req["maxTimeoutSeconds"]))
            except LimitExceeded as exc:
                return {**exc.as_result(), "status": 402}
            except ReceiptError as exc:
                return {"error": "receipts_unreadable", "message": f"{exc}. Nothing was signed."}
            except OSError as exc:
                return {"error": "receipts_unreadable",
                        "message": f"The receipts directory cannot be locked ({type(exc).__name__}). Nothing was signed."}
            try:
                signed = await asyncio.to_thread(
                    self.wallet.sign, req, network, resource=challenge.get("resource"),
                    extensions=challenge.get("extensions"), max_validity_s=limits.max_validity_s)
            except WalletError as exc:
                self._update_or_warn(receipt, warnings, state="not_sent")
                return {"error": "wallet_unavailable", "message": f"The wallet cannot sign: {exc}. Nothing was paid.",
                        **_warnings(warnings)}
            except Exception as exc:  # noqa: BLE001 — SDK / pydantic / RPC: the text may quote the payload
                self._update_or_warn(receipt, warnings, state="not_sent")
                logger.error("x402 signing failed error=%s (nothing sent)", type(exc).__name__)
                rpc_set = getattr(self.wallet, "rpc_url", None)
                hint = f" If RUNBOT_WALLET_RPC_URL is set: {RPC_NEXT_STEP}." if rpc_set else ""
                return {"error": "wallet_unavailable",
                        "message": f"The wallet could not sign this payment ({type(exc).__name__}). Nothing was "
                                   f"sent and nothing was paid.{hint}", **_warnings(warnings)}
            self.budget.commit(amount, receipt["receipt_id"])
            # The "signed" receipt is on disk and counts: a failed update only
            # loses its exact expiry (#3694 m7: never the answer).
            self._update_or_warn(receipt, warnings, valid_before=signed.facts.valid_before)
        resent = False
        try:
            response = await http.request(method, self.url(path), json=body, headers={PAYMENT_HEADER: signed.header})
        except httpx.HTTPError:
            # #3423 lot 4A: the answer is lost, the service may hold the payment.
            # The SAME payment, once more: a replay answers the job it opened
            # (never a second one), or is accepted fresh if it never arrived.
            resent = True
            try:
                response = await http.request(method, self.url(path), json=body,
                                              headers={PAYMENT_HEADER: signed.header})
            except httpx.HTTPError as exc:
                del signed
                self._update_or_warn(receipt, warnings, state="send_unknown")
                return {"error": "research_unreachable", "receipt": self._public(receipt),
                        "message": f"The paid request could not be completed, twice ({type(exc).__name__}). The "
                                   "authorisation may or may not have reached the service; it is settled only if a "
                                   "job succeeds, and expires on its own (valid_before): until then it counts "
                                   "against the limits. Nothing more was signed.", **_warnings(warnings)}
        del signed
        out = _body(response)
        out = out if isinstance(out, dict) else {"result": out}
        if resent:
            out["resent_after_network_error"] = True
        if response.status_code in (200, 202) and isinstance(out.get("job_id"), str):
            # #3694 m7: the payment was sent; a receipt that cannot be written
            # must not drop the service's answer (its job_id reads the result).
            if self._update_or_warn(receipt, warnings, job_id=out["job_id"], state="authorised",
                                    strategy_hash=out.get("strategy_hash")):
                try:
                    self._apply_job_view(receipt, out)
                except ReceiptError as exc:
                    warnings.append(_receipt_warning(exc))
        else:
            # main's paid.py (#3202): a /pay whose settle was refused (nothing
            # moved) answers a fresh 402 with payment.state payment_required;
            # anything else non-2xx is the rail refusing the authorisation.
            # A 5xx, or a 2xx without a job, says nothing about the
            # authorisation: it may be held, so it stays counted until expiry.
            payment = out.get("payment") if isinstance(out.get("payment"), dict) else {}
            due = response.status_code == 402 and payment.get("state") == "payment_required"
            if due:
                state = "payment_required"
            elif resent and response.status_code == 409:
                # The resend found its own first send claimed but no job to
                # answer with (still being verified, or a service restart):
                # the first send may still run and settle. Not "refused".
                state = "send_unknown"
            elif 400 <= response.status_code < 500:
                state = "refused"
            else:
                state = "send_unknown"
            self._update_or_warn(receipt, warnings, state=state,
                                 job_id=out.get("job_id") if isinstance(out.get("job_id"), str) else None)
            out.pop("x402", None)
        return {**out, "status": response.status_code, "receipt": self._public(receipt), **_warnings(warnings)}

    def _update_or_warn(self, receipt: dict, warnings: list, **fields: Any) -> bool:
        """Update ``receipt``; on :class:`ReceiptError` add a named warning
        instead of raising (#3694 m7). True when the receipt was written."""
        try:
            self.receipts.update(receipt, **fields)
        except ReceiptError as exc:
            logger.error("x402 receipt update failed receipt=%s error=%s", receipt.get("receipt_id"), exc)
            warnings.append(_receipt_warning(exc))
            return False
        return True

    async def _legal_ack_refusal(self) -> Optional[dict]:
        """#3389 A3: ``None`` when the user acknowledged the notice in force on
        this machine, else the local refusal carrying the notice. Checked before
        any limit, receipt or signature: a refused call leaves no trace."""
        if not self.require_legal_ack:
            return None
        try:
            ack = await asyncio.to_thread(self.wallet.keys.load_ack)
        except WalletError as exc:
            refusal = legal.ack_refusal(None, error=str(exc))
        else:
            if legal.ack_is_current(ack):
                return None
            refusal = legal.ack_refusal(ack)
        # #3694 m4: with no wallet key either, say so now: set-key records the
        # acknowledgement AND stores the key, so `ack` would be a wasted step.
        if await asyncio.to_thread(self._no_key):
            refusal["wallet_key"] = "missing"
            refusal["setup_command"] = "runbot-mcp-wallet set-key"
            refusal["message"] = (
                f"No wallet key is set on this machine either ({self.wallet.keys.where()}): the USER runs "
                "`runbot-mcp-wallet set-key` in a terminal instead of `ack` (it prints the notice, records the "
                "acknowledgement and stores the key in one step), then funds the address. " + refusal["message"])
        return refusal

    def _no_key(self) -> bool:
        """True only when no key is stored at all (an unreadable one is not "missing")."""
        try:
            key = self.wallet.keys.load()
        except NoKeyError:
            return True
        except WalletError:
            return False
        del key
        return False

    def _public(self, receipt: dict) -> dict:
        out = {k: receipt.get(k) for k in _RECEIPT_PUBLIC}
        url = explorer_url(receipt.get("network"), receipt.get("transaction"))
        if url:
            out["explorer_url"] = url
        return out

    def _apply_job_view(self, receipt: dict, view: dict) -> None:
        payment = view.get("payment") if isinstance(view.get("payment"), dict) else {}
        state = payment.get("state")
        if state == "settled":
            got = payment.get("receipt") if isinstance(payment.get("receipt"), dict) else {}
            signed = int(receipt["amount_signed_atomic"])
            reported = got.get("amount")
            trusted = settled_amount(receipt.get("scheme"), signed, reported)
            if trusted is None and receipt.get("scheme") == "upto" and reported is not None:
                logger.warning("x402 settle amount reported by the service is not 0..ceiling: the signed "
                               "ceiling is counted instead receipt=%s", receipt["receipt_id"])
            transaction = got.get("transaction") if isinstance(got.get("transaction"), str) else None
            self.receipts.update(receipt, state="settled", transaction=transaction,
                                 amount_settled_atomic=str(signed if trusted is None else trusted),
                                 settled_at=receipt["updated_at"])
        elif state == "unconfirmed":
            self.receipts.update(receipt, state="unconfirmed")
        elif state == "payment_required":
            self.receipts.update(receipt, state="payment_required")
        elif view.get("state") in _UNSUCCESSFUL and receipt["state"] not in ("settled", "unconfirmed"):
            self.receipts.update(receipt, state="not_charged")

    # -------------------------------------------------------------- calls
    async def call(self, skill_id: str, payload: Any, *, quote_only: bool = False, max_usd: Any = None) -> dict:
        if not isinstance(skill_id, str) or not _SKILL_RE.fullmatch(skill_id):
            return {"error": "invalid_skill", "message": "Not a research skill id."}
        try:
            max_atomic = max_usd_atomic(max_usd)
        except ValueError as exc:
            return _bad_max_usd(exc)
        body = {"input": payload if payload is not None else {}}
        path = f"/research/skills/{skill_id}"
        async with self._client() as http:
            try:
                first = await http.post(self.url(path), json=body)
            except httpx.HTTPError as exc:
                return {"error": "research_unreachable", "message": f"The research service is unreachable "
                                                                    f"({type(exc).__name__}). Nothing was paid."}
            if first.status_code != 402:
                out = _body(first)
                out = {**(out if isinstance(out, dict) else {"result": out}), "status": first.status_code}
                if out.get("code") == EXPERT_NOT_WIRED:
                    out["message"] = EXPERT_NOT_WIRED_TEXT
                if quote_only:
                    out["quote_only"] = True
                    out["signed"] = False
                return out
            if quote_only:
                return self._quote(first, max_atomic)
            return await self._paid_request(http, "POST", path, body, tool=skill_id, first=first,
                                            max_atomic=max_atomic)

    def _quote(self, first: httpx.Response, max_atomic: Optional[int] = None) -> dict:
        """#3423 lot 4A: a paid skill's 402, read and NOT signed. Says which
        requirement the plugin would sign and whether the user's limits allow
        it now; writes no receipt, reserves nothing."""
        body = _body(first)
        body = body if isinstance(body, dict) else {}
        out: dict[str, Any] = {"quote_only": True, "signed": False, "status": 402, "quote": body.get("quote"),
                               "message": "Nothing was signed or paid. Call again without quote_only to pay this "
                                          "price, within the user's limits."}
        challenge = challenge_of(first)
        if challenge is None:
            return {**out, "would_sign": False, "error": "payment_unreadable",
                    "message": "The service asked for a payment this plugin cannot read. Nothing was signed."}
        out["accepts"] = [{k: req.get(k) for k in ("scheme", "network", "asset", "amount", "payTo",
                                                   "maxTimeoutSeconds")}
                          for req in challenge["accepts"] if isinstance(req, dict)]
        limits = self.budget.limits
        refusals: list[dict] = []
        for req in challenge["accepts"]:
            try:
                network = check_requirement(req, allow_mainnet=limits.allow_mainnet,
                                            max_validity_s=limits.max_validity_s)
            except PaymentRefused as refused:
                refusals.append(refused.as_result())
                continue
            amount = int(req["amount"])
            if max_atomic is not None and amount > max_atomic:
                return {**out, "would_sign": False, "refusal": _above_max(amount, max_atomic)}
            try:
                self.budget.check(amount)
            except LimitExceeded as exc:
                return {**out, "would_sign": False, "refusal": exc.as_result()}
            except ReceiptError as exc:
                return {**out, "would_sign": False, "refusal": {"error": "receipts_unreadable", "message": str(exc)}}
            validity = int(req["maxTimeoutSeconds"])
            return {**out, "would_sign": True,
                    "would_pay": {"scheme": req["scheme"], "network": network.id, "amount_atomic": str(amount),
                                  "amount_usd": usd(amount), "max_usd_to_pass": usd(amount),
                                  "authorisation_validity_s": validity},
                    "validity_note": _validity_note(body.get("quote"), validity, limits.max_validity_s)}
        return {**out, "would_sign": False,
                "refusal": refusals[0] if refusals else {"error": "payment_unreadable",
                                                         "message": "The service offered no payment option."}}

    async def job(self, job_id: str, part: Optional[str] = None, offset: Optional[int] = None,
                  limit: Optional[int] = None) -> dict:
        if not isinstance(job_id, str) or not _JOB_RE.fullmatch(job_id):
            return {"error": "invalid_job", "message": _bad_job_id(job_id)}
        # #3423: the trade list is paged by the service (part=trades&offset&limit).
        params = {k: v for k, v in (("part", part), ("offset", offset), ("limit", limit)) if v is not None}
        async with self._client() as http:
            try:
                response = await http.get(self.url(f"/research/jobs/{job_id}"), params=params or None)
            except httpx.HTTPError as exc:
                return {"error": "research_unreachable", "message": f"The research service is unreachable "
                                                                    f"({type(exc).__name__})."}
        out = _body(response)
        out = out if isinstance(out, dict) else {"result": out}
        # #3694 m7: a damaged receipt file never hides a paid result.
        try:
            receipts = [r for r in self.receipts.for_job(job_id) if r["state"] != "not_sent"]
        except ReceiptError as exc:
            receipts = []
            out["receipt_warnings"] = [_receipt_warning(exc)]
        if receipts:
            latest = receipts[-1] if len(receipts) == 1 else max(receipts, key=lambda r: r["created_at"])
            try:
                if response.status_code == 402:
                    self.receipts.update(latest, state="payment_required")
                elif response.status_code == 200:
                    self._apply_job_view(latest, out)
            except ReceiptError as exc:
                out["receipt_warnings"] = [_receipt_warning(exc)]
            out["receipt"] = self._public(latest)
            if out["receipt"].get("explorer_url"):
                out["explorer_url"] = out["receipt"]["explorer_url"]
        out.pop("x402", None)
        if response.status_code == 402:
            out["next_step"] = "The result is withheld until paid: call quanta_research_pay with this job_id."
        return {**out, "status": response.status_code}

    async def pay(self, job_id: str, max_usd: Any = None) -> dict:
        if not isinstance(job_id, str) or not _JOB_RE.fullmatch(job_id):
            return {"error": "invalid_job", "message": _bad_job_id(job_id)}
        try:
            max_atomic = max_usd_atomic(max_usd)
        except ValueError as exc:
            return _bad_max_usd(exc)
        path = f"/research/jobs/{job_id}/pay"
        warning: Optional[dict] = None
        try:
            tool = next((r["tool"] for r in self.receipts.for_job(job_id)), "research.pay")
        except ReceiptError as exc:
            # #3694 m7: the tool name only labels the new receipt; a damaged
            # file is named, never raised. A day limit, which must read every
            # receipt, still refuses to sign on it (receipts_unreadable).
            tool, warning = "research.pay", _receipt_warning(exc)
        async with self._client() as http:
            try:
                first = await http.post(self.url(path))
            except httpx.HTTPError as exc:
                return {"error": "research_unreachable", "message": f"The research service is unreachable "
                                                                    f"({type(exc).__name__}). Nothing was paid."}
            if first.status_code != 402:
                out = _body(first)
                out = {**(out if isinstance(out, dict) else {"result": out}), "status": first.status_code}
            else:
                out = await self._paid_request(http, "POST", path, None, tool=tool, first=first,
                                               max_atomic=max_atomic)
        if warning is not None:
            out["receipt_warnings"] = [warning, *out.get("receipt_warnings", [])]
        return out

    def status(self) -> dict:
        try:
            view = self.budget.view()
        except ReceiptError as exc:
            return {"error": "receipts_unreadable", "message": str(exc)}
        return {**view, "networks": networks_for(self.budget.limits), "receipts_dir": str(self.receipts.dir),
                "key": self.wallet.keys.where(), "research_url": self.base_url,
                "settings_read_from": "this MCP server's own environment (the env block of its registration)"}

    def local_wallet(self) -> dict:
        """What this machine's wallet is, read locally (#3423 G6). ``state``:

        * ``no_wallet`` — no key stored (keychain or ``RUNBOT_WALLET_KEY_FILE``);
        * ``key_unreadable`` — a key store exists but cannot be read (``error``);
        * ``funded`` / ``empty`` — a key, and its USDC balance read through
          ``RUNBOT_WALLET_RPC_URL`` on the network that RPC serves;
        * ``key_configured`` — a key, balance NOT read: ``balance_error`` says
          why (no RPC set, or the RPC failed). Never guessed as funded.

        Never the key; the address is public (it is what the user funds)."""
        keys = self.wallet.keys
        allow_mainnet = self.budget.limits.allow_mainnet
        out: dict[str, Any] = {"key_store": keys.where(), "address": None, "network": None,
                               "usdc_balance": None, "balance_error": None,
                               "fund_with": funding_line(allow_mainnet, None)}
        try:
            out["address"] = self.wallet.address()
        except NoKeyError as exc:
            return {**out, "state": "no_wallet", "error": str(exc)}
        except WalletError as exc:
            return {**out, "state": "key_unreadable", "error": str(exc)}
        out["fund_with"] = funding_line(allow_mainnet, out["address"])
        rpc_url = self.wallet.rpc_url
        if not rpc_url:
            return {**out, "state": "key_configured",
                    "balance_error": "RUNBOT_WALLET_RPC_URL is not set: the balance is not read (set it to a Base "
                                     "RPC to see it here; the wallet can pay without it)"}
        try:
            network = rpc_network(rpc_url)
            out["network"] = network.id
            atomic = usdc_balance_atomic(rpc_url, network, out["address"])
        except WalletError as exc:
            return {**out, "state": "key_configured", "balance_error": f"the balance could not be read: {exc}"}
        out["usdc_balance"] = usd(atomic)
        return {**out, "state": "funded" if atomic > 0 else "empty"}

    def payment_choice(self, local: Optional[dict] = None,
                       service_partner_doc: Optional[str] = None, service_network: Optional[str] = None) -> dict:
        """The two ways this user can pay, built locally from the user's own
        settings: x402 within the limits, or partner credits. ``first_run`` is
        true while no payment receipt exists here. The partner link is the
        user's ``RUNBOT_PARTNER_DOC_URL``, else the one the service's ``start``
        offers (#3423 §7), taken only if it is a plain https:// URL."""
        try:
            # #3694 n4: a not_sent receipt paid nothing; it does not end the first run.
            first_run: Optional[bool] = not any(r["state"] != "not_sent" for r in self.receipts.all())
        except ReceiptError:
            first_run = None
        limits = self.budget.limits
        # #3695 n5: name the service's own network when its start says it; both only when unknown.
        named = {BASE_MAINNET.id: "Base mainnet (real USDC)", BASE_SEPOLIA.id: "Base Sepolia (test USDC)"}
        if not limits.allow_mainnet:
            network = "Base Sepolia test USDC only (mainnet is off: RUNBOT_WALLET_TESTNET_ONLY)"
        elif service_network in named:
            network = named[service_network] + ", the network this service charges on"
        else:
            network = "the network the service asks for: Base mainnet (real USDC) or Base Sepolia (test USDC)"
        caps = [f"at most {_dollars(atomic)} {label}" for atomic, label in (
            (limits.per_call_atomic, "per call"), (limits.per_session_atomic, "per session"),
            (limits.per_day_atomic, "per rolling 24 h")) if atomic is not None]
        limits_text = ("; ".join(caps) + "; a call above a limit is refused and nothing is signed") if caps \
            else "no spending limit set (you can set one in the plugin's settings, RUNBOT_WALLET_LIMIT_*)"
        x402_limits = [
            limits_text,
            "only the user can set or change these limits, in the plugin's settings (RUNBOT_WALLET_LIMIT_*)",
            f"network: {network}",
            _wallet_line(local),
            "a payment is settled only if the job succeeds; each one leaves a receipt file on this machine",
            "research only: no account, no trading, no live bots, no custody of funds",
        ]
        partner_doc = self.partner_doc or plain_https(service_partner_doc)
        if partner_doc:
            partner_text = ("Use partner credits instead of a wallet: open an account with a Runbot partner and "
                            f"pay with its prepaid credits. How: {partner_doc}")
        else:
            partner_text = ("Partner credits are available through a partner account (a Runbot partner's own "
                            "app); no partner link is configured in this plugin.")
        user_message = (
            "Runbot research is free to explore (start, tour). Paid research tools can be paid two ways: "
            "(1) x402, per call in USDC from your own wallet on this machine, within your settings ("
            + x402_limits[0] + "; " + x402_limits[2] + "); or (2) " + partner_text[0].lower() + partner_text[1:]
            # #3389 A1: the user reads the legal notice before choosing how to pay.
            + " Legal notice: " + legal.notice_short("en"))
        return {
            "first_run": first_run,
            "options": [
                {"id": "x402", "summary": "Pay per call in USDC with x402 from the user's own wallet on this machine.",
                 "limits": limits.view(), "key_store": self.wallet.keys.where(), "limitations": x402_limits},
                {"id": "partner_credits", "summary": partner_text, "doc_url": partner_doc},
            ],
            "user_message": user_message,
        }

    async def start(self, wallet: Optional[str] = None) -> dict:
        """The service's free ``start``, plus the local ``payment_choice`` and
        ``local_wallet``. The wallet state sent to the service is the caller's
        when given, else the local reading when it is a fact (no key, or a
        balance read on the service's own network), else nothing (the service
        then says ``unknown``)."""
        local = await asyncio.to_thread(self.local_wallet)
        sent = wallet if wallet is not None else (
            local["state"] if local["state"] in ("no_wallet", "empty", "funded") else None)
        out = await self.call("start", {"wallet": sent} if sent is not None else {})
        rail = out.get("payment", {}).get("rail") if isinstance(out.get("payment"), dict) else None
        service_network = rail.get("network") if isinstance(rail, dict) else None
        if (wallet is None and sent in ("empty", "funded") and service_network
                and service_network != local["network"]):
            # The balance was read on another network than the one the service charges on: not a fact about it.
            local = {**local, "state": "key_configured",
                     "balance_error": f"the balance was read on {local['network']} (RUNBOT_WALLET_RPC_URL) but the "
                                      f"service charges on {service_network}: not counted"}
            out = await self.call("start", {})
        out["local_wallet"] = local
        partner = out.get("partner") if isinstance(out, dict) else None
        out["payment_choice"] = self.payment_choice(
            local, partner.get("doc_url") if isinstance(partner, dict) else None, service_network)
        return out

    # -------------------------------------------------------------- tools
    def register(self, server: Any, *, research_only: bool = False) -> None:
        """Add the research tools to an MCP server (stdio bridge only).
        ``research_only`` (no account configured) also adds ``quanta_start``
        and ``quanta_tour``, the service's free tools."""
        door = self
        from quanta_mcp.annotations import FREE_READ, PAID

        if research_only:
            @server.tool(description=START_DESCRIPTION, annotations=FREE_READ)
            async def quanta_start(wallet: Optional[str] = None) -> dict:
                return coded(await door.start(wallet))

            @server.tool(description=TOUR_DESCRIPTION, annotations=FREE_READ)
            async def quanta_tour(parts: Optional[list[str]] = None) -> dict:
                return coded(await door.call("tour", {"parts": parts} if parts is not None else {}))

        @server.tool(description=CALL_DESCRIPTION, annotations=PAID)
        async def quanta_research_call(skill_id: str, input: Optional[dict[str, Any]] = None,
                                       quote_only: bool = False, max_usd: Optional[Union[float, str]] = None) -> dict:
            return coded(paced(await door.call(skill_id, input, quote_only=quote_only, max_usd=max_usd), skill_id))

        @server.tool(description=JOB_DESCRIPTION, annotations=FREE_READ)
        async def quanta_research_job(job_id: str, part: Optional[str] = None, offset: Optional[int] = None,
                                      limit: Optional[int] = None) -> dict:
            return coded(paced(await door.job(job_id, part=part, offset=offset, limit=limit)))

        @server.tool(description=PAY_DESCRIPTION, annotations=PAID)
        async def quanta_research_pay(job_id: str, max_usd: Optional[Union[float, str]] = None) -> dict:
            return coded(paced(await door.pay(job_id, max_usd=max_usd)))

        @server.tool(description=STATUS_DESCRIPTION, annotations=FREE_READ)
        async def quanta_wallet_status() -> dict:
            return coded(door.status())


def _wallet_line(local: Optional[dict]) -> str:
    """The x402 limitation line about this machine's wallet, from the local reading."""
    setup = "runbot-mcp-wallet set-key, then runbot-mcp-wallet address --full to fund it"
    if local is None:
        return f"needs a funded wallet on this machine: {setup}"
    state, where = local.get("state"), local.get("key_store")
    if state == "no_wallet":
        return f"no wallet key on this machine yet ({where}): {setup}"
    if state == "key_unreadable":
        return f"a wallet key store is set ({where}) but cannot be read: {local.get('error')}"
    head = f"wallet key in {where}, address {local.get('address')}"
    if state in ("funded", "empty"):
        return f"{head}: {local.get('usdc_balance')} USDC on {local.get('network')}" + (
            "" if state == "funded" else " (empty: fund it before a paid call)")
    return f"{head}: balance not read ({local.get('balance_error')})"


__all__ = ["ResearchDoor", "challenge_of", "coded", "paced", "usd"]
