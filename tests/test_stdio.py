"""The door as Claude Code runs it: a stdio SUBPROCESS configured by
environment only, against a loopback fake A2A door. The token appears in no
tool result and in nothing the process writes; a bad token file or a
non-https URL stops it at start."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from fake_door import TOKEN, FakeDoor
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from proc_env import base_env


def _env(url, token_file):
    return base_env(QUANTA_A2A_URL=url, QUANTA_A2A_TOKEN_FILE=token_file)


@pytest.mark.asyncio
async def test_a_stdio_session_runs_a_turn_and_leaks_no_token(token_file, tmp_path):
    door = FakeDoor(level=2)
    url, srv = door.serve()
    errlog = tmp_path / "stderr.log"
    try:
        params = StdioServerParameters(command=sys.executable, args=["-m", "quanta_mcp.server"],
                                       env=_env(url, token_file))
        with open(errlog, "w") as err:
            async with stdio_client(params, errlog=err) as (read, write):
                async with ClientSession(read, write) as c:
                    await c.initialize()
                    tools = {t.name for t in (await c.list_tools()).tools}
                    res = await c.call_tool("quanta_converse", {"message": "build a BTC strategy"})
    finally:
        srv.shutdown()
    assert tools == {"quanta_portfolio", "quanta_converse", "quanta_confirm", "quanta_get_task", "quanta_backtest",
                     "quanta_cancel", "quanta_optimize", "quanta_expedition_launch", "quanta_expedition_read",
                     "quanta_wait_approval", "quanta_markets", "quanta_backtest_trades", "quanta_optimize_read",
                     "quanta_apply_variant", "quanta_backtest_read", "quanta_delete_strategy",
                     "quanta_rename_strategy", "quanta_strategy_read", "quanta_set_param", "quanta_what_if", "quanta_operations",
                     "quanta_bots", "quanta_bot_read", "quanta_bot_readiness", "quanta_bot_trades", "quanta_strategy_clone",
         "quanta_wait", "quanta_trades_aggregate", "quanta_backtest_batch", "quanta_validate_strategy", "quanta_import_strategy",
         "quanta_bot_stop", "quanta_bot_stop_all", "quanta_revoke_grant", "quanta_bot_deploy",
         "quanta_bot_restake", "quanta_legal", "quanta_guide"}
    # 2.x names it structured_content, 1.x structuredContent (P4-C runs the suite on both).
    structured = getattr(res, "structured_content", None) if hasattr(res, "structured_content") \
        else res.structuredContent
    out = structured if structured is not None else json.loads(res.content[0].text)
    out = out.get("result", out)
    assert out["state"] == "completed" and out["answer"] == "I built a strategy."
    assert TOKEN not in json.dumps(out)
    assert TOKEN not in errlog.read_text()
    assert any(r["headers"].get("authorization") == f"Bearer {TOKEN}" for r in door.requests)


@pytest.mark.parametrize("mode,url,needle", [
    pytest.param(0o644, "http://127.0.0.1:9", "mode 600",
                 marks=pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits (quanta_mcp.files)")),
    (0o600, "http://app.example", "https://"),
])
def test_the_server_refuses_to_start(token_file, mode, url, needle):
    os.chmod(token_file, mode)
    p = subprocess.run([sys.executable, "-m", "quanta_mcp.server"], env=_env(url, token_file),
                       capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert p.returncode == 2
    assert needle in p.stderr and TOKEN not in p.stderr + p.stdout
