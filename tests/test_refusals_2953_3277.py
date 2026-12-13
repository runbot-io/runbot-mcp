"""Refusals a generic MCP client can act on (#2953, #3277, #3006).

* #3277: a streamed tool (import, backtest, batch, …) whose door call is
  refused 429 gets the typed limit code and ``retry_after`` — never httpx's
  ``Attempted to access streaming response content`` text; 401 / 413 / 5xx on
  a stream keep their codes;
* #2953: a failed call is a tool ERROR (``isError: true``) that still carries
  ``{error, message, retry_after}``; the message never contradicts
  ``retry_after``; the instructions name per-USER limits (the numbers, when the
  hosted door injects its constants) and never the stale "4 per grant";
* #3006: ``quanta_converse`` documents that turns run one at a time per user
  and what to do with ``agent_busy``; such a refusal reaches the caller as
  ``rejected`` + ``agent_busy`` + ``retry_after``, never as an answer.

The fake door's ``httpx.Response(content=…)`` is READ at construction, which
is why the suite never saw #3277: the transport below answers a STREAM that
is read only when the client asks for it, like a real socket.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fake_door import SECRET_SERVER_TEXT, FakeDoor
from mcp_compat import Client

from quanta_mcp.client import A2AClient, DoorConfig, DoorError, TaskView
from quanta_mcp.server import CONVERSE_DESCRIPTION, INSTRUCTIONS, build_server, instructions


class _LazyBody(httpx.AsyncByteStream):
    """A response body read only on demand (as over a real connection)."""

    def __init__(self, body: bytes):
        self._body = body

    async def __aiter__(self):
        yield self._body


def _refusing(status: int, body: bytes, headers: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, stream=_LazyBody(body))
    return httpx.MockTransport(handler)


def _limit_body(reason: str, retry_after: int) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": None, "error": {
        "code": -32600, "message": SECRET_SERVER_TEXT,
        "data": {"reason": reason, "limit": 6, "retry_after": retry_after}}}).encode()


def _client(token_file, transport) -> A2AClient:
    return A2AClient(DoorConfig("https://q.example", token_file), transport=transport)


async def _drain(client: A2AClient) -> None:
    async for _ in client.stream({"message": {}}):
        pass


# --------------------------------------------------------------------------- #3277
@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["rate_limited", "inflight_limit", "stream_limit", "wait_limit"])
async def test_a_429_on_a_stream_is_the_typed_limit_with_its_retry_after(token_file, reason):
    transport = _refusing(429, _limit_body(reason, 9), {"content-type": "application/json"})
    with pytest.raises(DoorError) as exc:
        await _drain(_client(token_file, transport))
    assert (exc.value.code, exc.value.retry_after) == (reason, 9)
    assert SECRET_SERVER_TEXT not in json.dumps(exc.value.as_result())


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(401, "unauthorized"), (413, "too_large"), (500, "unavailable"),
                                         (503, "unavailable"), (418, "protocol"), (429, "rate_limited")])
async def test_any_non_200_on_a_stream_maps_to_its_code(token_file, status, code):
    transport = _refusing(status, SECRET_SERVER_TEXT.encode(), {"retry-after": "7"})
    with pytest.raises(DoorError) as exc:
        await _drain(_client(token_file, transport))
    assert exc.value.code == code


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("quanta_import_strategy", {"document": {"name": "x"}}),
    ("quanta_backtest_batch", {"strategy_id": "s-1", "windows": [{"start": "2026-01-01", "end": "2026-02-01"}]}),
    ("quanta_backtest", {"strategy_id": "s-1"}),
    ("quanta_converse", {"message": "build"}),
])
async def test_a_streamed_tool_refused_429_returns_the_typed_error_not_the_httpx_text(token_file, tool, args):
    transport = _refusing(429, _limit_body("rate_limited", 4), {"content-type": "application/json",
                                                               "retry-after": "4"})
    async with Client(build_server(_client(token_file, transport))) as c:
        res = await c.call_tool(tool, args)
    assert res.is_error is True
    blob = json.dumps(res.structured_content) + res.content[0].text
    assert "streaming response content" not in blob and SECRET_SERVER_TEXT not in blob
    assert res.structured_content["error"] == "rate_limited" and res.structured_content["retry_after"] == 4
    assert json.loads(res.content[0].text) == res.structured_content


# --------------------------------------------------------------------------- #2953
@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [("quanta_portfolio", {}), ("quanta_get_task", {"task_id": "t"}),
                                       ("quanta_wait", {"task_id": "t"}), ("quanta_cancel", {"task_id": "t"})])
async def test_a_refused_call_is_a_tool_error_that_keeps_its_code_and_delay(token_file, tool, args):
    door = FakeDoor()
    door.status_override = 429  # the fake answers retry-after: 7
    async with Client(build_server(_client(token_file, door.transport()))) as c:
        res = await c.call_tool(tool, args)
    assert res.is_error is True
    assert res.structured_content == {"error": "rate_limited", "retry_after": 7,
                                      "message": res.structured_content["message"]}
    assert json.loads(res.content[0].text) == res.structured_content


@pytest.mark.asyncio
async def test_a_successful_call_is_not_an_error(token_file):
    async with Client(build_server(_client(token_file, FakeDoor().transport()))) as c:
        res = await c.call_tool("quanta_portfolio", {})
    assert not res.is_error


@pytest.mark.parametrize("code", ["rate_limited", "inflight_limit", "stream_limit", "wait_limit"])
@pytest.mark.parametrize("retry,said", [(1, "Retry in 1 second."), (10, "Retry in 10 seconds."),
                                        (None, "Retry later.")])
def test_the_message_never_contradicts_retry_after(code, retry, said):
    msg = DoorError(code, retry).message
    assert msg.endswith(said)
    assert "minute" not in msg


def test_the_instructions_name_per_user_limits_never_the_stale_per_grant_four():
    for text in (INSTRUCTIONS, instructions({"inflight": 6, "rpm": 120, "burst": 20})):
        assert "4 Quanta calls" not in text and "per grant" not in text
        assert "each USER" in text and "inflight_limit" in text and "rate_limited" in text
        assert "isError" in text and "retry_after" in text
    hosted = instructions({"inflight": 6, "rpm": 120, "burst": 20})
    assert "at most 6 calls open at once" in hosted and "120 requests per minute with a burst of 20" in hosted
    assert "{" not in hosted and "{" not in INSTRUCTIONS  # no placeholder left
    assert instructions(None) == INSTRUCTIONS


# --------------------------------------------------------------------------- #3006
def test_converse_says_turns_are_serialised_and_how_to_retry_agent_busy():
    for text in (CONVERSE_DESCRIPTION, INSTRUCTIONS):
        assert "ONE at a time per user" in text and "agent_busy" in text and "retry_after" in text
        assert "SAME message" in text and "not charged" in text.replace("nothing was charged", "not charged")


def test_an_agent_busy_refusal_is_rejected_with_its_code_and_delay_not_an_answer():
    v = TaskView("t-9")
    v.apply_task({"id": "t-9", "contextId": "c", "status": {"state": "TASK_STATE_REJECTED", "message": {
        "parts": [{"text": "The user's assistant is busy with another turn: this turn did not run and nothing "
                           "was charged. Send the same message again in 17 seconds."},
                  {"data": {"code": "agent_busy", "retry_after": 17}}]}}})
    out = v.result()
    assert (out["state"], out["code"], out["retry_after"]) == ("rejected", "agent_busy", 17)
    assert "nothing was charged" in out["message"] and "answer" not in out


# --------------------------------------------------------------------------- #3396
def test_operations_and_optimize_point_to_the_per_user_optimization_limit():
    from quanta_mcp.server import OPERATIONS_DESCRIPTION, OPTIMIZE_DESCRIPTION

    for text in (OPERATIONS_DESCRIPTION, OPTIMIZE_DESCRIPTION):
        assert "optimization_limit" in text and "capacity_busy" in text and "per user" in text
    assert "max_wait_s" in OPERATIONS_DESCRIPTION and "nothing charged" in OPERATIONS_DESCRIPTION
