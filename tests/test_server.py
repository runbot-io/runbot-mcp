"""The four MCP tools, in process (``mcp.Client(server)``) against the fake
A2A door: converse streams and reports progress, the L1 quote → confirm flow
keeps the ids it was called with, get_task, portfolio, fixed errors — and the
token never appears in any tool result."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fake_door import (
    APPLY_QUOTE, APPLY_RESULT, APPROVAL, APPROVE_URL, BT_QUOTE, BT_RESULT, DELETE_QUOTE, DELETED, EXP_BOARD,
    EXP_LAUNCH, EXP_QUOTE, MARKETS, OPERATIONS, OPT_LAUNCH, OPT_QUOTE, OPT_RUN, OPT_STATE, QUOTE,
    PARAM_SET, RENAME_QUOTE, BOTS, BOT, BOT_TRADES, CLONED, READINESS, RENAMED, STRATEGY_EXPORT, WHAT_IF_QUOTE,
    AGGREGATE, BATCH_QUOTE, BOT_LAUNCHED, BOT_RESTAKED, BOT_STOPPED, BOTS_STOPPED, GRANT_REVOKED, BATCH_RESULT, SECRET_SERVER_TEXT, SUMMARY, TOKEN, TRADES, FakeDoor,
)
from mcp_compat import Client

from quanta_mcp.client import A2AClient, DoorConfig
from quanta_mcp.server import build_server

TOOLS = {"quanta_portfolio", "quanta_converse", "quanta_confirm", "quanta_get_task", "quanta_backtest",
         "quanta_cancel", "quanta_optimize", "quanta_expedition_launch", "quanta_expedition_read",
         "quanta_wait_approval", "quanta_markets", "quanta_backtest_trades", "quanta_optimize_read",
         "quanta_apply_variant", "quanta_backtest_read", "quanta_delete_strategy", "quanta_rename_strategy", "quanta_strategy_read", "quanta_set_param", "quanta_what_if",
         "quanta_operations", "quanta_bots", "quanta_bot_read", "quanta_bot_readiness", "quanta_bot_trades", "quanta_strategy_clone",
         "quanta_wait", "quanta_trades_aggregate", "quanta_backtest_batch", "quanta_validate_strategy", "quanta_import_strategy",
         "quanta_bot_stop", "quanta_bot_stop_all", "quanta_revoke_grant", "quanta_bot_deploy",
         "quanta_bot_restake", "quanta_legal", "quanta_guide"}


def _server(token_file, door):
    return build_server(A2AClient(DoorConfig("https://q.example", token_file), transport=door.transport()))


def _out(res) -> dict:
    if res.structured_content is not None:
        out = res.structured_content
        return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out
    return json.loads(res.content[0].text)


async def _call(server, name, args, progress=None):
    async with Client(server) as c:
        return _out(await c.call_tool(name, args, progress_callback=progress))


@pytest.mark.asyncio
async def test_the_tools_and_their_warnings(token_file):
    async with Client(_server(token_file, FakeDoor())) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == TOOLS
    d = tools["quanta_converse"].description
    for needle in ("one agent turn", "credits", "context_id", "SHOW THE QUOTE TO THE USER", "auth_required",
                   "approve it in the Quanta app", "quanta_get_task", "cannot approve it yourself"):
        assert needle in d, needle
    c = tools["quanta_confirm"].description
    assert "input_required" in c and "does NOT work for a result that is auth_required" in c
    assert "token" not in json.dumps(tools["quanta_converse"].input_schema).lower()  # never a tool argument
    b = tools["quanta_backtest"].description
    for needle in ("COSTS", "credits", "quote", "SHOW THE QUOTE TO THE USER", "EFFECTIVE", "clamped",
                   "quanta_cancel", "charge is kept", "auth_required", "approve it in the Quanta app"):
        assert needle in b, needle
    assert "charge is kept" in tools["quanta_cancel"].description
    assert set(tools["quanta_backtest"].input_schema["properties"]) == {"strategy_id", "start", "end"}
    o = tools["quanta_optimize"].description
    for needle in ("REVIEW-FIRST", "nothing is applied", "COSTS", "credits", "quote", "no refund",
                   "SHOW THE QUOTE TO THE USER", "cap_credits_operation", "quanta_cancel", "charge is kept",
                   "auth_required", "approve it in the Quanta app"):
        assert needle in o, needle
    assert set(tools["quanta_optimize"].input_schema["properties"]) == {
        "strategy_id", "duration_secs", "speed", "backtest_duration", "paths",  # #2997: + optional paths
        "start", "end"}  # #3125 §1: + an optional explicit window
    assert tools["quanta_optimize"].input_schema.get("required") == ["strategy_id"]
    assert "token" not in json.dumps(tools["quanta_optimize"].input_schema).lower()
    assert "optimization" in tools["quanta_cancel"].description
    e = tools["quanta_expedition_launch"].description
    for needle in ("RESERVES", "credits", "quote", "comes back", "max_expedition_credits", "HOURS",
                   "quanta_expedition_read", "quanta_get_task", "SHOW THE QUOTE TO THE USER", "auth_required",
                   "approve it in the Quanta app", "quanta_cancel"):
        assert needle in e, needle
    assert set(tools["quanta_expedition_launch"].input_schema["properties"]) == {
        "preset", "market", "timeframe_secs", "direction", "brief", "max_drawdown_pct", "min_trades_per_half"}
    schema = json.dumps(tools["quanta_expedition_launch"].input_schema).lower()
    for banned in ("token", "ceiling", "request_id", "scouts", "follow_up"):
        assert banned not in schema, banned
    assert set(tools["quanta_expedition_read"].input_schema["properties"]) == {"expedition_id"}
    assert "unspent" in tools["quanta_cancel"].description


@pytest.mark.asyncio
async def test_converse_streams_reports_progress_and_returns_the_answer(token_file):
    door = FakeDoor(level=2)
    progress = []

    async def on_progress(p, total, message):
        progress.append(message)

    out = await _call(_server(token_file, door), "quanta_converse", {"message": "build a BTC strategy"}, on_progress)
    assert out["state"] == "completed" and out["task_id"] == "t-1" and out["context_id"] == "c-1"
    assert out["answer"] == "I built a strategy." and out["strategy"] == {"id": "s-1", "name": "B"}
    assert "working" in progress and progress[-1] == "completed"
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendStreamingMessage"
    assert sent["params"]["message"]["parts"] == [{"text": "build a BTC strategy"}]


@pytest.mark.asyncio
async def test_converse_with_tier_or_mode_sends_the_skill_data_part_and_context(token_file):
    door = FakeDoor()
    await _call(_server(token_file, door), "quanta_converse",
                {"message": "x", "context_id": "c-9", "model_tier": "eco", "mode": "pro"})
    m = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert m["contextId"] == "c-9"
    assert m["parts"] == [{"data": {"skill": "strategy.converse",
                                    "input": {"text": "x", "model_tier": "eco", "mode": "pro"}}}]


@pytest.mark.asyncio
async def test_l1_quote_then_confirm_keeps_the_ids_it_was_called_with(token_file):
    """The in-band flow, kept for an input_required quote (an uncharged writing skill)."""
    door = FakeDoor(level=1, inband=True)
    server = _server(token_file, door)
    first = await _call(server, "quanta_converse", {"message": "build ETH"})
    assert first["state"] == "input_required" and first["quote"] == QUOTE
    assert first["code"] == "confirmation_required"
    done = await _call(server, "quanta_confirm", {"task_id": first["task_id"], "context_id": first["context_id"],
                                                  "quote_id": first["quote"]["quote_id"]})
    assert done["state"] == "completed" and done["answer"] == "Built ETH."
    assert (done["task_id"], done["context_id"]) == ("t-1", "c-1")  # the follow-up stream starts with no task
    m = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert (m["taskId"], m["contextId"]) == ("t-1", "c-1") and m["parts"] == [{"data": {"confirm": QUOTE["quote_id"]}}]
    bad = await _call(server, "quanta_confirm", {"task_id": "t-1", "context_id": "c-1", "quote_id": "nope"})
    assert bad["state"] == "rejected" and bad["code"] == "confirmation_invalid"


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [1, 2])
async def test_delete_strategy_waits_for_the_users_approval_at_every_level(token_file, level):
    """#3090: always the USER's approval in the app — never the agent's quanta_confirm."""
    door = FakeDoor(level=level)
    server = _server(token_file, door)
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    d = tools["quanta_delete_strategy"].description
    for needle in ("trash", "restore", "NEVER", "strategy_live", "strategy_paper", "auth_required",
                   "quanta_wait_approval", "cannot approve"):
        assert needle in d, needle
    first = await _call(server, "quanta_delete_strategy", {"strategy_id": "s-1"})
    assert first["state"] == "auth_required" and first["code"] == "approval_required"
    assert first["quote"] == DELETE_QUOTE and "result" not in first
    assert first["approve_url"] == DELETE_QUOTE["approve_url"]
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert sent["parts"] == [{"data": {"skill": "strategy.delete", "input": {"strategy_id": "s-1"}}}]


@pytest.mark.asyncio
async def test_rename_strategy_renames_at_once_at_level_2_without_any_confirmation(token_file):
    """#3042: no chat turn, no extra confirmation — one call renames."""
    door = FakeDoor(level=2)
    server = _server(token_file, door)
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    d = tools["quanta_rename_strategy"].description
    for needle in ("no chat", "strategy_running", "not_found", "quanta_portfolio", "60-character"):
        assert needle in d, needle
    done = await _call(server, "quanta_rename_strategy", {"strategy_id": "s-1", "name": "BTC MR v2"})
    assert done["state"] == "completed" and done["result"] == RENAMED
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert sent["parts"] == [{"data": {"skill": "strategy.rename",
                                       "input": {"strategy_id": "s-1", "name": "BTC MR v2"}}}]
    assert not any(p.get("text") for p in sent["parts"])  # a data part, never a chat message


@pytest.mark.asyncio
async def test_rename_strategy_at_level_1_keeps_the_levels_in_band_ask(token_file):
    door = FakeDoor(level=1)
    server = _server(token_file, door)
    first = await _call(server, "quanta_rename_strategy", {"strategy_id": "s-1", "name": "BTC MR v2"})
    assert first["state"] == "input_required" and first["quote"] == RENAME_QUOTE and "result" not in first
    done = await _call(server, "quanta_confirm", {"task_id": first["task_id"], "context_id": first["context_id"],
                                                  "quote_id": first["quote"]["quote_id"]})
    assert done["state"] == "completed" and done["result"] == RENAMED


@pytest.mark.asyncio
async def test_strategy_read_returns_the_export_document_from_a_data_part(token_file):
    """#2998: the page's Export document, never a chat message."""
    door = FakeDoor(level=0)
    server = _server(token_file, door)
    done = await _call(server, "quanta_strategy_read", {"strategy_id": "s-1"})
    assert done["state"] == "completed" and done["result"] == STRATEGY_EXPORT
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert sent["parts"] == [{"data": {"skill": "strategy.read", "input": {"strategy_id": "s-1"}}}]


@pytest.mark.asyncio
async def test_set_param_sends_one_path_and_value_and_returns_the_read_back(token_file):
    door = FakeDoor(level=2)
    server = _server(token_file, door)
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    d = tools["quanta_set_param"].description
    for needle in ("no chat turn", "Begin live period", "LIVE", "auth_required", "engine_refused"):
        assert needle in d, needle
    done = await _call(server, "quanta_set_param", {"strategy_id": "s-1", "path": "tradeSizes.ignorePricesHigh.price",
                                                    "value": 0.57})
    assert done["state"] == "completed" and done["result"] == PARAM_SET
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert sent["parts"] == [{"data": {"skill": "strategy.set_param", "input": {
        "strategy_id": "s-1", "path": "tradeSizes.ignorePricesHigh.price", "value": 0.57}}}]


@pytest.mark.asyncio
async def test_what_if_shows_the_pro_quote_and_returns_the_backtest_result(token_file):
    door = FakeDoor(level=2)
    server = _server(token_file, door)
    changes = [{"path": "tradeSizes.ignorePricesHigh.price", "value": 0.57}]
    done = await _call(server, "quanta_what_if", {"strategy_id": "s-1", "changes": changes, "start": "2026-01-01",
                                                  "end": "2026-06-30"})
    assert done["state"] == "completed" and done["quote"] == WHAT_IF_QUOTE and done["result"] == BT_RESULT
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert sent["parts"] == [{"data": {"skill": "backtest.what_if", "input": {
        "strategy_id": "s-1", "changes": changes, "start": "2026-01-01", "end": "2026-06-30"}}}]


@pytest.mark.asyncio
async def test_backtest_batch_quotes_then_returns_the_batch_result(token_file):
    # Plan 2.7 (#3179): variants forwarded as given, the quote and the per-variant result.
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        variants = [{"changes": [{"path": "tradeSizes.ignorePricesHigh.price", "value": 0.57}]},
                    {"changes": [], "start": "2026-01-01", "end": "2026-06-30"}]
        done = _out(await c.call_tool("quanta_backtest_batch", {"strategy_id": "s-1", "variants": variants}))
        sent_variants = json.loads(door.requests[-1]["body"])["params"]["message"]
        windows = [{"start": "2026-01-01", "end": "2026-03-31"}, {"start": "2026-04-01", "end": "2026-06-30"}]
        changes = [{"path": "tradeSizes.ignorePricesHigh.price", "value": 0.6}]
        await c.call_tool("quanta_backtest_batch", {"strategy_id": "s-1", "windows": windows, "changes": changes})
        sent_windows = json.loads(door.requests[-1]["body"])["params"]["message"]
    assert done["state"] == "completed" and done["quote"] == BATCH_QUOTE and done["result"] == BATCH_RESULT
    assert sent_variants["parts"] == [{"data": {"skill": "backtest.batch", "input": {
        "strategy_id": "s-1", "variants": variants}}}]
    assert sent_windows["parts"] == [{"data": {"skill": "backtest.batch", "input": {
        "strategy_id": "s-1", "windows": windows, "changes": changes}}}]
    assert set(tools["quanta_backtest_batch"].input_schema["properties"]) == {
        "strategy_id", "variants", "windows", "changes"}
    for needle in ("20", "WITHOUT saving", "SUM", "quote", "SHOW THE QUOTE TO THE USER", "auth_required",
                   "approve it in the Quanta app", "quanta_wait_approval", "quanta_wait", "still_running",
                   "Not cancelable"):
        assert needle in tools["quanta_backtest_batch"].description, needle


@pytest.mark.asyncio
async def test_backtest_batch_at_l1_returns_at_auth_required(token_file):
    # The same approval flow as quanta_backtest: the USER approves in the app.
    out = await _call(_server(token_file, FakeDoor(level=1)), "quanta_backtest_batch",
                      {"strategy_id": "s-1", "windows": [{"start": "2026-01-01", "end": "2026-03-31"}]})
    assert out["state"] == "auth_required" and out["code"] == "approval_required"
    assert out["approve_url"] and "user_message" in out and out["next_step"]


@pytest.mark.asyncio
async def test_get_task_and_portfolio(token_file):
    server = _server(token_file, FakeDoor())
    t = await _call(server, "quanta_get_task", {"task_id": "t-7"})
    assert (t["state"], t["task_id"], t["answer"]) == ("completed", "t-7", "Done.")
    p = await _call(server, "quanta_portfolio", {})
    assert p["state"] == "completed" and p["portfolio"]["credits"] == {"balance": 9}


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(401, "unauthorized"), (429, "rate_limited"), (502, "unavailable")])
async def test_errors_are_fixed_and_carry_no_server_text(token_file, status, code):
    door = FakeDoor()
    door.status_override = status
    server = _server(token_file, door)
    for name, args in (("quanta_converse", {"message": "x"}), ("quanta_get_task", {"task_id": "t"}),
                       ("quanta_portfolio", {}),
                       ("quanta_confirm", {"task_id": "t", "context_id": "c", "quote_id": "q"})):
        out = await _call(server, name, args)
        assert out["error"] == code, name
        assert SECRET_SERVER_TEXT not in json.dumps(out) and "hunter2" not in json.dumps(out)


@pytest.mark.asyncio
async def test_the_token_never_appears_in_any_tool_result(token_file):
    for level in (1, 2):
        server = _server(token_file, FakeDoor(level=level))
        outs = [await _call(server, "quanta_converse", {"message": "x"}),
                await _call(server, "quanta_backtest", {"strategy_id": "s-1"}),
                await _call(server, "quanta_cancel", {"task_id": "t"}),
                await _call(server, "quanta_get_task", {"task_id": "t"}),
                await _call(server, "quanta_portfolio", {}),
                await _call(server, "quanta_confirm", {"task_id": "t", "context_id": "c", "quote_id": "q"})]
        assert TOKEN not in json.dumps(outs)
        assert token_file.name not in json.dumps(outs)


@pytest.mark.asyncio
async def test_backtest_sends_the_skill_data_part_and_returns_the_quote_and_result(token_file):
    door = FakeDoor(level=2)
    out = await _call(_server(token_file, door), "quanta_backtest",
                      {"strategy_id": "s-1", "start": "2026-01-01", "end": "2026-06-30"})
    assert out["state"] == "completed" and out["quote"] == BT_QUOTE and out["result"] == BT_RESULT
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendStreamingMessage"
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "backtest.run", "input": {
        "strategy_id": "s-1", "start": "2026-01-01", "end": "2026-06-30"}}}]
    await _call(_server(token_file, door), "quanta_backtest", {"strategy_id": "s-1"})
    assert json.loads(door.requests[-1]["body"])["params"]["message"]["parts"][0]["data"]["input"] == {
        "strategy_id": "s-1"}


@pytest.mark.asyncio
async def test_backtest_at_l1_returns_at_auth_required_with_the_approve_url(token_file):
    """P3: the tool stops reading at auth-required (the fake door keeps sending
    WORKING / COMPLETED after it) and hands back where the USER approves."""
    out = await _call(_server(token_file, FakeDoor(level=1)), "quanta_backtest", {"strategy_id": "s-1"})
    assert out["state"] == "auth_required" and out["quote"] == APPROVAL and "result" not in out
    assert out["code"] == "approval_required" and out["approve_url"] == APPROVE_URL
    assert out["approval_id"] == APPROVAL["approval_id"] and out["expires_at"] == APPROVAL["expires_at"]
    assert (out["task_id"], out["context_id"]) == ("t-1", "c-1")


@pytest.mark.asyncio
async def test_confirm_on_a_task_waiting_for_the_user_is_awaiting_approval(token_file):
    door = FakeDoor(level=1)
    out = await _call(_server(token_file, door), "quanta_confirm",
                      {"task_id": "t-1", "context_id": "c-1", "quote_id": APPROVAL["approval_id"]})
    assert out["error"] == "awaiting_approval" and "approve it in the app" in out["message"]
    assert SECRET_SERVER_TEXT not in json.dumps(out)


@pytest.mark.asyncio
async def test_cancel_reports_the_kept_charge_and_a_fixed_error(token_file):
    door = FakeDoor()
    out = await _call(_server(token_file, door), "quanta_cancel", {"task_id": "t-1"})
    assert out["state"] == "canceled" and out["code"] == "canceled"
    assert (out["credits_charged"], out["refunded"]) == (2, False)
    assert json.loads(door.requests[-1]["body"]) | {"id": None} == {
        "jsonrpc": "2.0", "id": None, "method": "CancelTask", "params": {"id": "t-1"}}
    bad = await _call(_server(token_file, door), "quanta_cancel", {"task_id": "t-done"})
    assert bad["error"] == "not_cancelable" and SECRET_SERVER_TEXT not in json.dumps(bad)


@pytest.mark.asyncio
async def test_optimize_returns_at_the_launch_with_a_task_id_cancel_and_get_task_take(token_file):
    """#2938: a search runs up to an hour — the tool leaves the stream once
    ``optimization-launch`` arrived (the fake door keeps sending the result
    after it), with the task id the status and cancel tools take."""
    door = FakeDoor(level=2)
    out = await _call(_server(token_file, door), "quanta_optimize",
                      {"strategy_id": "s-1", "duration_secs": 300, "speed": "2", "backtest_duration": "three_months"})
    assert out["state"] == "working" and out["quote"] == OPT_QUOTE and out["launch"] == OPT_LAUNCH
    assert out["task_id"] == "t-1" and "result" not in out
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendStreamingMessage"
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "optimize.run", "input": {
        "strategy_id": "s-1", "duration_secs": 300, "speed": "2", "backtest_duration": "three_months"}}}]
    await _call(_server(token_file, door), "quanta_optimize", {"strategy_id": "s-1"})
    assert json.loads(door.requests[-1]["body"])["params"]["message"]["parts"][0]["data"]["input"] == {
        "strategy_id": "s-1", "duration_secs": 120, "speed": "1"}  # never an auto-apply field


@pytest.mark.asyncio
async def test_optimize_forwards_paths_only_when_given(token_file):
    """#2997: paths reach optimize.run as sent; without them the request is
    byte-identical to before (no key at all)."""
    door = FakeDoor(level=2)
    await _call(_server(token_file, door), "quanta_optimize",
                {"strategy_id": "s-1", "paths": ["indicators[0].length", "triggersIn[0].value"]})
    assert json.loads(door.requests[-1]["body"])["params"]["message"]["parts"][0]["data"]["input"] == {
        "strategy_id": "s-1", "duration_secs": 120, "speed": "1",
        "paths": ["indicators[0].length", "triggersIn[0].value"]}
    await _call(_server(token_file, door), "quanta_optimize", {"strategy_id": "s-1"})
    assert b"paths" not in door.requests[-1]["body"]


@pytest.mark.asyncio
async def test_optimize_forwards_the_window_only_when_given(token_file):
    """#3125 §1: start/end reach optimize.run as sent; without them the
    request is byte-identical to before (no key at all)."""
    door = FakeDoor(level=2)
    await _call(_server(token_file, door), "quanta_optimize",
                {"strategy_id": "s-1", "start": "2026-08-01", "end": "2026-11-01"})
    assert json.loads(door.requests[-1]["body"])["params"]["message"]["parts"][0]["data"]["input"] == {
        "strategy_id": "s-1", "duration_secs": 120, "speed": "1", "start": "2026-08-01", "end": "2026-11-01"}
    await _call(_server(token_file, door), "quanta_optimize", {"strategy_id": "s-1"})
    body = door.requests[-1]["body"]
    assert b'"start"' not in body and b'"end"' not in body


@pytest.mark.asyncio
async def test_get_task_reports_a_running_operations_progress(token_file):
    """#2997: the door puts percent/phase in the task's metadata; a working
    task shows it as 'progress', a finished one does not."""
    door = FakeDoor(level=2)
    door.get_task_states = ["TASK_STATE_WORKING"]
    door.get_task_metadata = {"percent": 42.0, "phase": "Refining the strategy parameters..."}
    out = await _call(_server(token_file, door), "quanta_get_task", {"task_id": "t-1"})
    assert out["state"] == "working"
    assert out["progress"] == {"percent": 42, "phase": "Refining the strategy parameters..."}
    door.get_task_states = ["TASK_STATE_COMPLETED"]
    out = await _call(_server(token_file, door), "quanta_get_task", {"task_id": "t-1"})
    assert out["state"] == "completed" and "progress" not in out
    door.get_task_states = ["TASK_STATE_WORKING"]
    door.get_task_metadata = {"percent": "lots", "phase": "x"}
    out = await _call(_server(token_file, door), "quanta_get_task", {"task_id": "t-1"})
    assert "progress" not in out


@pytest.mark.asyncio
async def test_optimize_read_returns_the_latest_optimization(token_file):
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_optimize_read", {"strategy_id": "s-1"}))
    assert set(tools["quanta_optimize_read"].input_schema["properties"]) == {"strategy_id"}
    for needle in ("free", "progress", "changes", "quanta_cancel", "before", "after"):
        assert needle in tools["quanta_optimize_read"].description, needle
    assert out["state"] == "completed" and out["optimization"] == OPT_STATE
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendMessage"
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "optimize.read",
                                                            "input": {"strategy_id": "s-1"}}}]


@pytest.mark.asyncio
async def test_apply_variant_sends_the_skill_and_returns_the_quote_and_result(token_file):
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_apply_variant",
                                     {"strategy_id": "s-1", "variant": "best_score", "run_id": OPT_RUN}))
    schema = tools["quanta_apply_variant"].input_schema
    assert set(schema["properties"]) == {"strategy_id", "variant", "run_id"}
    assert set(schema["required"]) == {"strategy_id", "variant", "run_id"}
    for needle in ("Apply button", "run_id", "stale_result", "COSTS", "quote", "SHOW THE QUOTE TO THE USER",
                   "auth_required", "approve it in the Quanta app", "quanta_wait_approval"):
        assert needle in tools["quanta_apply_variant"].description, needle
    assert "quanta_apply_variant" in tools["quanta_optimize"].description
    assert "quanta_optimize_read" in tools["quanta_cancel"].description
    assert out["state"] == "completed" and out["quote"] == APPLY_QUOTE and out["result"] == APPLY_RESULT
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendStreamingMessage"
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "optimize.apply", "input": {
        "strategy_id": "s-1", "variant": "best_score", "run_id": OPT_RUN}}}]


@pytest.mark.asyncio
async def test_apply_variant_at_l1_returns_at_auth_required(token_file):
    out = await _call(_server(token_file, FakeDoor(level=1)), "quanta_apply_variant",
                      {"strategy_id": "s-1", "variant": "best_score", "run_id": OPT_RUN})
    assert out["state"] == "auth_required" and out["approve_url"] == APPROVE_URL and "result" not in out


@pytest.mark.asyncio
async def test_optimize_and_converse_at_l1_return_at_auth_required(token_file):
    for tool, args in (("quanta_optimize", {"strategy_id": "s-1"}), ("quanta_converse", {"message": "build"})):
        out = await _call(_server(token_file, FakeDoor(level=1)), tool, args)
        assert out["state"] == "auth_required" and out["approve_url"] == APPROVE_URL and "result" not in out


@pytest.mark.asyncio
async def test_expedition_launch_returns_right_after_the_launch_with_the_mission_id(token_file):
    """P3-C: an Expedition runs for hours — the tool stops reading once the
    mission id arrived (the fake door keeps sending the result after it)."""
    door = FakeDoor(level=2)
    out = await _call(_server(token_file, door), "quanta_expedition_launch",
                      {"preset": "quick", "market": "Binance:BTCUSDT", "timeframe_secs": 3600,
                       "direction": "long_only", "min_trades_per_half": 40})
    assert out["state"] == "working" and out["quote"] == EXP_QUOTE and out["launch"] == EXP_LAUNCH
    assert "result" not in out
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendStreamingMessage"
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "expedition.run", "input": {
        "preset": "quick", "market": "Binance:BTCUSDT", "timeframe_secs": 3600, "direction": "long_only",
        "objective": {"min_trades_per_half": 40}}}}]


@pytest.mark.asyncio
async def test_expedition_launch_at_l1_returns_at_auth_required(token_file):
    out = await _call(_server(token_file, FakeDoor(level=1)), "quanta_expedition_launch",
                      {"preset": "quick", "market": "Binance:BTCUSDT", "timeframe_secs": 3600})
    assert out["state"] == "auth_required" and out["approve_url"] == APPROVE_URL and "launch" not in out


@pytest.mark.asyncio
async def test_expedition_read_returns_the_board(token_file):
    door = FakeDoor(level=0)
    out = await _call(_server(token_file, door), "quanta_expedition_read",
                      {"expedition_id": EXP_LAUNCH["expedition_id"]})
    assert out["state"] == "completed" and out["board"] == EXP_BOARD
    sent = json.loads(door.requests[-1]["body"])
    assert sent["method"] == "SendMessage"
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "expedition.read", "input": {
        "expedition_id": EXP_LAUNCH["expedition_id"]}}}]


@pytest.mark.asyncio
async def test_markets_lists_the_codes_expedition_launch_takes(token_file):
    """#2939: a free read of markets.read, no argument; the result's 'markets'."""
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_markets", {}))
    assert set(tools["quanta_markets"].input_schema.get("properties") or {}) == set()
    for needle in ("quanta_expedition_launch", "free", "code", "venue", "timeframes_secs"):
        assert needle in tools["quanta_markets"].description, needle
    assert "quanta_markets" in tools["quanta_expedition_launch"].description
    assert out["state"] == "completed" and out["markets"] == MARKETS
    sent = json.loads(door.requests[-1]["body"])
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "markets.read", "input": {}}}]


@pytest.mark.asyncio
async def test_operations_lists_what_cap_concurrent_counts(token_file):
    """#3029: a free read of operations.read, no argument; the result's 'operations'."""
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_operations", {}))
    assert set(tools["quanta_operations"].input_schema.get("properties") or {}) == set()
    for needle in ("cap_concurrent", "max_concurrent_operations", "quanta_cancel", "quanta_get_task", "free"):
        assert needle in tools["quanta_operations"].description, needle
    assert out["state"] == "completed" and out["operations"] == OPERATIONS
    sent = json.loads(door.requests[-1]["body"])
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "operations.read", "input": {}}}]


@pytest.mark.asyncio
async def test_get_task_states_its_retention_as_a_duration(token_file):
    """#3028: the retention is a duration, never a count of calls."""
    async with Client(_server(token_file, FakeDoor())) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert "24 hours" in tools["quanta_get_task"].description


def test_a_cap_concurrent_refusal_shows_the_operations_it_counted():
    """#3029: the refusal names the operations counted and the cap."""
    from quanta_mcp.client import TaskView

    running = [{"task_id": "t-1", "kind": "optimization", "strategy_id": "s-1", "started_at": "x"}]
    v = TaskView("t-9")
    v.apply_task({"id": "t-9", "contextId": "c", "status": {"state": "TASK_STATE_REJECTED", "message": {
        "parts": [{"text": "This grant already runs its maximum number of operations at once."},
                  {"data": {"code": "cap_concurrent", "running_operations": running,
                            "max_concurrent_operations": 1, "secret": "x"}}]}}})
    out = v.result()
    assert out["code"] == "cap_concurrent" and out["running_operations"] == running
    assert out["max_concurrent_operations"] == 1 and "secret" not in out


@pytest.mark.asyncio
async def test_backtest_trades_reads_one_page(token_file):
    """#2940: a free read of backtest.trades; offset/limit forwarded."""
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_backtest_trades", {"strategy_id": "s-1", "offset": 50, "limit": 25}))
    assert set(tools["quanta_backtest_trades"].input_schema["properties"]) == {"strategy_id", "offset", "limit", "format"}
    assert "free" in tools["quanta_backtest_trades"].description
    assert "quanta_score" in tools["quanta_portfolio"].description and "quanta_score" in tools[
        "quanta_backtest"].description
    assert out["state"] == "completed" and out["trades"] == TRADES
    sent = json.loads(door.requests[-1]["body"])
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "backtest.trades", "input": {
        "strategy_id": "s-1", "offset": 50, "limit": 25}}}]


class _SlowTurn(A2AClient):
    """#2993: a converse turn longer than the tool's budget — the stream sends
    the task and ``working``, then nothing for longer than the budget (the
    turn is still running server-side). GetTask goes to the fake door, whose
    task is completed (the turn ended since)."""

    def __init__(self, token_file, door):
        super().__init__(DoorConfig("https://q.example", token_file), transport=door.transport())
        self.closed = False

    async def stream(self, params):
        try:
            yield {"task": {"id": "t-1", "contextId": "c-1", "status": {"state": "TASK_STATE_SUBMITTED"}}}
            yield {"statusUpdate": {"taskId": "t-1", "contextId": "c-1", "status": {"state": "TASK_STATE_WORKING"}}}
            await asyncio.sleep(30)  # far past the test's budget
            yield {"statusUpdate": {"taskId": "t-1", "contextId": "c-1", "status": {"state": "TASK_STATE_COMPLETED"}}}
        finally:
            self.closed = True


@pytest.mark.asyncio
async def test_a_converse_turn_longer_than_the_budget_returns_the_task_id_then_get_task_reads_the_answer(token_file):
    """#2993: the tool returns within its budget with task_id, context_id and
    ``working`` (not a client timeout with no id), leaves the stream, and
    quanta_get_task on that id reads the turn's final answer."""
    client = _SlowTurn(token_file, FakeDoor())
    server = build_server(client, converse_budget_s=0.2)
    t0 = time.monotonic()
    out = await _call(server, "quanta_converse", {"message": "edit my BTC strategy"})
    assert time.monotonic() - t0 < 5
    assert (out["state"], out["task_id"], out["context_id"]) == ("working", "t-1", "c-1")
    assert out["still_running"] is True and "quanta_get_task" in out["next_step"]
    assert client.closed  # the tool left the stream (leaving never cancels the task)
    done = await _call(server, "quanta_get_task", {"task_id": out["task_id"]})
    assert (done["state"], done["task_id"], done["answer"]) == ("completed", "t-1", "Done.")
    assert "still_running" not in done


@pytest.mark.asyncio
async def test_a_converse_turn_within_the_budget_is_unchanged(token_file):
    out = await _call(build_server(A2AClient(DoorConfig("https://q.example", token_file),
                                             transport=FakeDoor().transport()), converse_budget_s=5),
                      "quanta_converse", {"message": "build"})
    assert out["state"] == "completed" and out["answer"] == "I built a strategy." and "still_running" not in out


def test_the_converse_budget_is_under_the_mcp_client_timeout_and_described():
    from quanta_mcp.server import CONVERSE_BUDGET_S, CONVERSE_DESCRIPTION, INSTRUCTIONS
    assert 0 < CONVERSE_BUDGET_S < 60
    for text in (CONVERSE_DESCRIPTION, INSTRUCTIONS):
        assert "quanta_get_task" in text and "45 seconds" in text


# --------------------------------------------------------------------------- #2982 read side
@pytest.mark.asyncio
async def test_backtest_trades_export_sends_the_rows_format_without_a_page_size(token_file):
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        await c.call_tool("quanta_backtest_trades", {"strategy_id": "s-1", "format": "rows"})
        sent_rows = json.loads(door.requests[-1]["body"])
        await c.call_tool("quanta_backtest_trades", {"strategy_id": "s-1"})
        sent_default = json.loads(door.requests[-1]["body"])
    for needle in ("stake", "fees", "exit_reason", "EXPORT", "10000", "ONE call"):
        assert needle in tools["quanta_backtest_trades"].description, needle
    assert sent_rows["params"]["message"]["parts"] == [{"data": {"skill": "backtest.trades", "input": {
        "strategy_id": "s-1", "offset": 0, "format": "rows"}}}]
    assert sent_default["params"]["message"]["parts"] == [{"data": {"skill": "backtest.trades", "input": {
        "strategy_id": "s-1", "offset": 0, "limit": 50}}}]  # as before


@pytest.mark.asyncio
async def test_backtest_read_returns_the_summary(token_file):
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_backtest_read", {"strategy_id": "s-1"}))
    assert set(tools["quanta_backtest_read"].input_schema["properties"]) == {"strategy_id", "fields"}
    for needle in ("free", "equity_curve", "drawdown_curve", "time_in_position", "add them up",
                   "SUMMARY FIRST", "fields", '["all"]', "quanta_trades_aggregate"):
        assert needle in tools["quanta_backtest_read"].description, needle
    assert out["state"] == "completed" and out["summary"] == SUMMARY
    sent = json.loads(door.requests[-1]["body"])
    assert sent["params"]["message"]["parts"] == [{"data": {"skill": "backtest.read", "input": {
        "strategy_id": "s-1"}}}]


@pytest.mark.asyncio
async def test_backtest_read_passes_fields_through(token_file):
    # Plan 2.7: #3177 made the skill answer the summary by default; the tool
    # forwards ``fields`` verbatim so curves and the score stay one call away.
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        await c.call_tool("quanta_backtest_read", {"strategy_id": "s-1",
                                                   "fields": ["equity_curve", "drawdown_curve", "score"]})
        sent_some = json.loads(door.requests[-1]["body"])
        await c.call_tool("quanta_backtest_read", {"strategy_id": "s-1", "fields": ["all"]})
        sent_all = json.loads(door.requests[-1]["body"])
    assert sent_some["params"]["message"]["parts"] == [{"data": {"skill": "backtest.read", "input": {
        "strategy_id": "s-1", "fields": ["equity_curve", "drawdown_curve", "score"]}}}]
    assert sent_all["params"]["message"]["parts"] == [{"data": {"skill": "backtest.read", "input": {
        "strategy_id": "s-1", "fields": ["all"]}}}]


@pytest.mark.asyncio
async def test_trades_aggregate_returns_the_buckets(token_file):
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_trades_aggregate", {"strategy_id": "s-1"}))
        sent_default = json.loads(door.requests[-1]["body"])
        await c.call_tool("quanta_trades_aggregate", {"strategy_id": "s-1", "group_by": "exit_reason"})
        sent_exit = json.loads(door.requests[-1]["body"])
    assert set(tools["quanta_trades_aggregate"].input_schema["properties"]) == {"strategy_id", "group_by"}
    for needle in ("free", "Read-only", "month", "side", "exit_reason", "win_rate", "fees_sum", "ONE call"):
        assert needle in tools["quanta_trades_aggregate"].description, needle
    assert out["state"] == "completed" and out["aggregate"] == AGGREGATE
    # group_by only when given: the skill's own default (month) applies.
    assert sent_default["params"]["message"]["parts"] == [{"data": {"skill": "trades.aggregate", "input": {
        "strategy_id": "s-1"}}}]
    assert sent_exit["params"]["message"]["parts"] == [{"data": {"skill": "trades.aggregate", "input": {
        "strategy_id": "s-1", "group_by": "exit_reason"}}}]


@pytest.mark.asyncio
async def test_portfolio_forwards_only_the_filters_given(token_file):
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        await c.call_tool("quanta_portfolio", {})
        first = json.loads(door.requests[-1]["body"])
        await c.call_tool("quanta_portfolio", {"offset": 100, "limit": 1000, "asset": "BTC",
                                               "contract_duration_secs": 300, "min_score": 50,
                                               "negative_return": False, "max_trades": 9})
        filtered = json.loads(door.requests[-1]["body"])
    assert set(tools["quanta_portfolio"].input_schema.get("properties") or {}) == {
        "offset", "limit", "asset", "contract_duration_secs", "min_score", "max_score", "negative_return",
        "min_trades", "max_trades"}
    assert first["params"]["message"]["parts"] == [{"data": {"skill": "portfolio.read", "input": {}}}]
    assert filtered["params"]["message"]["parts"] == [{"data": {"skill": "portfolio.read", "input": {
        "offset": 100, "limit": 1000, "asset": "BTC", "contract_duration_secs": 300, "min_score": 50,
        "negative_return": False, "max_trades": 9}}}]


@pytest.mark.parametrize("charge,shown", [({"credits_charged": 7.0}, 7), ({"credits_charged": None}, None)])
def test_a_charge_artifact_is_the_results_credits_charged(charge, shown):
    from quanta_mcp.client import TaskView

    v = TaskView()
    v.apply_task({"id": "t", "contextId": "c", "status": {"state": "TASK_STATE_COMPLETED"},
                  "artifacts": [{"name": "answer", "parts": [{"text": "Done."}]},
                                {"name": "charge", "parts": [{"data": charge}]}]})
    out = v.result()
    assert out["credits_charged"] == shown and out["answer"] == "Done."
    assert "credits_charged" not in TaskView().result()


@pytest.mark.asyncio
async def test_the_three_bot_reads_send_their_skill_and_return_their_artifact(token_file):
    """Epic #3138 row 2.1: free reads at level 0 — bots, bot, readiness."""
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        listed = _out(await c.call_tool("quanta_bots", {"mode": "live", "limit": 10}))
        sent_list = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        one = _out(await c.call_tool("quanta_bot_read", {"bot_id": "paper:101"}))
        sent_read = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        ready = _out(await c.call_tool("quanta_bot_readiness", {"strategy_id": "s-1", "bet_size": 5}))
        sent_ready = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert listed["state"] == "completed" and listed["bots"] == BOTS
    assert sent_list == [{"data": {"skill": "bot.list", "input": {"mode": "live", "limit": 10}}}]
    assert one["bot"] == BOT and sent_read == [{"data": {"skill": "bot.read", "input": {"bot_id": "paper:101"}}}]
    assert ready["readiness"] == READINESS
    assert sent_ready == [{"data": {"skill": "bot.readiness", "input": {"strategy_id": "s-1", "bet_size": 5}}}]
    assert set(tools["quanta_bots"].input_schema.get("properties") or {}) == {
        "mode", "venue", "offset", "limit", "include_past"}  # #3534: include_past
    assert set(tools["quanta_bot_read"].input_schema["properties"]) == {"bot_id"}
    assert set(tools["quanta_bot_readiness"].input_schema["properties"]) == {"strategy_id", "bet_size"}
    for name, needles in (("quanta_bots", ("REAL FUNDS", "NOT \"no bots\"", "never starts, stops", "untrusted")),
                          ("quanta_bot_read", ("not_found", "bots_unavailable", "untrusted")),
                          ("quanta_bot_readiness", ("cannot set a key", "deploys nothing", "untrusted"))):
        for needle in needles:
            assert needle in tools[name].description, (name, needle)
        assert "token" not in json.dumps(tools[name].input_schema).lower()


@pytest.mark.asyncio
async def test_bot_trades_sends_the_bot_and_cursor_and_returns_the_page(token_file):
    """Epic #3138 row 2.2 (#3102): a free read; cursor and limit only when given."""
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        first = _out(await c.call_tool("quanta_bot_trades", {"bot_id": "live:c-1"}))
        sent_first = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        await c.call_tool("quanta_bot_trades", {"bot_id": "live:c-1", "limit": 20, "cursor": "before:x"})
        sent_next = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert first["state"] == "completed" and first["bot_trades"] == BOT_TRADES
    assert sent_first == [{"data": {"skill": "bot.trades", "input": {"bot_id": "live:c-1"}}}]
    assert sent_next == [{"data": {"skill": "bot.trades",
                                   "input": {"bot_id": "live:c-1", "limit": 20, "cursor": "before:x"}}}]
    assert set(tools["quanta_bot_trades"].input_schema["properties"]) == {"bot_id", "limit", "cursor"}
    for needle in ("SAME columns as quanta_backtest_trades", "slippage", "skip_reason", "next_cursor",
                   "contract_start", "untrusted", "fees = the fees booked", "null = not recorded",
                   "null until the position is redeemed",  # last three: #3531
                   "redemption credits booked on the order"):  # #3597
        assert needle in tools["quanta_bot_trades"].description, needle


@pytest.mark.asyncio
async def test_strategy_clone_sends_the_skill_and_returns_the_new_strategy(token_file):
    """Epic #3138 row 2.3: level 2 clones at once; the result is the new strategy, never live."""
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        done = _out(await c.call_tool("quanta_strategy_clone", {"strategy_id": "s-1"}))
    assert done["state"] == "completed" and done["result"] == CLONED
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert sent == [{"data": {"skill": "strategy.clone", "input": {"strategy_id": "s-1"}}}]
    assert set(tools["quanta_strategy_clone"].input_schema["properties"]) == {"strategy_id"}
    for needle in ("Duplicate", "NEVER live", "input_required", "strategy_limit_reached", "untrusted"):
        assert needle in tools["quanta_strategy_clone"].description, needle


@pytest.mark.asyncio
async def test_the_stops_and_the_revoke_send_their_skill_and_return_their_artifact(token_file):
    """Epic #3138 row 4.1: level 1 — never asked (risk-reducing)."""
    door = FakeDoor(level=1)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        one = _out(await c.call_tool("quanta_bot_stop", {"bot_id": "live:c-1"}))
        sent_one = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        every = _out(await c.call_tool("quanta_bot_stop_all", {}))
        sent_all = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        revoked = _out(await c.call_tool("quanta_revoke_grant", {}))
        sent_rv = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert one["result"] == BOT_STOPPED and every["result"] == BOTS_STOPPED
    assert revoked["result"] == GRANT_REVOKED
    assert sent_one == [{"data": {"skill": "bot.stop", "input": {"bot_id": "live:c-1"}}}]
    assert sent_all == [{"data": {"skill": "bot.stop_all", "input": {}}}]
    assert sent_rv == [{"data": {"skill": "grant.revoke", "input": {}}}]
    assert set(tools["quanta_bot_stop"].input_schema["properties"]) == {"bot_id"}
    assert not (tools["quanta_bot_stop_all"].input_schema.get("properties") or {})
    assert not (tools["quanta_revoke_grant"].input_schema.get("properties") or {})
    for name, needles in (("quanta_bot_stop", ("REAL FUNDS", "does NOT close", "bot_out_of_scope", "MAY STILL RUN")),
                          ("quanta_bot_stop_all", ("REAL FUNDS", "NOT closed", "MAY STILL RUN")),
                          ("quanta_revoke_grant", ("STOPPED", "no option", "for good"))):
        for needle in needles:
            assert needle in tools[name].description, (name, needle)


@pytest.mark.asyncio
async def test_the_live_deploy_sends_only_what_was_given_and_returns_the_launch(token_file):
    """Epic #3138 row 5.1: the bridge forwards the validated fields only (an
    omitted optional never travels as null); level 2 launches at once."""
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        done = _out(await c.call_tool("quanta_bot_deploy", {"strategy_id": "s-1", "capital_usd": 100,
                                                            "bet_size": "5", "request_id": "retry-key-1"}))
        sent = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        await c.call_tool("quanta_bot_deploy", {"strategy_id": "s-1", "capital_usd": 50, "strategy_sizing": True})
        sent_sizing = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert done["state"] == "completed" and done["result"] == BOT_LAUNCHED
    assert sent == [{"data": {"skill": "bot.deploy", "input": {"strategy_id": "s-1", "capital_usd": 100,
                                                               "bet_size": "5", "request_id": "retry-key-1"}}}]
    assert sent_sizing == [{"data": {"skill": "bot.deploy", "input": {"strategy_id": "s-1", "capital_usd": 50,
                                                                      "strategy_sizing": True}}}]
    assert set(tools["quanta_bot_deploy"].input_schema["properties"]) == {
        "strategy_id", "capital_usd", "bet_size", "strategy_sizing", "version_id", "request_id"}
    for needle in ("REAL FUNDS", "mandate_exceeded", "venue_not_enabled_for_agents", "NEVER resend",
                   "request_id", "untrusted"):
        assert needle in tools["quanta_bot_deploy"].description, needle


@pytest.mark.asyncio
async def test_the_restake_sends_only_what_was_given_and_returns_the_new_bot(token_file):
    """Epic #3138 row 5.2."""
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        done = _out(await c.call_tool("quanta_bot_restake", {"bot_id": "live:c-1", "capital_usd": 50,
                                                             "bet_size": "2"}))
        sent = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert done["state"] == "completed" and done["result"] == BOT_RESTAKED
    assert sent == [{"data": {"skill": "bot.restake", "input": {"bot_id": "live:c-1", "capital_usd": 50,
                                                                "bet_size": "2"}}}]
    assert set(tools["quanta_bot_restake"].input_schema["properties"]) == {
        "bot_id", "capital_usd", "bet_size", "strategy_sizing", "version_id", "request_id"}
    for needle in ("REAL FUNDS", "STOPPED first", "restake_stop_failed", "restake_half_done", "NO new bot was started",
                   "NEVER resend"):
        assert needle in tools["quanta_bot_restake"].description, needle
    for name in ("quanta_bot_restake", "quanta_bot_deploy"):  # #3529
        assert "EFFECTIVE capital" in tools[name].description and "requested_capital_usd" in tools[name].description
    assert "unknown when neither can be read" in tools["quanta_bot_restake"].description


# --------------------------------------------------------------------------- plan 2.5: strategy files
FILE = {"name": "BTC", "params": {"indicators": [{"name": "Rsi", "configs": {"period": 14}}]},
        "backtestInputDatas": {"market": "Binance:BTCUSDT", "backtestRange": [1, 2]}, "version": "1.1.13"}


@pytest.mark.asyncio
async def test_validate_sends_the_file_as_text_so_its_integers_survive(token_file):
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_validate_strategy", {"document": FILE}))
    from fake_door import VALIDATION

    assert out["state"] == "completed" and out["result"] == VALIDATION
    sent = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert sent[0]["data"]["skill"] == "strategy.validate"
    text = sent[0]["data"]["input"]["document"]
    assert isinstance(text, str) and '"period":14' in text and json.loads(text) == FILE
    assert set(tools["quanta_validate_strategy"].input_schema["properties"]) == {"document"}
    for needle in ("no engine call", "no backtest", "content_hash", "errors"):
        assert needle in tools["quanta_validate_strategy"].description, needle


@pytest.mark.asyncio
async def test_import_returns_the_new_strategy_and_a_refusal_carries_its_named_errors(token_file):
    from fake_door import IMPORT_ERRORS, IMPORTED

    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        done = _out(await c.call_tool("quanta_import_strategy", {"document": json.dumps(FILE), "name": "Mine"}))
        sent = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        refused = _out(await c.call_tool("quanta_import_strategy", {"document": "BROKEN"}))
    assert done["state"] == "completed" and done["result"] == IMPORTED
    # The SDK may decode a JSON-text argument into an object first: either way the
    # bridge sends TEXT, with its integers.
    (part,) = sent
    assert part["data"]["skill"] == "strategy.import" and part["data"]["input"]["name"] == "Mine"
    assert isinstance(part["data"]["input"]["document"], str) and json.loads(part["data"]["input"]["document"]) == FILE
    assert '"period":14' in part["data"]["input"]["document"].replace(" ", "")
    assert refused["state"] == "rejected" and refused["code"] == "invalid_params"
    assert refused["errors"] == IMPORT_ERRORS
    assert set(tools["quanta_import_strategy"].input_schema["properties"]) == {"document", "name"}
    for needle in ("EXACTLY", "nothing is repaired", "NOTHING is created", "content_hash", "input_required"):
        assert needle in tools["quanta_import_strategy"].description, needle


# --------------------------------------------------------------------------- #3530 normalization refusal
def test_a_normalization_refusal_carries_what_to_resend():
    """#3530: the MCP result keeps the refusal's paths, the values the save would store and the
    changes to send instead; the tool descriptions say how to use them."""
    from quanta_mcp.client import TaskView
    from quanta_mcp.server import SET_PARAM_DESCRIPTION, WHAT_IF_DESCRIPTION

    resend = [{"path": "triggersIn", "value": [{"name": "contractPeriod", "configs": {"minute5": [1, 4]}}]}]
    v = TaskView("t-9")
    v.apply_task({"id": "t-9", "contextId": "c", "status": {"state": "TASK_STATE_REJECTED", "message": {
        "parts": [{"text": "This what-if was not run."},
                  {"data": {"code": "normalization_would_change_other_rules", "path": "triggersIn.1.configs.minute5",
                            "other_changes": ["triggersIn.1.configs.minute15.0"],
                            "would_store": {"triggersIn.1.configs.minute15.0": -1},
                            "resend_changes": resend, "charged": False}}]}}})
    out = v.result()
    assert out["code"] == "normalization_would_change_other_rules"
    assert out["other_changes"] == ["triggersIn.1.configs.minute15.0"]
    assert out["would_store"] == {"triggersIn.1.configs.minute15.0": -1} and out["resend_changes"] == resend
    for text in (SET_PARAM_DESCRIPTION, WHAT_IF_DESCRIPTION):
        assert "resend_changes" in text and "would_store" in text
    assert "together in one call" in WHAT_IF_DESCRIPTION


@pytest.mark.asyncio
async def test_quanta_bots_passes_include_past_and_documents_past_instances(token_file):
    """#3534: the past-instance read reaches bot.list as include_past; the docs name its fields."""
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        await c.call_tool("quanta_bots", {"mode": "live", "include_past": True})
        sent = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
    assert sent == [{"data": {"skill": "bot.list", "input": {"mode": "live", "include_past": True}}}]
    for name, needles in (("quanta_bots", ("include_past", "ended_at", "first_live_at", "_null_reason")),
                          ("quanta_bot_read", ("past live instance", "ended_at", "first_live_at"))):
        for needle in needles:
            assert needle in tools[name].description, (name, needle)


# --------------------------------------------------------------------------- #3535 converse docs
#: Model names never appear in a text a caller reads (tiers are labels only).
_MODEL_NAMES = ("deepseek", "sonnet", "opus", "haiku", "claude", "gpt", "gemini")


def test_the_converse_description_lists_read_only_uses_examples_a_no_change_phrasing_and_tiers():
    """#3535: besides build/edit, the analysis uses; 2-3 examples (one read-only); how to ask for a
    turn that changes nothing, as an instruction, not a guarantee; which tier for which question,
    without a credit figure or a model name."""
    import re

    from quanta_mcp.server import CONVERSE_DESCRIPTION as d
    for use in ("review of a strategy", "overfitting", "backtest trades", "comparison of two strategies",
                "indicator or a trigger", "improvement ideas"):
        assert use in d, use
    assert "Examples:" in d and d.count("Analyse only — do not create or modify any strategy.") == 2
    assert "not a guarantee" in d
    for tier in ("eco = ", "medium = ", "ultra = "):
        assert tier in d, tier
    assert not re.search(r"\d+\s*credits?", d)  # #3406: no per-tier credit figure
    assert not any(name in d.lower() for name in _MODEL_NAMES)
