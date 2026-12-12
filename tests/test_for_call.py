"""P4-C: the per-call client seam the hosted endpoint uses.

* every tool sends its requests through ``client.for_call(ctx)`` — never the
  shared client — so a hosted call can only ever carry ITS caller's bearer;
* the stdio door's ``for_call`` is the client itself (byte-for-byte the P1
  behaviour: the token file);
* ``token_source`` replaces the token file; an empty answer is
  ``unauthorized`` and nothing is sent;
* ``DoorConfig.in_process`` needs no file and keeps the base URL rules;
* ``ctx`` never becomes a tool argument.
"""

from __future__ import annotations

import json

import pytest
from fake_door import TOKEN, FakeDoor
from mcp_compat import Client

from quanta_mcp.client import A2AClient, ConfigError, DoorConfig, DoorError
from quanta_mcp.server import build_server

CALLS = {
    "quanta_portfolio": {},
    "quanta_converse": {"message": "hi"},
    "quanta_backtest": {"strategy_id": "s-1"},
    "quanta_optimize": {"strategy_id": "s-1"},
    "quanta_expedition_launch": {"preset": "quick", "market": "Binance:BTCUSDT", "timeframe_secs": 3600},
    "quanta_expedition_read": {"expedition_id": "e-1"},
    "quanta_markets": {},
    "quanta_backtest_trades": {"strategy_id": "s-1"},
    "quanta_backtest_read": {"strategy_id": "s-1"},
    "quanta_delete_strategy": {"strategy_id": "s-1"},
    "quanta_rename_strategy": {"strategy_id": "s-1", "name": "BTC MR v2"},
    "quanta_strategy_read": {"strategy_id": "s-1"},
    "quanta_set_param": {"strategy_id": "s-1", "path": "tradeSizes.ignorePricesHigh.price", "value": 0.57},
    "quanta_what_if": {"strategy_id": "s-1", "changes": [{"path": "tradeSizes.ignorePricesHigh.price", "value": 0.57}]},
    "quanta_operations": {},
    "quanta_bots": {},
    "quanta_bot_read": {"bot_id": "paper:101"},
    "quanta_bot_readiness": {"strategy_id": "s-1"},
    "quanta_bot_trades": {"bot_id": "live:c-1"},
    "quanta_strategy_clone": {"strategy_id": "s-1"},
    "quanta_validate_strategy": {"document": {"params": {}, "backtestInputDatas": {}, "version": "1.1.13"}},
    "quanta_import_strategy": {"document": "{}"},
    "quanta_bot_stop": {"bot_id": "live:c-1"},
    "quanta_bot_stop_all": {},
    "quanta_revoke_grant": {},
    "quanta_bot_deploy": {"strategy_id": "s-1", "capital_usd": 100, "bet_size": "5"},
    "quanta_bot_restake": {"bot_id": "live:c-1", "capital_usd": 50, "bet_size": "2"},
    "quanta_optimize_read": {"strategy_id": "s-1"},
    "quanta_apply_variant": {"strategy_id": "s-1", "variant": "best_score", "run_id": "r-1"},
    "quanta_cancel": {"task_id": "t-1"},
    "quanta_confirm": {"task_id": "t-1", "context_id": "c-1", "quote_id": "q"},
    "quanta_get_task": {"task_id": "t-1"},
    "quanta_wait_approval": {"task_id": "t-1", "max_wait_s": 10},
    "quanta_wait": {"task_id": "t-1", "timeout_s": 5},
    "quanta_trades_aggregate": {"strategy_id": "s-1", "group_by": "side"},
    "quanta_backtest_batch": {"strategy_id": "s-1", "windows": [{"start": "2026-01-01", "end": "2026-03-31"}]},
}


class _PerCall(A2AClient):
    """The shared client has NO usable transport: a request that bypasses
    ``for_call`` fails loudly."""

    def __init__(self, door: FakeDoor):
        super().__init__(DoorConfig.in_process("https://q.example"), transport=_Boom())
        self.door = door
        self.bound = 0

    def for_call(self, ctx):
        assert ctx is not None
        self.bound += 1
        return A2AClient(self._config, transport=self.door.transport(), token_source=lambda: TOKEN)


class _Boom:
    async def handle_async_request(self, request):
        raise AssertionError("a tool used the shared client instead of for_call(ctx)")

    async def aclose(self):
        pass


def _structured(res):
    out = res.structured_content if res.structured_content is not None else json.loads(res.content[0].text)
    return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(CALLS))
async def test_every_tool_sends_through_for_call(tool):
    door = FakeDoor(level=2)
    client = _PerCall(door)
    async with Client(build_server(client)) as c:
        out = _structured(await c.call_tool(tool, CALLS[tool]))
    assert client.bound >= 1, tool
    assert door.requests, tool
    assert all(r["headers"]["authorization"] == f"Bearer {TOKEN}" for r in door.requests)
    assert TOKEN not in json.dumps(out)


@pytest.mark.asyncio
async def test_ctx_is_never_a_tool_argument():
    async with Client(build_server(_PerCall(FakeDoor()))) as c:
        tools = (await c.list_tools()).tools
    # quanta_legal (#3389 A1) and quanta_guide (C1) answer locally: they never reach the door, so they have no CALLS row.
    assert set(CALLS) | {"quanta_legal", "quanta_guide"} == {t.name for t in tools}
    for t in tools:
        assert "ctx" not in t.input_schema.get("properties", {}), t.name


def test_the_stdio_client_is_its_own_per_call_client(token_file):
    client = A2AClient(DoorConfig("https://q.example", token_file))
    assert client.for_call(object()) is client


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["", None])
async def test_an_empty_token_source_is_unauthorized_and_sends_nothing(answer):
    door = FakeDoor()
    client = A2AClient(DoorConfig.in_process("https://q.example"), transport=door.transport(),
                       token_source=lambda: answer)
    with pytest.raises(DoorError) as e:
        await client.call("GetTask", {"id": "t-1"})
    assert e.value.code == "unauthorized" and door.requests == []


@pytest.mark.asyncio
async def test_no_file_and_no_source_is_unauthorized():
    door = FakeDoor()
    client = A2AClient(DoorConfig.in_process("https://q.example"), transport=door.transport())
    with pytest.raises(DoorError) as e:
        await client.call("GetTask", {"id": "t-1"})
    assert e.value.code == "unauthorized" and door.requests == []


@pytest.mark.asyncio
async def test_the_token_source_is_read_on_every_request():
    door = FakeDoor()
    seen = iter([TOKEN, "qa2a_" + "X" * 43])
    client = A2AClient(DoorConfig.in_process("https://q.example"), transport=door.transport(),
                       token_source=lambda: next(seen))
    await client.call("GetTask", {"id": "t-1"})
    with pytest.raises(DoorError):
        await client.call("GetTask", {"id": "t-1"})  # the fake door refuses the second token: 401
    assert [r["headers"]["authorization"][7:] for r in door.requests] == [TOKEN, "qa2a_" + "X" * 43]


@pytest.mark.parametrize("url", ["http://app.example", "ftp://x", "https://q.example?a=1", ""])
def test_in_process_keeps_the_base_url_rules(url):
    with pytest.raises(ConfigError):
        DoorConfig.in_process(url)


def test_in_process_strips_the_trailing_slash():
    assert DoorConfig.in_process("https://q.example/").base_url == "https://q.example"
    assert DoorConfig.in_process("https://q.example/").token_file is None
