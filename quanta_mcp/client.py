"""A minimal A2A 1.0 JSON-RPC client of ONE Quanta door (#2897 P1 PR-C).

Security rules (pinned by ``tests/``):

* the token is read from a FILE (``RUNBOT_A2A_TOKEN_FILE``; pre-1.0:
  ``QUANTA_A2A_TOKEN_FILE``) that must be mode
  0600; it is re-read on every call (rotation without restart) and is never a
  tool argument, a tool result, an error message or a log line. (P4-C) The
  hosted endpoint has no file: each tool call gets a client bound to THAT
  call's own bearer (``token_source``, through :meth:`A2AClient.for_call`);
* the client can build exactly two URLs: the Agent Card and ``/api/a2a``
  (:data:`ALLOWED_PATHS`) — "through the same chokepoint" means no other
  Quanta endpoint is reachable from the door;
* the base URL must be ``https://`` (``http://`` only on a loopback host);
* a failed call is reduced to a code and a FIXED sentence: the response body
  of a failed call is never echoed (it may carry text we do not control);
* (P4-A) an ``auth_required`` result carries ``user_message`` — a sentence
  built from OUR words and the door's typed fields only (the skill through a
  fixed map, the quoted credits, the expiry, the approve link) — and
  ``next_step``. The link is shown only when it points at the configured base's
  ``/settings`` page; a foreign link is dropped everywhere in the result.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional
from urllib.parse import urlsplit

import httpx

from quanta_mcp import __version__
from quanta_mcp.files import readable_by_others
from quanta_mcp.settings import setting

CARD_PATH = "/.well-known/agent-card.json"
RPC_PATH = "/api/a2a"
#: The ONLY paths this client can reach.
ALLOWED_PATHS = (CARD_PATH, RPC_PATH)

USER_AGENT = f"runbot-mcp/{__version__}"

#: Fixed sentences per failure code: what a caller (and the model behind it) sees.
MESSAGES = {
    "unauthorized": "The Quanta token was refused (revoked, suspended, expired or wrong). Ask the user for a new grant.",
    # #2953: never a fixed delay — DoorError appends the door's own retry_after (in seconds) when it sent one.
    "rate_limited": "Too many requests to Quanta: this user's request budget is spent.",
    # #3041: the limits on calls OPEN at once (long calls hold a slot until they return); since
    # #3138 they count per USER, across all of the user's grants.
    "inflight_limit": "Too many Quanta calls are open at once for this user. Wait for one to return.",
    "stream_limit": "Too many Quanta streams are open at once for this user. Wait for one to return.",
    "wait_limit": "Too many Quanta waits are open at once for this user. Wait for one to return.",
    "too_large": "The request is too large for Quanta.",
    "unavailable": "Quanta is temporarily unavailable. Retry later.",
    "unreachable": "Quanta could not be reached.",
    "protocol": "Quanta answered something this door does not understand.",
    "task_not_found": "No such task for this grant.",
    "invalid_request": "Quanta refused the request as invalid (a follow-up needs both task_id and context_id).",
    "not_cancelable": "This task cannot be canceled (it already ended, or it is a chat turn).",
    "not_streamable": "This task cannot be streamed any more: read it with quanta_get_task.",
    # P3: a message sent to a task that waits for the user's approval in the app.
    "awaiting_approval": ("This task is waiting for the user's approval in the Quanta app; it cannot be confirmed "
                          "from here. Ask the user to approve it in the app, then call quanta_get_task."),
    "rpc_error": "Quanta refused the request.",
}

#: JSON-RPC / A2A error codes → our codes (the server's message is never shown).
_RPC_CODES = {-32001: "task_not_found", -32002: "not_cancelable", -32004: "not_streamable",
              -32602: "invalid_request", -32600: "invalid_request", -32601: "invalid_request"}

#: 429 refusal reasons (the door's ``error.data.reason``) kept as their own code; any other → rate_limited.
_LIMIT_REASONS = frozenset({"rate_limited", "inflight_limit", "stream_limit", "wait_limit"})


class DoorError(Exception):
    """A failed call: ``code`` + a fixed ``message`` (never server text).

    #2953: a limit refusal's message ends with the delay ``retry_after`` says
    (our integer, never server text), so the sentence never contradicts it."""

    def __init__(self, code: str, retry_after: Optional[int] = None):
        super().__init__(code)
        self.code = code
        self.message = MESSAGES.get(code, MESSAGES["rpc_error"])
        if code in _LIMIT_REASONS:
            self.message += (f" Retry in {retry_after} second{'' if retry_after == 1 else 's'}."
                             if retry_after is not None else " Retry later.")
        self.retry_after = retry_after

    def as_result(self) -> dict:
        out: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.retry_after is not None:
            out["retry_after"] = self.retry_after
        return out


class ConfigError(Exception):
    """The door refuses to start (bad URL, bad token file). Message has no secret."""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_base_url(url: str) -> str:
    parts = urlsplit(url or "")
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ConfigError("RUNBOT_A2A_URL must be an https:// URL")
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise ConfigError("RUNBOT_A2A_URL must be https:// (http:// is allowed on a loopback host only)")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ConfigError("RUNBOT_A2A_URL must be a plain base URL")
    return url.rstrip("/")


def read_token(path: Path) -> str:
    """The token in ``path``; refuses a file readable or writable beyond its owner
    (POSIX; on Windows the mode bits carry no such fact and the ACL rules)."""
    try:
        st = os.stat(path)
    except OSError:
        raise ConfigError("RUNBOT_A2A_TOKEN_FILE does not exist or cannot be read") from None
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError("RUNBOT_A2A_TOKEN_FILE is not a regular file")
    if readable_by_others(st):  # POSIX bits only: Windows reports 0o666 for any file (quanta_mcp.files)
        raise ConfigError("RUNBOT_A2A_TOKEN_FILE must be mode 600 (chmod 600 it)")
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise ConfigError("RUNBOT_A2A_TOKEN_FILE is empty")
    return token


@dataclass(frozen=True)
class DoorConfig:
    base_url: str
    #: None = no token file: the in-process hosted door (P4-C), whose token
    #: comes from each call's own request (``A2AClient(token_source=...)``).
    token_file: Optional[Path] = None

    @classmethod
    def in_process(cls, base_url: str) -> "DoorConfig":
        """The hosted door's config (P4-C): the door's configured public base,
        no token file. The base is never dialled — the transport is in process."""
        return cls(check_base_url(base_url), None)

    @classmethod
    def from_env(cls, env: Optional[dict] = None) -> "DoorConfig":
        env = os.environ if env is None else env
        base = check_base_url(setting(env, "A2A_URL", "") or "")
        raw = setting(env, "A2A_TOKEN_FILE", "") or ""
        if not raw:
            raise ConfigError("RUNBOT_A2A_TOKEN_FILE is not set")
        path = Path(raw).expanduser()
        read_token(path)  # refuse to start on a bad file
        return cls(base, path)


class A2AClient:
    def __init__(self, config: DoorConfig, *, transport: Optional[httpx.AsyncBaseTransport] = None,
                 timeout_s: float = 900.0, token_source: Optional[Callable[[], str]] = None):
        """``token_source`` (P4-C) replaces the token file: it is called on
        every request and an empty answer is ``unauthorized``."""
        self._config = config
        self._transport = transport
        self._timeout = httpx.Timeout(timeout_s, connect=10.0)
        self._token_source = token_source

    def for_call(self, ctx: Any) -> "A2AClient":
        """The client ONE tool call uses (P4-C hook). The stdio door has a
        single caller, the token file's owner: itself. The hosted door
        overrides this to bind the call's own bearer and transport."""
        return self

    @property
    def base_url(self) -> str:
        return self._config.base_url

    def url(self, path: str) -> str:
        if path not in ALLOWED_PATHS:
            raise ValueError("this door reaches the Agent Card and /api/a2a only")
        return self._config.base_url + path

    def _token(self) -> str:
        if self._token_source is not None:
            token = self._token_source()
            if not isinstance(token, str) or not token:
                raise DoorError("unauthorized")
            return token
        if self._config.token_file is None:
            raise DoorError("unauthorized")
        try:
            return read_token(self._config.token_file)
        except ConfigError:
            raise DoorError("unauthorized") from None

    def _headers(self) -> dict[str, str]:
        token = self._token()
        return {"Authorization": f"Bearer {token}", "A2A-Version": "1.0", "User-Agent": USER_AGENT,
                "Content-Type": "application/json"}

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=self._timeout, follow_redirects=False)

    @staticmethod
    def _status_error(response: httpx.Response) -> DoorError:
        status = response.status_code
        if status == 401:
            return DoorError("unauthorized")
        if status == 429:
            # #3041: the door names which limit refused in error.data.reason; only known
            # reasons are kept (server text never reaches the caller).
            data: Any = None
            try:
                err = response.json().get("error")
                data = err.get("data") if isinstance(err, dict) else None
            except (ValueError, AttributeError, httpx.StreamError):  # #3277: an unread stream = no reason
                pass
            data = data if isinstance(data, dict) else {}
            reason = data.get("reason")
            code = reason if reason in _LIMIT_REASONS else "rate_limited"
            raw = response.headers.get("retry-after", "")
            body_raw = data.get("retry_after")
            retry = int(raw) if raw.isdigit() else (body_raw if type(body_raw) is int and body_raw > 0 else None)
            return DoorError(code, retry)
        if status == 413:
            return DoorError("too_large")
        if status >= 500 or status == 503:
            return DoorError("unavailable")
        return DoorError("protocol")

    @staticmethod
    def _rpc_error(err: Any) -> DoorError:
        code = err.get("code") if isinstance(err, dict) else None
        return DoorError(_RPC_CODES.get(code, "rpc_error"))

    @staticmethod
    def _body(method: str, params: dict) -> dict:
        return {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params}

    async def call(self, method: str, params: dict) -> dict:
        """One JSON-RPC call → its ``result`` (raises :class:`DoorError`)."""
        try:
            async with self._http() as http:
                r = await http.post(self.url(RPC_PATH), content=json.dumps(self._body(method, params)),
                                    headers=self._headers())
        except httpx.HTTPError:
            raise DoorError("unreachable") from None
        if r.status_code != 200:
            raise self._status_error(r)
        try:
            payload = r.json()
        except ValueError:
            raise DoorError("protocol") from None
        if not isinstance(payload, dict):
            raise DoorError("protocol")
        if "error" in payload:
            raise self._rpc_error(payload["error"])
        result = payload.get("result")
        if not isinstance(result, dict):
            raise DoorError("protocol")
        return result

    async def stream(self, params: dict) -> AsyncIterator[dict]:
        """``SendStreamingMessage`` → each event's ``result`` (raises :class:`DoorError`)."""
        try:
            async with self._http() as http:
                async with http.stream("POST", self.url(RPC_PATH),
                                       content=json.dumps(self._body("SendStreamingMessage", params)),
                                       headers=self._headers()) as r:
                    if r.status_code != 200:
                        # #3277: read the refusal's body first — a 429 names its limit in
                        # it, and reading an unread stream raised httpx's ResponseNotRead.
                        await r.aread()
                        raise self._status_error(r)
                    if r.headers.get("content-type", "").startswith("application/json"):
                        # The door refused before any stream (e.g. a message on a
                        # task waiting for approval): a plain JSON-RPC answer.
                        try:
                            payload = json.loads(await r.aread())
                        except ValueError:
                            raise DoorError("protocol") from None
                        if isinstance(payload, dict) and "error" in payload:
                            raise self._rpc_error(payload["error"])
                        raise DoorError("protocol")
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            event = json.loads(line[5:])
                        except ValueError:
                            raise DoorError("protocol") from None
                        if not isinstance(event, dict):
                            raise DoorError("protocol")
                        if "error" in event:
                            raise self._rpc_error(event["error"])
                        result = event.get("result")
                        if isinstance(result, dict):
                            yield result
        except httpx.HTTPError:
            raise DoorError("unreachable") from None

    async def card(self) -> dict:
        try:
            async with self._http() as http:
                r = await http.get(self.url(CARD_PATH), headers={"User-Agent": USER_AGENT})
        except httpx.HTTPError:
            raise DoorError("unreachable") from None
        if r.status_code != 200:
            raise self._status_error(r)
        return r.json()


# --------------------------------------------------------------------------- task folding
def user_message(parts: list[dict], *, task_id: Optional[str] = None, context_id: Optional[str] = None) -> dict:
    m: dict[str, Any] = {"role": "ROLE_USER", "messageId": uuid.uuid4().hex, "parts": parts}
    if task_id:
        m["taskId"] = task_id
    if context_id:
        m["contextId"] = context_id
    return {"message": m}


def _status_detail(status: dict) -> tuple[Optional[str], Optional[str], dict]:
    """(code, text, extra) of a status message (a refusal / an ask)."""
    msg = status.get("message") or {}
    code, text, extra = None, None, {}
    for p in msg.get("parts", []) if isinstance(msg, dict) else []:
        if "text" in p and text is None:
            text = p["text"]
        elif isinstance(p.get("data"), dict):
            data = dict(p["data"])
            code = data.pop("code", code)
            extra.update({k: v for k, v in data.items()
                          if k in ("retry_after", "quote_id", "credits_charged", "refunded", "approval_id",
                                   "approve_url", "expires_at", "field", "running_window", "opens_on",
                                   # #3029: what a cap_concurrent refusal counted
                                   "running_operations", "max_concurrent_operations",
                                   # plan 2.5: a refused strategy file's named errors [{code, path, message}]
                                   "errors",
                                   # #3530: a normalization refusal — what to resend
                                   "path", "other_changes", "would_store", "resend_changes")})
    return code, text, extra


#: #2997: the longest phase text a progress report carries.
PROGRESS_PHASE_MAX = 120


def _progress_of(metadata: Any) -> Optional[dict]:
    """``{percent, phase}`` of a working task's metadata (the door puts its
    operation's progress there: ``a2a/events.py``), or None."""
    if not isinstance(metadata, dict):
        return None
    pct = metadata.get("percent")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or pct != pct:
        return None
    phase = metadata.get("phase")
    phase = phase[:PROGRESS_PHASE_MAX] if isinstance(phase, str) and phase.isprintable() and phase else None
    return {"percent": max(0, min(100, int(pct))), "phase": phase}


# --------------------------------------------------------------------------- P4-A: in band
#: OUR words per skill (never the door's status text, never caller text).
APPROVAL_ACTIONS = {
    "strategy.converse": "One conversation turn",
    "backtest.run": "Backtest a strategy",
    "optimize.run": "Optimize a strategy",
    "optimize.apply": "Apply an optimization variant",
    "expedition.run": "Launch an Expedition",
    "strategy.set_param": "Change a parameter of a live strategy",
    "backtest.what_if": "What-if backtest (nothing saved)",
    "strategy.delete": "Move a strategy to the trash (restorable)",
}
APPROVAL_ACTION_DEFAULT = "Run a Quanta request"
#: Where the user decides when the link cannot be shown.
APPROVAL_IN_APP = "open Quanta, then Settings > Connected agents"
NEXT_STEP_AUTH = ("Show user_message to the user now, word for word. You cannot approve this request yourself. "
                  "Then call quanta_wait_approval with this task_id to wait for the user's decision.")
_APPROVAL_QUERY = re.compile(r"approval=[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def lossless_export(read: Any) -> Any:
    """``strategy.read``'s result with ``export`` decoded from ``export_json``.

    A2A carries ``export`` as a protobuf Value: every integer arrives as a
    double (``period`` 14 → 14.0, ``backtestRange`` too), and the strict
    validator refuses those, so the export did not round-trip (a tester's
    MCP test, 2026-11-26: 30 errors). ``export_json`` is the same document as
    text, which crosses untouched. Without it (an older door) the result is
    returned as it came."""
    if not isinstance(read, dict) or not isinstance(read.get("export_json"), str):
        return read
    doc = json.loads(read["export_json"])  # the door's own json.dumps: a failure is a real defect, not hidden
    out = {k: v for k, v in read.items() if k != "export_json"}
    out["export"] = doc
    return out


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def safe_approve_url(url: Any, base_url: Optional[str]) -> Optional[str]:
    """``url`` if it is the app's approval page on the CONFIGURED base —
    same scheme and host, path ``<base path>/settings``, no query but
    ``approval=<uuid>``, fragment ``agents`` — else None."""
    if not isinstance(url, str) or not base_url or len(url) > 512 or not url.isascii():
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return None
    try:
        got, base = urlsplit(url), urlsplit(base_url)
    except ValueError:
        return None
    if (got.scheme, got.netloc) != (base.scheme, base.netloc) or got.username or got.password:
        return None
    if got.path != base.path.rstrip("/") + "/settings" or got.fragment != "agents":
        return None
    if got.query and not _APPROVAL_QUERY.fullmatch(got.query):
        return None
    return url


def _minutes_left(expires_at: Any, now: datetime) -> Optional[int]:
    try:
        ts = datetime.fromisoformat(str(expires_at))
    except (TypeError, ValueError):
        return None
    if ts.tzinfo is None:
        return None
    return max(1, int((ts - now).total_seconds() // 60))


def approval_message(quote: Any, approve_url: Optional[str], expires_at: Any, now: datetime) -> str:
    """The sentence an assistant shows its user for an ``auth_required``
    result. Built from our words and typed fields only."""
    quote = quote if isinstance(quote, dict) else {}
    skill = quote.get("skill")
    action = APPROVAL_ACTIONS.get(skill, APPROVAL_ACTION_DEFAULT) if isinstance(skill, str) else APPROVAL_ACTION_DEFAULT
    credits = quote.get("credits")
    if isinstance(credits, int) and not isinstance(credits, bool) and credits >= 0:
        price = f"{credits:,} credit{'' if credits == 1 else 's'}"
    else:
        price = "billed after it runs"
    parts = [action, price]
    minutes = _minutes_left(expires_at if expires_at is not None else quote.get("expires_at"), now)
    if minutes is not None:
        parts.append(f"expires in {minutes} min")
    where = f"Approve or decline it here: {approve_url}" if approve_url else f"To approve or decline it, {APPROVAL_IN_APP}."
    return f"Quanta needs your approval: {' · '.join(parts)}. {where}"


class TaskView:
    """Folds A2A events (or a ``Task``) into what a tool returns.

    ``base_url`` (the door's configured base) decides whether an approve link
    may be shown; ``clock`` gives the time the expiry is counted from."""

    def __init__(self, task_id: Optional[str] = None, context_id: Optional[str] = None, *,
                 base_url: Optional[str] = None, clock: Callable[[], datetime] = _utcnow):
        self.task_id = task_id
        self.context_id = context_id
        self.base_url = base_url
        self.clock = clock
        self.state: Optional[str] = None
        self.answer = ""
        self.data: dict[str, Any] = {}
        self.status: dict = {}
        #: #2997: the last progress the door reported (percent, phase).
        self.progress: Optional[dict] = None

    def _artifact(self, artifact: dict, append: bool) -> None:
        name = artifact.get("name") or "?"
        for p in artifact.get("parts", []):
            if "text" in p and name == "answer":
                self.answer = (self.answer + p["text"]) if append else p["text"]
            elif "data" in p:
                self.data[name] = p["data"]

    def apply_task(self, task: dict) -> None:
        # On a follow-up stream the first event is not a task: keep the ids we were called with.
        self.task_id = task.get("id") or self.task_id
        self.context_id = task.get("contextId") or self.context_id
        self.status = task.get("status") or {}
        self.state = self.status.get("state") or self.state
        self.progress = _progress_of(task.get("metadata")) or self.progress
        self.answer = ""
        for art in task.get("artifacts", []) or []:
            self._artifact(art, append=False)

    def apply(self, event: dict) -> Optional[str]:
        """Fold one stream event; returns the new state on a status update."""
        if "task" in event:
            self.apply_task(event["task"])
            return self.state
        if "statusUpdate" in event:
            su = event["statusUpdate"]
            self.status = su.get("status") or {}
            self.state = self.status.get("state") or self.state
            self.progress = _progress_of(su.get("metadata")) or self.progress
            self.task_id = su.get("taskId") or self.task_id
            self.context_id = su.get("contextId") or self.context_id
            return self.state
        if "artifactUpdate" in event:
            au = event["artifactUpdate"]
            self._artifact(au.get("artifact") or {}, bool(au.get("append")))
        if "message" in event:
            self.state = self.state or "MESSAGE"
        return None

    def result(self) -> dict:
        out: dict[str, Any] = {
            "state": (self.state or "").replace("TASK_STATE_", "").lower() or None,
            "task_id": self.task_id,
            "context_id": self.context_id,
        }
        if self.answer:
            out["answer"] = self.answer
        for name in ("strategy", "quote", "portfolio", "markets", "operations"):
            if name in self.data:
                out[name] = self.data[name]
        # #2940: one page of a backtest's trades (``backtest.trades``).
        if "backtest-trades" in self.data:
            out["trades"] = self.data["backtest-trades"]
        # #2982: a backtest's full result (curves + score breakdown), and what
        # a paid call debited (every completed charged skill closes with it).
        if "backtest-summary" in self.data:
            out["summary"] = self.data["backtest-summary"]
        charge = self.data.get("charge")
        if isinstance(charge, dict) and "credits_charged" in charge:
            credits = charge["credits_charged"]  # a protobuf Struct number arrives as a float
            out["credits_charged"] = int(credits) if isinstance(credits, float) and credits.is_integer() else credits
        for name in ("backtest-result", "optimization-result", "expedition-result",
                     "backtest-batch-result"):  # plan 2.7: backtest.batch (#3179)
            if name in self.data:
                out["result"] = self.data[name]
        # P3-C: an Expedition's mission id right after its launch, and its board.
        if "expedition-launch" in self.data:
            out["launch"] = self.data["expedition-launch"]
        # #2938: an optimization's launch (the tool returns there, task_id in hand).
        if "optimization-launch" in self.data:
            out["launch"] = self.data["optimization-launch"]
        if "expedition-board" in self.data:
            out["board"] = self.data["expedition-board"]
        # #2997: a strategy's latest optimization (optimize.read), an applied
        # variant (optimize.apply), and a running operation's progress.
        if "optimization-state" in self.data:
            out["optimization"] = self.data["optimization-state"]
        # #3033: a strategy moved to the trash (strategy.delete).
        if "strategy-deleted" in self.data:
            out["result"] = self.data["strategy-deleted"]
        # #3042: a renamed strategy (strategy.rename).
        if "strategy-renamed" in self.data:
            out["result"] = self.data["strategy-renamed"]
        # #2998: a strategy's export (strategy.read) and a parameter set by path.
        if "strategy-export" in self.data:
            out["result"] = lossless_export(self.data["strategy-export"])
        if "strategy-param-set" in self.data:
            out["result"] = self.data["strategy-param-set"]
        # #3138 row 2.3: a cloned strategy (strategy.clone).
        if "strategy-cloned" in self.data:
            out["result"] = self.data["strategy-cloned"]
        # Agent-native plan 2.5: a strategy file checked (strategy.validate) and imported (strategy.import).
        for name in ("strategy-validation", "strategy-imported"):
            if name in self.data:
                out["result"] = self.data[name]
        if "variant-applied" in self.data:
            out["result"] = self.data["variant-applied"]
        # Epic #3138 row 2.1: the user's bots (bot.list / bot.read / bot.readiness).
        for name, key in (("bots", "bots"), ("bot", "bot"), ("bot-readiness", "readiness"),
                          ("bot-trades", "bot_trades")):
            if name in self.data:
                out[key] = self.data[name]
        # Agent-native plan 2.7: a backtest's trades added up (trades.aggregate).
        if "backtest-trades-aggregate" in self.data:
            out["aggregate"] = self.data["backtest-trades-aggregate"]
        # Epic #3138 row 4.1: a stop, a stop-all, the agent's own revoke.
        for name in ("bot-stopped", "bots-stopped", "grant-revoked"):
            if name in self.data:
                out["result"] = self.data[name]
        # Epic #3138 row 5.1: a live launch (bot.deploy).
        if "bot-launched" in self.data:
            out["result"] = self.data["bot-launched"]
        # Epic #3138 row 5.2: a restake (bot.restake).
        if "bot-restaked" in self.data:
            out["result"] = self.data["bot-restaked"]
        if out["state"] == "working" and self.progress is not None:
            out["progress"] = dict(self.progress)
        code, text, extra = _status_detail(self.status)
        if out["state"] in ("rejected", "failed", "input_required", "auth_required", "canceled") and (code or text):
            out["code"] = code
            out["message"] = text
            out.update(extra)
        if out["state"] == "auth_required":
            self._in_band(out)
        return out

    def _in_band(self, out: dict) -> None:
        """P4-A: ``user_message`` + ``next_step``; a foreign link dropped."""
        quote = out.get("quote") if isinstance(out.get("quote"), dict) else None
        link = None
        for holder in (out, quote):
            if holder is not None and "approve_url" in holder:
                safe = safe_approve_url(holder["approve_url"], self.base_url)
                if safe is None:
                    if holder is quote:
                        quote = out["quote"] = {k: v for k, v in quote.items() if k != "approve_url"}
                    else:
                        out.pop("approve_url")
                link = link or safe
        out["user_message"] = approval_message(quote, link, out.get("expires_at"), self.clock())
        out["next_step"] = NEXT_STEP_AUTH


ProgressFn = Callable[[int, Optional[str]], Any]
