"""The A2A client of the MCP door: configuration refusals, the two reachable
URLs, the token file rules, and fixed error messages that never echo server
text or the token."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest
from fake_door import SECRET_SERVER_TEXT, TOKEN, FakeDoor

from quanta_mcp import client as qc
from quanta_mcp.client import A2AClient, ConfigError, DoorConfig, DoorError

PKG = Path(qc.__file__).resolve().parent
POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits: Windows reports 0o666 (quanta_mcp.files)")


@pytest.mark.parametrize("url", ["https://app.example", "https://app.example/", "http://127.0.0.1:8017",
                                 "http://localhost:9999", "http://[::1]:9"])
def test_accepted_urls(url):
    assert qc.check_base_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://app.example", "ftp://x", "", "app.example",
                                 "https://u:p@app.example", "https://app.example/?x=1", "http://192.0.2.1"])
def test_refused_urls(url):
    with pytest.raises(ConfigError):
        qc.check_base_url(url)


@POSIX_ONLY
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o666])
def test_a_token_file_readable_beyond_its_owner_refuses_to_start(token_file, mode):
    os.chmod(token_file, mode)
    with pytest.raises(ConfigError) as exc:
        DoorConfig.from_env({"QUANTA_A2A_URL": "https://q.example", "QUANTA_A2A_TOKEN_FILE": str(token_file)})
    assert TOKEN not in str(exc.value)


def test_missing_settings_refuse_to_start(token_file, tmp_path):
    for env in ({}, {"QUANTA_A2A_URL": "https://q.example"},
                {"QUANTA_A2A_URL": "https://q.example", "QUANTA_A2A_TOKEN_FILE": str(tmp_path / "nope")}):
        with pytest.raises(ConfigError):
            DoorConfig.from_env(env)
    assert DoorConfig.from_env({"QUANTA_A2A_URL": "https://q.example",
                                "QUANTA_A2A_TOKEN_FILE": str(token_file)}).token_file == token_file


def test_account_mode_reads_runbot_names_then_quanta_fallbacks(token_file, tmp_path):
    new = DoorConfig.from_env({"RUNBOT_A2A_URL": "https://new.example", "RUNBOT_A2A_TOKEN_FILE": str(token_file)})
    assert new.base_url.startswith("https://new.example") and new.token_file == token_file
    mixed = DoorConfig.from_env({"RUNBOT_A2A_URL": "https://new.example", "QUANTA_A2A_URL": "https://old.example",
                                 "QUANTA_A2A_TOKEN_FILE": str(token_file)})
    assert mixed.base_url.startswith("https://new.example") and mixed.token_file == token_file
    with pytest.raises(ConfigError, match="RUNBOT_A2A_TOKEN_FILE"):
        DoorConfig.from_env({"RUNBOT_A2A_URL": "https://new.example"})


def _client(token_file, door, base="https://q.example"):
    return A2AClient(DoorConfig(base, token_file), transport=door.transport())


def test_the_client_builds_exactly_two_urls(token_file):
    c = _client(token_file, FakeDoor())
    assert c.url("/api/a2a") == "https://q.example/api/a2a"
    assert c.url("/.well-known/agent-card.json") == "https://q.example/.well-known/agent-card.json"
    for other in ("/api/chat", "/api/strategies", "/api/a2a/../chat", "/api/service/chat", ""):
        with pytest.raises(ValueError):
            c.url(other)


def test_every_http_call_in_the_package_goes_through_url():
    """No module builds a request URL by hand: every httpx verb call passes
    ``self.url(...)`` as its URL argument."""
    verbs = {"get", "post", "put", "patch", "delete", "request", "stream"}
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in verbs
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "http"):
                url_arg = node.args[1] if node.func.attr in ("stream", "request") else node.args[0]
                assert (isinstance(url_arg, ast.Call) and isinstance(url_arg.func, ast.Attribute)
                        and url_arg.func.attr == "url"), f"{path.name}:{node.lineno}"


@pytest.mark.asyncio
async def test_requests_carry_the_token_header_only_and_reach_allowed_paths(token_file):
    door = FakeDoor()
    c = _client(token_file, door)
    await c.call("GetTask", {"id": "t-1"})
    await c.card()
    async for _ in c.stream({"message": {"role": "ROLE_USER", "messageId": "m", "parts": [{"text": "x"}]}}):
        pass
    assert {r["path"] for r in door.requests} <= {"/api/a2a", "/.well-known/agent-card.json"}
    rpc = [r for r in door.requests if r["path"] == "/api/a2a"]
    assert all(r["headers"]["authorization"] == f"Bearer {TOKEN}" for r in rpc)
    assert all(r["headers"]["a2a-version"] == "1.0" for r in rpc)
    assert all(r["headers"]["user-agent"].startswith("runbot-mcp/") for r in door.requests)
    assert all(TOKEN.encode() not in r["body"] for r in door.requests)
    card = [r for r in door.requests if r["path"] == "/.well-known/agent-card.json"][0]
    assert "authorization" not in card["headers"]  # the public card needs no token


@pytest.mark.asyncio
async def test_the_token_is_re_read_on_each_call(token_file):
    door = FakeDoor()
    c = _client(token_file, door)
    await c.call("GetTask", {"id": "t"})
    token_file.write_text("qa2a_" + "R" * 43)
    with pytest.raises(DoorError) as exc:
        await c.call("GetTask", {"id": "t"})
    assert exc.value.code == "unauthorized"
    assert door.requests[-1]["headers"]["authorization"] == "Bearer qa2a_" + "R" * 43


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(401, "unauthorized"), (429, "rate_limited"), (413, "too_large"),
                                         (500, "unavailable"), (503, "unavailable"), (418, "protocol")])
async def test_http_failures_are_fixed_messages(token_file, status, code):
    door = FakeDoor()
    door.status_override = status
    with pytest.raises(DoorError) as exc:
        await _client(token_file, door).call("GetTask", {"id": "t"})
    assert exc.value.code == code
    blob = str(exc.value.as_result())
    assert SECRET_SERVER_TEXT not in blob and "hunter2" not in blob and TOKEN not in blob
    if code == "rate_limited":
        assert exc.value.retry_after == 7


def _r429(body, headers=None):
    import httpx
    return httpx.Response(429, json=body, headers=headers or {})


@pytest.mark.parametrize("reason", ["inflight_limit", "stream_limit", "rate_limited"])
def test_a_429_keeps_the_doors_named_limit_as_its_own_code(reason):
    # #3041: the door's error.data.reason tells the limits apart; the header wins for retry_after
    body = {"jsonrpc": "2.0", "id": None,
            "error": {"code": -32600, "message": SECRET_SERVER_TEXT,
                      "data": {"reason": reason, "limit": 4, "retry_after": 5}}}
    err = A2AClient._status_error(_r429(body, {"Retry-After": "9"}))
    assert (err.code, err.retry_after) == (reason, 9)
    assert SECRET_SERVER_TEXT not in str(err.as_result())
    assert A2AClient._status_error(_r429(body)).retry_after == 5  # no header: the body's delay


@pytest.mark.parametrize("body", [{"error": {"code": -32600, "data": {"reason": "<script>"}}},
                                  {"error": {"code": -32600, "data": "x"}}, {"error": "x"}, ["x"], {}])
def test_a_429_with_an_unknown_or_malformed_reason_is_rate_limited(body):
    err = A2AClient._status_error(_r429(body))
    assert (err.code, err.retry_after) == ("rate_limited", None)


@pytest.mark.asyncio
async def test_a_jsonrpc_error_never_echoes_the_server_message(token_file):
    door = FakeDoor()
    door.rpc_error = {"code": -32001, "message": SECRET_SERVER_TEXT}
    with pytest.raises(DoorError) as exc:
        await _client(token_file, door).call("GetTask", {"id": "t"})
    assert exc.value.code == "task_not_found" and "hunter2" not in str(exc.value.as_result())


@pytest.mark.asyncio
async def test_an_unreachable_door(token_file):
    import httpx

    def boom(request):
        raise httpx.ConnectError("refused: " + TOKEN)

    c = A2AClient(DoorConfig("https://q.example", token_file), transport=httpx.MockTransport(boom))
    with pytest.raises(DoorError) as exc:
        await c.call("GetTask", {"id": "t"})
    assert exc.value.code == "unreachable" and TOKEN not in str(exc.value.as_result())


def test_the_door_imports_no_backend_code():
    """Its own package, its own venv: only the stdlib, httpx, mcp and itself."""
    import sys

    allowed_roots = {"httpx", "mcp", "quanta_mcp", "__future__"} | set(sys.stdlib_module_names)
    for path in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                # Plan 3.8: the signer's SDKs, in wallet.py only (lazy: see the next test).
                extra = WALLET_ONLY_ROOTS if path.name == "wallet.py" else set()
                assert n.split(".")[0] in allowed_roots | extra, f"{path.name} imports {n}"


WALLET_ONLY_ROOTS = {"x402", "eth_account", "keyring"}


def test_the_signer_sdks_are_imported_lazily():
    """Plan 3.8: the hosted endpoint imports quanta_mcp.server and never signs,
    so no module imports x402 / eth_account / keyring at module level."""
    for path in PKG.glob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                assert n.split(".")[0] not in WALLET_ONLY_ROOTS, f"{path.name} imports {n} at module level"


def test_strategy_read_export_is_decoded_from_its_json_text_with_its_integers():
    """2026-11-26: A2A turned the export's integers into doubles
    (period 14.0, backtestRange [1793065890.0, ...]) and the validator refused
    the round trip. The door now sends the same document as text too."""
    import json

    from quanta_mcp.client import TaskView, lossless_export

    doc = {"name": "x", "params": {"indicators": [{"configs": {"period": 14, "mult": 10.0}}]},
           "backtestInputDatas": {"backtestRange": [1793065890, 1795657890]}, "version": "1.1.13"}
    as_doubles = {"name": "x", "params": {"indicators": [{"configs": {"period": 14.0, "mult": 10.0}}]},
                  "backtestInputDatas": {"backtestRange": [1793065890.0, 1795657890.0]}, "version": "1.1.13"}
    wire = {"strategy_id": "s-1", "export": as_doubles, "content_hash": "sha256:" + "0" * 64,
            "export_json": json.dumps(doc)}
    view = TaskView("t-1", "c-1")
    view.apply_task({"status": {"state": "TASK_STATE_COMPLETED"},
                     "artifacts": [{"name": "strategy-export", "parts": [{"data": wire}]}]})
    out = view.result()["result"]
    assert "export_json" not in out and out["export"] == doc
    configs = out["export"]["params"]["indicators"][0]["configs"]
    assert type(configs["period"]) is int and type(configs["mult"]) is float
    assert all(type(x) is int for x in out["export"]["backtestInputDatas"]["backtestRange"])
    # An older door (no export_json): the result as it came, never invented.
    older = {k: v for k, v in wire.items() if k != "export_json"}
    assert lossless_export(older) == older
