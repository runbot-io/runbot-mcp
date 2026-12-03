"""Plan 2.1 (#3000, PRD J1/J2): ``quanta_wait`` — ONE WaitTask per call, read
only, ≤ 50 s; and every long operation's tool returns its task id at once
(the run goes on), so a 5-minute backtest is a launch + a few waits."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fake_door import BT_RESULT, SECRET_SERVER_TEXT, FakeDoor
from mcp_compat import Client

from quanta_mcp import server as server_mod
from quanta_mcp.client import A2AClient, DoorConfig
from quanta_mcp.server import build_server


def _server(token_file, door):
    return build_server(A2AClient(DoorConfig("https://q.example", token_file), transport=door.transport()))


def _out(res) -> dict:
    if res.structured_content is not None:
        out = res.structured_content
        return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out
    return json.loads(res.content[0].text)


def _bodies(door):
    return [json.loads(r["body"]) for r in door.requests if r["path"] == "/api/a2a"]


@pytest.mark.asyncio
async def test_wait_sends_one_wait_task_and_returns_the_result(token_file):
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        out = _out(await c.call_tool("quanta_wait", {"task_id": "t-1"}))
    assert out["state"] == "completed" and out["result"] == BT_RESULT and "still_running" not in out
    (body,) = _bodies(door)
    assert body["method"] == "WaitTask" and body["params"] == {"id": "t-1", "timeoutSeconds": 50}
    assert set(tools["quanta_wait"].input_schema["properties"]) == {"task_id", "timeout_s"}
    for needle in ("ONE call", "1 to 50", "still_running", "Read-only", "never confirms"):
        assert needle in tools["quanta_wait"].description, needle


@pytest.mark.asyncio
@pytest.mark.parametrize("asked, sent", [(5, 5), (0, 1), (-3, 1), (51, 50), (3600, 50)])
async def test_the_timeout_is_clamped_to_1_50(token_file, asked, sent):
    door = FakeDoor(level=2)
    await _out_of(token_file, door, {"task_id": "t-1", "timeout_s": asked})
    assert _bodies(door)[-1]["params"]["timeoutSeconds"] == sent


async def _out_of(token_file, door, args):
    async with Client(_server(token_file, door)) as c:
        return _out(await c.call_tool("quanta_wait", args))


@pytest.mark.asyncio
async def test_a_timed_out_wait_says_still_running_with_the_progress(token_file):
    door = FakeDoor(level=2)
    door.wait_answers = [("TASK_STATE_WORKING", True)]
    door.get_task_metadata = {"percent": 40, "phase": "backtesting"}
    out = await _out_of(token_file, door, {"task_id": "t-1"})
    assert out["state"] == "working" and out["still_running"] is True
    assert out["progress"] == {"percent": 40, "phase": "backtesting"}
    assert "quanta_wait" in out["next_step"]


@pytest.mark.asyncio
async def test_a_wait_that_ends_on_an_approval_shows_the_in_band_message(token_file):
    door = FakeDoor(level=1)
    door.wait_answers = [("TASK_STATE_AUTH_REQUIRED", False)]
    out = await _out_of(token_file, door, {"task_id": "t-1"})
    assert out["state"] == "auth_required" and "user_message" in out and "still_running" not in out


@pytest.mark.asyncio
async def test_an_unknown_task_is_the_fixed_error(token_file):
    out = await _out_of(token_file, FakeDoor(), {"task_id": "t-unknown"})
    assert out["error"] == "task_not_found" and SECRET_SERVER_TEXT not in json.dumps(out)


@pytest.mark.asyncio
async def test_a_five_minute_backtest_is_at_most_8_calls(token_file):
    """The launch + waits until completed: 5 minutes = 6 waits at 50 s."""
    door = FakeDoor(level=2)
    door.wait_answers = [("TASK_STATE_WORKING", True)] * 5 + [("TASK_STATE_COMPLETED", False)]
    calls = 0
    async with Client(_server(token_file, door)) as c:
        launch = _out(await c.call_tool("quanta_backtest", {"strategy_id": "s-1"}))
        calls += 1
        out = launch
        while out.get("state") != "completed":
            out = _out(await c.call_tool("quanta_wait", {"task_id": launch["task_id"]}))
            calls += 1
    assert calls <= 8 and out["result"] == BT_RESULT


class _SlowRun(A2AClient):
    """A stream that announces the task, then runs for an hour."""

    def __init__(self):
        super().__init__(DoorConfig.in_process("https://q.example"))
        self.closed = False

    async def stream(self, params):
        try:
            yield {"task": {"id": "t-slow", "contextId": "c-slow", "status": {"state": "TASK_STATE_SUBMITTED"}}}
            yield {"statusUpdate": {"taskId": "t-slow", "contextId": "c-slow",
                                    "status": {"state": "TASK_STATE_WORKING"}}}
            await asyncio.sleep(3600)
        finally:
            self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, args", [
    ("quanta_backtest", {"strategy_id": "s-1"}),
    ("quanta_what_if", {"strategy_id": "s-1", "changes": [{"path": "a", "value": 1}]}),
    ("quanta_apply_variant", {"strategy_id": "s-1", "variant": "best_score", "run_id": "r-1"}),
    ("quanta_optimize", {"strategy_id": "s-1"}),
    ("quanta_expedition_launch", {"preset": "quick", "market": "BTC", "timeframe_secs": 3600}),
])
async def test_every_long_operation_returns_its_task_id_at_once(monkeypatch, tool, args):
    monkeypatch.setattr(server_mod, "ACCEPT_S", 0.2)
    client = _SlowRun()
    async with Client(build_server(client)) as c:
        t0 = time.monotonic()
        out = _out(await c.call_tool(tool, args))
        took = time.monotonic() - t0
    assert took < 2.0, took
    assert out["task_id"] == "t-slow" and out["state"] == "working" and out["still_running"] is True
    assert "quanta_wait" in out["next_step"] and client.closed  # the stream was left, the run goes on


class _Silent(A2AClient):
    """A stream that never announces anything."""

    def __init__(self):
        super().__init__(DoorConfig.in_process("https://q.example"))

    async def stream(self, params):
        await asyncio.sleep(3600)
        yield {}


@pytest.mark.asyncio
async def test_no_call_outlives_its_hard_cap(monkeypatch):
    monkeypatch.setattr(server_mod, "ACCEPT_S", 0.05)
    monkeypatch.setattr(server_mod, "ACCEPT_CAP_S", 0.3)
    async with Client(build_server(_Silent())) as c:
        t0 = time.monotonic()
        out = _out(await c.call_tool("quanta_backtest", {"strategy_id": "s-1"}))
        took = time.monotonic() - t0
    assert took < 2.0 and out["still_running"] is True
    assert server_mod.ACCEPT_CAP_S < 60 and server_mod.TASK_WAIT_MAX_S <= 50 and server_mod.WAIT_MAX_S <= 50
