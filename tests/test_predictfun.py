"""#3304 (L4, epic #3295) — Predict.fun through the MCP bridge (0.5.0).

The bridge never imports the backend and holds no venue list on the research
tools: quanta_markets passes the door's Predict.fun entry through untouched,
quanta_backtest / quanta_optimize take a Predict.fun strategy by its id like
any other (no venue enum in their schema), and quanta_bot_deploy surfaces the
door's own named refusal (live_unsupported). With FEATURE_PREDICTFUN off the
door answers as before, so every tool result is the door's, byte for byte.
"""

from __future__ import annotations

import json

import fake_door
import pytest
from fake_door import BT_QUOTE, BT_RESULT, MARKETS_PF, PF_MARKET, PF_STRATEGY, FakeDoor
from mcp_compat import Client
from test_server import _out, _server

import quanta_mcp


def test_the_version_is_1_0_0():
    from quanta_mcp.client import USER_AGENT

    assert quanta_mcp.__version__ == "1.0.11" and USER_AGENT == "runbot-mcp/1.0.11"


@pytest.mark.asyncio
async def test_markets_passes_the_predictfun_entry_through(token_file, monkeypatch):
    monkeypatch.setattr(fake_door, "MARKETS", MARKETS_PF)
    door = FakeDoor(level=0)
    async with Client(_server(token_file, door)) as c:
        out = _out(await c.call_tool("quanta_markets", {}))
    assert out["markets"] == MARKETS_PF  # the artifact, byte for byte
    pf = out["markets"]["markets"][-1]
    assert pf == PF_MARKET and pf["timeframes_secs"] == [300] and pf["expedition"] is False


@pytest.mark.asyncio
async def test_backtest_and_optimize_take_a_predictfun_strategy_by_id(token_file):
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        bt = _out(await c.call_tool("quanta_backtest", {"strategy_id": PF_STRATEGY, "start": "2026-07-01",
                                                        "end": "2026-08-31"}))
        sent_bt = json.loads(door.requests[-1]["body"])["params"]["message"]["parts"]
        await c.call_tool("quanta_optimize", {"strategy_id": PF_STRATEGY, "duration_secs": 120})
        sent_opt = [json.loads(r["body"]) for r in door.requests
                    if r["path"] == "/api/a2a" and b"optimize.run" in r["body"]][-1]["params"]["message"]["parts"]
    assert bt["state"] == "completed" and bt["quote"] == BT_QUOTE and bt["result"] == BT_RESULT
    assert sent_bt == [{"data": {"skill": "backtest.run", "input": {
        "strategy_id": PF_STRATEGY, "start": "2026-07-01", "end": "2026-08-31"}}}]
    assert sent_opt[0]["data"]["skill"] == "optimize.run"
    assert sent_opt[0]["data"]["input"]["strategy_id"] == PF_STRATEGY
    for name in ("quanta_backtest", "quanta_optimize"):
        schema = json.dumps(tools[name].input_schema)
        assert "enum" not in schema and "venue" not in schema, name  # no venue list to refuse it


@pytest.mark.asyncio
async def test_live_deploy_of_a_predictfun_strategy_is_refused_by_name(token_file):
    door = FakeDoor(level=2)
    async with Client(_server(token_file, door)) as c:
        out = _out(await c.call_tool("quanta_bot_deploy", {"strategy_id": PF_STRATEGY, "capital_usd": 100,
                                                           "strategy_sizing": True}))
    assert out["state"] == "rejected" and out["code"] == "live_unsupported"
    assert "result" not in out
