"""A fake Quanta A2A door for the MCP door's tests: the event shapes of the
real one (plan fact 10 / ``app2.py`` prototype), an httpx transport for
in-process tests, and a loopback HTTP server for the stdio test."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

TOKEN = "qa2a_" + "T" * 43
SECRET_SERVER_TEXT = "Traceback: db password=hunter2"


def _task(tid, cid, state, artifacts=(), message=None):
    t = {"id": tid, "contextId": cid, "status": {"state": state}, "artifacts": list(artifacts)}
    if message is not None:
        t["status"]["message"] = message
    return t


def _answer(text, append=False, last=False):
    return {"artifactUpdate": {"taskId": "t", "contextId": "c", "append": append, "lastChunk": last,
                               "artifact": {"artifactId": "answer", "name": "answer", "parts": [{"text": text}]}}}


def _status(state, tid="t-1", cid="c-1", message=None):
    st = {"state": state}
    if message is not None:
        st["message"] = message
    return {"statusUpdate": {"taskId": tid, "contextId": cid, "status": st}}


QUOTE = {"quote_id": "q" * 32, "skill": "strategy.converse", "max_credits_per_turn": 300,
         "credits_left_today": 500, "expires_at": "2026-11-13T12:10:00+00:00"}
#: #3033/#3090 — the delete's out-of-band approval request and its result.
DELETE_QUOTE = {"approval_id": "0f0e0d0c-0b0a-4909-8807-0605040302dd", "skill": "strategy.delete", "credits": 0,
                "details": {"action": "move_to_trash", "strategy_id": "s-1", "strategy_name": "BTC MR",
                            "restorable": True},
                "expires_at": "2026-11-13T12:10:00+00:00", "credits_left_today": 500,
                "approve_url": "https://q.example/settings?approval=0f0e0d0c-0b0a-4909-8807-0605040302dd#agents"}
DELETED = {"strategy_id": "s-1", "strategy_name": "BTC MR", "deleted": True, "restorable": True,
           "where": "the app's trash: the user can restore it from there"}
#: #3042 — the rename's level-1 in-band ask and its result.
RENAME_QUOTE = {"quote_id": "n" * 32, "skill": "strategy.rename", "max_credits_per_turn": 300,
                "credits_left_today": 500, "expires_at": "2026-11-13T12:10:00+00:00"}
RENAMED = {"strategy_id": "s-1", "previous_name": "BTC MR", "strategy_name": "BTC MR v2", "renamed": True}
#: #3138 row 2.3 — a cloned strategy.
CLONED = {"source_strategy_id": "s-1", "strategy_id": "s-9", "strategy_name": "Copy of BTC MR",
          "parent_strategy_id": "s-1", "linked_to_engine": True, "live": False, "running": False}
#: Agent-native plan 2.5 — a strategy file checked, and imported.
VALIDATION = {"valid": True, "content_hash": "sha256:" + "ab" * 32, "contract_type": "perp",
              "market": "Binance:BTCUSDT", "errors": [], "app_import_would_change": []}
IMPORTED = {"strategy_id": "s-8", "strategy_name": "Imported", "contract_type": "perp",
            "content_hash": "sha256:" + "ab" * 32, "linked_to_engine": True, "window_replacements": [],
            "live": False}
#: A refused file's named errors (the import's refusal data part).
IMPORT_ERRORS = [{"code": "invalid_params", "path": "params.indicators.0.configs.period",
                  "message": "Expected a whole number (integer), got 14.5."}]


def _renamed(tid, cid):
    return [_status("TASK_STATE_WORKING", tid, cid),
            {"artifactUpdate": {"artifact": {"name": "strategy-renamed", "parts": [{"data": RENAMED}]}}},
            _status("TASK_STATE_COMPLETED", tid, cid)]


BT_QUOTE = {"credits": 2, "operation": "backtest", "tier": "basic", "window_days": 180,
            "requested_window": ["2026-01-01", "2026-06-30"]}
BT_RESULT = {"strategy_id": "s-1", "status": "completed", "tier": "basic", "credits_charged": 2,
             "joined_existing_run": False,
             "window": {"requested": ["2026-01-01", "2026-06-30"], "effective": ["2026-01-31", "2026-06-30"],
                        "clamped": True},
             "metrics": {"total_return_pct": 12.5, "total_trades": 42}}


OPT_QUOTE = {"credits": 38, "operation": "optimization", "duration_secs": 120, "speed": "1", "review_first": True,
             "note": "No refund if the search is stopped early."}
OPT_LAUNCH = {"strategy_id": "s-1", "credits_charged": 38, "duration_secs": 120, "speed": "1", "status": "running"}
OPT_RESULT = {"strategy_id": "s-1", "status": "completed", "credits_charged": 38, "duration_secs": 120,
              "speed": "1", "applied": False, "result_unavailable": False,
              "variants": [{"name": "best_score", "apr": 31.2, "trade_count": 40, "degenerate": False,
                            "is_baseline": False}]}


#: #2997 — optimize.read and optimize.apply.
OPT_RUN = "33333333-aaaa-4bbb-8ccc-000000000003"
OPT_STATE = {"strategy_id": "s-1", "run_id": OPT_RUN, "status": "completed", "progress": None,
             "variants": [{"name": "best_score", "apr": 31.2, "changes": [
                 {"path": "indicators[0].length", "label": "Rsi · length", "before": 14, "after": 21}]}]}
APPLY_QUOTE = {"credits": 0, "operation": "apply_variant", "variant": "best_score", "run_id": OPT_RUN,
               "note": "Free: this run was paid at launch."}
APPLY_RESULT = {"strategy_id": "s-1", "run_id": OPT_RUN, "variant": "best_score", "status": "applied",
                "credits_charged": 0, "current_variant": "best_score",
                "verification": {"status": "started", "running": True}}


EXP_QUOTE = {"credits": 250, "operation": "expedition", "preset": "quick", "reserved_up_front": 250,
             "note": "The full amount is reserved at launch; what the expedition does not spend comes back."}
EXP_LAUNCH = {"expedition_id": "e0e0e0e0-1111-4222-8333-444444444444", "credits_reserved": 250, "preset": "quick",
              "market": "Binance:BTCUSDT"}
EXP_RESULT = {"expedition_id": EXP_LAUNCH["expedition_id"], "state": "completed", "preset": "quick",
              "market": "Binance:BTCUSDT", "credits_reserved": 250,
              "budget": {"ceiling": 250, "spent": 90, "returned": 160, "escrow_state": "closed"}, "report_ready": True}
EXP_BOARD = {"id": EXP_LAUNCH["expedition_id"], "state": "running", "phase": "round",
             "budget": {"ceiling": 250, "spent": 12}}
#: #2939 / #2940 — the two free reads.
MARKETS = {"markets": [{"code": "Hyperliquid:BTCUSDC", "label": "BTC / USDC · Hyperliquid", "venue": "Hyperliquid",
                        "kind": "perps", "timeframes_secs": [900, 3600]}],
           "truncated": False, "venues": [{"id": "perps", "label": "Perps", "open": True}],
           "defaults": {"market": "Hyperliquid:BTCUSDC", "timeframe_secs": 3600}}
#: #3304 — markets.read with FEATURE_PREDICTFUN on: Predict.fun's round, research only.
PF_STRATEGY = "s-pf"
PF_MARKET = {"code": "PredictFun:PredictFun_BTC_5", "label": "Predict.fun", "venue": "Predict.fun",
             "kind": "predictfun", "timeframes_secs": [300], "assets": ["BTC"], "expedition": False,
             "data_range": {"first_day": "2026-06-13",
                            "gaps": [{"start": "2026-11-25T00:00:00Z", "end": "2026-11-27T09:50:00Z"}]},
             "note": "Research only."}
MARKETS_PF = {**MARKETS, "markets": [*MARKETS["markets"], PF_MARKET]}
PF_LIVE_REFUSAL = ("Live deploy is not yet available for this contract type — deploy in paper mode. Live "
                   "trading runs on Polymarket and GLGL; perp live is not built yet (issue #563).")
#: #3029 — an ``operations.read`` result.
OPERATIONS = {"operations": [{"task_id": "t-op", "kind": "optimization", "strategy_id": "s-1",
                              "started_at": "2026-11-19T19:26:15+00:00"}],
              "running": 1, "max_concurrent_operations": 4, "expeditions": [], "expeditions_running": 0,
              "max_running_expeditions": 1}
#: Epic #3138 row 4.1 — the risk-reducing live actions.
BOT_STOPPED = {"bot_id": "live:c-1", "strategy_id": "s-1", "venue": "parimutuel", "result": "stopped",
               "stopped": True}
BOTS_STOPPED = {"scope": "own", "found": 2, "stopped": 2, "failed": 0}
GRANT_REVOKED = {"status": "revoked", "voided_approvals": 0, "live_bots": {"found": 1, "stopped": 1, "failed": 0}}
#: Epic #3138 row 5.1 — the live launch.
BOT_LAUNCHED = {"action_id": "a-1", "bot_id": "live:c-9", "strategy_id": "s-1", "version_id": "v-1",
                "venue": "polymarket", "capital_usd": "100", "stake_usd": "5.00", "sizing": "fixed",
                "launched": True, "live": True}
BOT_RESTAKED = {**BOT_LAUNCHED, "replaced_bot_id": "live:c-1", "change": "decrease", "restaked": True}

#: Epic #3138 row 2.1 — the three bot reads.
BOTS = {"bots": [{"bot_id": "paper:101", "mode": "paper", "venue": "perp", "state": "running"}], "total": 1,
        "has_more": False, "next_offset": None, "complete": False, "unavailable_contract_types": ["polymarket"]}
BOT = {"bot_id": "paper:101", "mode": "paper", "simulated": True, "go_live": {"allowed": False}}
BOT_TRADES = {"bot_id": "live:c-1", "trades": [{"signal_price": "0.5", "fill_price": "0.52", "skipped": False}],
              "next_cursor": None, "has_more": False}
READINESS = {"strategy_id": "s-1", "venue": "polymarket", "live_supported": True, "ready": False}
TRADES = {"strategy_id": "s-1", "total": 1, "total_trades": 1, "offset": 0, "limit": 50, "has_more": False,
          "next_offset": None, "trades": [{"entry_time": "a", "exit_time": "b", "side": "long", "entry_price": 1.0,
                                           "exit_price": 2.0, "pnl": 1.0, "pnl_pct": 100.0}]}
#: #2982 — a ``backtest.read`` result.
SUMMARY = {"strategy_id": "s-1", "available": True, "metrics": {"quanta_score": 25.0},
           "equity_curve": [{"t": 1.0, "v": 100.0}], "drawdown_curve": [{"t": 1.0, "drawdown_pct": 0.0}],
           "score": {"quanta_score": 25.0, "factors": [], "adjustments": []}, "score_breakdown_available": True}

#: Plan 2.7 — a ``backtest.batch`` quote and result.
BATCH_QUOTE = {"credits": 20, "unit_credits": 10, "operation": "backtest", "what_if": True, "units": 2}
BATCH_RESULT = {"strategy_id": "s-1", "units": 2, "completed": 1, "refused": 1, "failed": 0,
                "credits_quoted": 20, "credits_charged": 10,
                "results": [{"index": 0, "status": "completed", "changes": [], "credits_charged": 10},
                            {"index": 1, "status": "refused", "code": "engine_refused", "credits_charged": 0}]}

#: Plan 2.7 — a ``trades.aggregate`` result.
AGGREGATE = {"strategy_id": "s-1", "available": True, "group_by": "month",
             "total": {"trades": 2, "wins": 1, "losses": 1, "win_rate": 50.0, "pnl_sum": 0.5},
             "buckets": [{"key": "2026-10", "trades": 2, "wins": 1, "losses": 1, "win_rate": 50.0,
                          "pnl_sum": 0.5}], "note": "Simulated backtest."}

#: #2998 — a strategy's export (strategy.read), a parameter set by path, a what-if.
STRATEGY_EXPORT = {"strategy_id": "s-1", "export": {"name": "BTC MR", "notes": ".",
                                                    "params": {"tradeSizes": {"ignorePricesHigh": {"price": 0.62}}},
                                                    "backtestInputDatas": {"market": "BTC-PERP"},
                                                    "contractType": "perp", "version": "1.1.13"},
                   "live_start_at": "2026-11-01T00:00:00+00:00", "version_id": "v-1"}
PARAM_SET = {"strategy_id": "s-1", "path": "tradeSizes.ignorePricesHigh.price", "before": 0.62, "after": 0.57,
             "changed": True, "version_created": True, "version_id": "v-2",
             "live_start_at": "2026-11-20T00:00:00+00:00", "corrections": [], "other_changes": []}
WHAT_IF_QUOTE = {"credits": 10, "operation": "backtest", "what_if": True, "tier": "pro", "changes": 1}

# P4-A: the deep link to THIS request, on the configured base.
APPROVE_URL = "https://q.example/settings?approval=0f0e0d0c-0b0a-4909-8807-060504030201#agents"
#: The door's own status sentence: never part of the in-band user_message.
AUTH_STATUS_TEXT = "This request needs the user's approval in the app."
APPROVAL = {"approval_id": "0f0e0d0c-0b0a-4909-8807-060504030201", "skill": "backtest.run", "credits": 2,
            "details": {"tier": "basic"}, "expires_at": "2026-11-14T12:15:00+00:00", "credits_left_today": 500,
            "max_credits_per_operation": 150, "approve_url": APPROVE_URL}


class FakeDoor:
    """``level`` 2 runs a turn at once; 1 waits AUTH_REQUIRED for the user's
    approval (P3: a charged skill), and a follow-up on it is a -32004;
    ``inband=True`` keeps P1's input-required quote → confirm flow (an
    uncharged writing skill)."""

    def __init__(self, level: int = 2, inband: bool = False):
        self.level = level
        self.inband = inband
        self.requests: list[dict[str, Any]] = []
        self.status_override: int | None = None
        self.rpc_error: dict | None = None
        #: P4-A: what successive GetTask calls answer (the last one repeats);
        #: None = a completed chat turn (the P1 behaviour).
        self.get_task_states: list[str] | None = None
        #: #2997: the task metadata GetTask answers with (an operation's progress).
        self.get_task_metadata: dict | None = None
        #: Plan 2.1: what successive WaitTask calls answer, [(state, timedOut)].
        self.wait_answers: list[tuple[str, bool]] | None = None

    # ------------------------------------------------------------ the logic
    def handle(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict, bytes]:
        self.requests.append({"method": method, "path": path, "headers": headers, "body": body})
        if path == "/.well-known/agent-card.json":
            return 200, {"content-type": "application/json"}, b'{"name": "fake", "skills": []}'
        if path != "/api/a2a" or method != "POST":
            return 404, {}, b"no"
        if headers.get("authorization") != f"Bearer {TOKEN}":
            return 401, {"content-type": "application/json"}, json.dumps({"error": SECRET_SERVER_TEXT}).encode()
        if self.status_override is not None:
            return self.status_override, {"retry-after": "7"}, SECRET_SERVER_TEXT.encode()
        rpc = json.loads(body)
        if self.rpc_error is not None:
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "error": self.rpc_error}).encode()
        m = rpc["method"]
        params = rpc["params"]
        if m == "CancelTask":
            if params["id"] == "t-done":
                return 200, {"content-type": "application/json"}, json.dumps({"jsonrpc": "2.0", "id": rpc["id"],
                    "error": {"code": -32002, "message": SECRET_SERVER_TEXT}}).encode()
            task = _task(params["id"], "c-1", "TASK_STATE_CANCELED", message={"parts": [
                {"text": "Canceled."}, {"data": {"code": "canceled", "credits_charged": 2, "refunded": False}}]})
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "result": task}).encode()
        if m == "WaitTask":
            # Plan 2.1: the door's long-poll — ``wait_answers`` = [(state, timedOut), …] (the last repeats).
            if params.get("id") == "t-unknown":
                return 200, {"content-type": "application/json"}, json.dumps({"jsonrpc": "2.0", "id": rpc["id"],
                    "error": {"code": -32001, "message": SECRET_SERVER_TEXT}}).encode()
            answers = self.wait_answers or [("TASK_STATE_COMPLETED", False)]
            state, timed_out = answers.pop(0) if len(answers) > 1 else answers[0]
            task = self._task_in(params["id"], state)
            if self.get_task_metadata is not None:
                task["metadata"] = dict(self.get_task_metadata)
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "result": {"task": task, "timedOut": timed_out,
                                                               "waitedMs": 50_000 if timed_out else 10}}).encode()
        if m == "GetTask" and params["id"] == "t-unknown":
            return 200, {"content-type": "application/json"}, json.dumps({"jsonrpc": "2.0", "id": rpc["id"],
                "error": {"code": -32001, "message": SECRET_SERVER_TEXT}}).encode()
        if m == "GetTask" and self.get_task_states is not None:
            state = self.get_task_states.pop(0) if len(self.get_task_states) > 1 else self.get_task_states[0]
            task = self._task_in(params["id"], state)
            if self.get_task_metadata is not None:
                task["metadata"] = dict(self.get_task_metadata)
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "result": task}).encode()
        if m == "GetTask":
            task = _task(params["id"], "c-1", "TASK_STATE_COMPLETED",
                         [{"artifactId": "answer", "name": "answer", "parts": [{"text": "Done."}]}])
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "result": task}).encode()
        if m == "SendMessage" and any(isinstance(p.get("data"), dict) and p["data"].get("skill") == "expedition.read"
                                      for p in params["message"]["parts"]):
            task = _task("t-r", "c-r", "TASK_STATE_COMPLETED",
                         [{"artifactId": "b", "name": "expedition-board", "parts": [{"data": EXP_BOARD}]}])
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "result": {"task": task}}).encode()
        for skill, artifact, data in (("markets.read", "markets", MARKETS), ("backtest.trades", "backtest-trades",
                                                                           TRADES),
                                      ("backtest.read", "backtest-summary", SUMMARY),
                                      ("strategy.read", "strategy-export", STRATEGY_EXPORT),
                                      ("optimize.read", "optimization-state", OPT_STATE),
                                      ("operations.read", "operations", OPERATIONS),
                                      ("bot.list", "bots", BOTS), ("bot.read", "bot", BOT),
                                      ("bot.readiness", "bot-readiness", READINESS),
                                      ("bot.trades", "bot-trades", BOT_TRADES),
                                      ("trades.aggregate", "backtest-trades-aggregate", AGGREGATE),
                                      ("strategy.validate", "strategy-validation", VALIDATION),
                                      ("bot.stop", "bot-stopped", BOT_STOPPED),
                                      ("bot.stop_all", "bots-stopped", BOTS_STOPPED),
                                      ("grant.revoke", "grant-revoked", GRANT_REVOKED)):
            if m == "SendMessage" and any(isinstance(p.get("data"), dict) and p["data"].get("skill") == skill
                                          for p in params["message"]["parts"]):
                task = _task("t-m", "c-m", "TASK_STATE_COMPLETED",
                             [{"artifactId": "m", "name": artifact, "parts": [{"data": data}]}])
                return 200, {"content-type": "application/json"}, json.dumps(
                    {"jsonrpc": "2.0", "id": rpc["id"], "result": {"task": task}}).encode()
        if m == "SendMessage":
            task = _task("t-p", "c-p", "TASK_STATE_COMPLETED",
                         [{"artifactId": "p", "name": "portfolio",
                           "parts": [{"data": {"strategies": [{"id": "s-1"}], "credits": {"balance": 9}}}]}])
            return 200, {"content-type": "application/json"}, json.dumps(
                {"jsonrpc": "2.0", "id": rpc["id"], "result": {"task": task}}).encode()
        if m == "SendStreamingMessage":
            events = self._stream_events(params["message"])
            if events == "AWAITING":  # the door refuses before the SDK: a plain JSON-RPC error
                return 200, {"content-type": "application/json"}, json.dumps({"jsonrpc": "2.0", "id": rpc["id"],
                    "error": {"code": -32004, "message": SECRET_SERVER_TEXT}}).encode()
            lines = b"".join(b"data: " + json.dumps({"jsonrpc": "2.0", "id": rpc["id"], "result": e}).encode()
                             + b"\n\n" for e in events)
            return 200, {"content-type": "text/event-stream"}, lines
        return 200, {}, b"{}"

    def _task_in(self, tid: str, state: str) -> dict:
        """A backtest task as GetTask shows it in ``state`` (P4-A waits)."""
        quote = {"artifactId": "q", "name": "quote", "parts": [{"data": APPROVAL}]}
        if state == "TASK_STATE_AUTH_REQUIRED":
            return _task(tid, "c-1", state, [quote], {"parts": [
                {"text": AUTH_STATUS_TEXT},
                {"data": {"code": "approval_required", "approval_id": APPROVAL["approval_id"],
                          "approve_url": APPROVE_URL, "expires_at": APPROVAL["expires_at"]}}]})
        if state == "TASK_STATE_REJECTED":
            return _task(tid, "c-1", state, [quote], {"parts": [
                {"text": "The user declined this request. Nothing was charged."},
                {"data": {"code": "approval_denied"}}]})
        if state == "TASK_STATE_COMPLETED":
            return _task(tid, "c-1", state, [quote, {"artifactId": "r", "name": "backtest-result",
                                                     "parts": [{"data": BT_RESULT}]}])
        return _task(tid, "c-1", state, [quote])

    def _stream_events(self, msg: dict) -> list[dict]:
        datas = [p["data"] for p in msg.get("parts", []) if "data" in p]
        confirm = next((d.get("confirm") for d in datas if isinstance(d, dict) and "confirm" in d), None)
        if msg.get("taskId"):  # a follow-up: the first event is NOT a task
            tid, cid = msg["taskId"], msg.get("contextId")
            if confirm == RENAME_QUOTE["quote_id"]:  # #3042: a level-1 rename, confirmed
                return _renamed(tid, cid)
            if self.level == 1 and not self.inband:
                return "AWAITING"
            if confirm != QUOTE["quote_id"]:
                return [_status("TASK_STATE_REJECTED", tid, cid, {"parts": [
                    {"text": "The confirmation does not match."}, {"data": {"code": "confirmation_invalid"}}]})]
            return [_status("TASK_STATE_WORKING", tid, cid), _answer("Built", last=False),
                    _answer("Built ETH.", last=True),
                    {"artifactUpdate": {"artifact": {"name": "strategy", "parts": [{"data": {"id": "s-2", "name": "E"}}]}}},
                    _status("TASK_STATE_COMPLETED", tid, cid)]
        cid = msg.get("contextId") or "c-1"
        first = {"task": _task("t-1", cid, "TASK_STATE_SUBMITTED")}
        if any(isinstance(d, dict) and d.get("skill") == "strategy.delete" for d in datas):
            # #3090: always the USER's approval, at every level (out of band);
            # the later events prove the tool stopped reading at auth-required.
            return [first, {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": DELETE_QUOTE}]}}},
                    _status("TASK_STATE_AUTH_REQUIRED", "t-1", cid, {"parts": [
                        {"text": AUTH_STATUS_TEXT},
                        {"data": {"code": "approval_required", "approval_id": DELETE_QUOTE["approval_id"],
                                  "approve_url": DELETE_QUOTE["approve_url"],
                                  "expires_at": DELETE_QUOTE["expires_at"]}}]}),
                    _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "strategy-deleted", "parts": [{"data": DELETED}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "strategy.rename" for d in datas):
            # #3042: no extra confirmation — level 2+ renames at once, level 1 asks in band
            if self.level >= 2:
                return [first, *_renamed("t-1", cid)]
            return [first, {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": RENAME_QUOTE}]}}},
                    _status("TASK_STATE_INPUT_REQUIRED", "t-1", cid, {"parts": [
                        {"text": "This run needs your confirmation: send the quote id back."},
                        {"data": {"code": "confirmation_required", "quote_id": RENAME_QUOTE["quote_id"]}}]})]
        imports = [d for d in datas if isinstance(d, dict) and d.get("skill") == "strategy.import"]
        if imports and self.level >= 2:
            if imports[0].get("input", {}).get("document") == "BROKEN":
                return [first, _status("TASK_STATE_REJECTED", "t-1", cid, {"parts": [
                    {"text": "Expected a whole number (integer), got 14.5."},
                    {"data": {"code": "invalid_params", "errors": IMPORT_ERRORS, "changed": False}}]})]
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "strategy-imported", "parts": [{"data": IMPORTED}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "bot.deploy"
               and (d.get("input") or {}).get("strategy_id") == PF_STRATEGY for d in datas):
            # #3304: a Predict.fun strategy — the app's own named refusal, nothing launched.
            return [first, _status("TASK_STATE_REJECTED", "t-1", cid, {"parts": [
                {"text": PF_LIVE_REFUSAL}, {"data": {"code": "live_unsupported", "venue": "predictfun"}}]})]
        if any(isinstance(d, dict) and d.get("skill") == "bot.deploy" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "bot-launched", "parts": [{"data": BOT_LAUNCHED}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "bot.restake" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "bot-restaked", "parts": [{"data": BOT_RESTAKED}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "strategy.clone" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "strategy-cloned", "parts": [{"data": CLONED}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "strategy.set_param" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "strategy-param-set", "parts": [{"data": PARAM_SET}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "backtest.what_if" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": WHAT_IF_QUOTE}]}}},
                    {"artifactUpdate": {"artifact": {"name": "backtest-result", "parts": [{"data": BT_RESULT}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "backtest.batch" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": BATCH_QUOTE}]}}},
                    {"artifactUpdate": {"artifact": {"name": "backtest-batch-result",
                                                     "parts": [{"data": BATCH_RESULT}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "backtest.run" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": BT_QUOTE}]}}},
                    _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "backtest-result", "parts": [{"data": BT_RESULT}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "expedition.run" for d in datas) and self.level >= 2:
            # hours long: these later events prove the tool left right after the launch
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": EXP_QUOTE}]}}},
                    {"artifactUpdate": {"artifact": {"name": "expedition-launch", "parts": [{"data": EXP_LAUNCH}]}}},
                    _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "expedition-result", "parts": [{"data": EXP_RESULT}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "optimize.apply" for d in datas) and self.level >= 2:
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": APPLY_QUOTE}]}}},
                    {"artifactUpdate": {"artifact": {"name": "variant-applied", "parts": [{"data": APPLY_RESULT}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if any(isinstance(d, dict) and d.get("skill") == "optimize.run" for d in datas) and self.level >= 2:
            # up to an hour: these later events prove the tool left right after the launch (#2938)
            return [first, _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": OPT_QUOTE}]}}},
                    {"artifactUpdate": {"artifact": {"name": "optimization-launch", "parts": [{"data": OPT_LAUNCH}]}}},
                    _status("TASK_STATE_WORKING", "t-1", cid),
                    {"artifactUpdate": {"artifact": {"name": "optimization-result", "parts": [{"data": OPT_RESULT}]}}},
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if self.level == 1 and not self.inband:
            # P3: the stream stays open across the user's decision; these later
            # events prove the MCP tool stopped reading at auth-required.
            return [first, {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": APPROVAL}]}}},
                    _status("TASK_STATE_AUTH_REQUIRED", "t-1", cid, {"parts": [
                        {"text": AUTH_STATUS_TEXT},
                        {"data": {"code": "approval_required", "approval_id": APPROVAL["approval_id"],
                                  "approve_url": APPROVE_URL, "expires_at": APPROVAL["expires_at"]}}]}),
                    _status("TASK_STATE_WORKING", "t-1", cid),
                    _status("TASK_STATE_COMPLETED", "t-1", cid)]
        if self.level == 1:
            return [first, {"artifactUpdate": {"artifact": {"name": "quote", "parts": [{"data": QUOTE}]}}},
                    _status("TASK_STATE_INPUT_REQUIRED", "t-1", cid, {"parts": [
                        {"text": "This run needs your confirmation."},
                        {"data": {"code": "confirmation_required", "quote_id": QUOTE["quote_id"]}}]})]
        return [first, _status("TASK_STATE_WORKING", "t-1", cid), _answer("I built "),
                _answer("a strategy.", append=True), _status("TASK_STATE_WORKING", "t-1", cid),
                _answer("I built a strategy.", last=True),
                {"artifactUpdate": {"artifact": {"name": "strategy", "parts": [{"data": {"id": "s-1", "name": "B"}}]}}},
                _status("TASK_STATE_COMPLETED", "t-1", cid)]

    # ------------------------------------------------------------ httpx transport
    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            status, headers, body = self.handle(request.method, request.url.path,
                                                {k.lower(): v for k, v in request.headers.items()}, request.content)
            return httpx.Response(status, headers=headers, content=body)
        return httpx.MockTransport(handler)

    # ------------------------------------------------------------ loopback HTTP server
    def serve(self) -> tuple[str, ThreadingHTTPServer]:
        door = self

        class H(BaseHTTPRequestHandler):
            def _do(self):
                n = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(n) if n else b""
                status, headers, out = door.handle(self.command, self.path,
                                                   {k.lower(): v for k, v in self.headers.items()}, body)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = _do
            do_POST = _do

            def log_message(self, *a):  # quiet
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{srv.server_address[1]}", srv
