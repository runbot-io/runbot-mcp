"""The legal notice (#3389 A1): a versioned text, present in both modes.

These tests pin that the notice is PRESENT where it must be and that its
version is the one in force, never its wording: the text is swapped by
replacing ``quanta_mcp/legal/notice.<lang>.md`` (English only for now) and bumping ``NOTICE_VERSION``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from fake_door import FakeDoor
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp_compat import Client
from proc_env import base_env
from test_research_only import FakeFreeResearch, _door

from quanta_mcp import legal
from quanta_mcp.client import A2AClient, DoorConfig
from quanta_mcp.server import INSTRUCTIONS, RESEARCH_ONLY_INSTRUCTIONS, build_research_server, build_server

PKG = Path(__file__).resolve().parents[1]
HEAD = re.compile(r"^<!--\s*notice-version:\s*(\S+)\s*-->$")


def _out(res) -> dict:
    out = res.structured_content if getattr(res, "structured_content", None) is not None \
        else json.loads(res.content[0].text)
    return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out


def _servers(tmp_path, token_file):
    account = build_server(A2AClient(DoorConfig("https://q.example", token_file), transport=FakeDoor().transport()))
    research = build_research_server(_door(tmp_path, FakeFreeResearch()))
    return {"account": account, "research": research}


# ------------------------------------------------------------------ the files

@pytest.mark.parametrize("lang", legal.LANGS)
def test_each_file_carries_the_version_in_force_and_no_placeholder(lang):
    text = (PKG / "quanta_mcp" / "legal" / f"notice.{lang}.md").read_text(encoding="utf-8")
    head = HEAD.match(text.splitlines()[0])
    assert head and head.group(1) == legal.NOTICE_VERSION
    assert legal.PLACEHOLDER_MARKER not in text
    short = legal.notice_short(lang)
    assert short and "\n" not in short and len(re.findall(r"[.!?](\s|$)", short)) <= 5
    assert short.split()[0] in legal.notice_full(lang)


def test_a_half_swapped_text_is_refused(tmp_path, monkeypatch):
    (tmp_path / "notice.en.md").write_text("<!-- notice-version: some-older-one -->\n## a\n\nx.\n")
    monkeypatch.setattr(legal, "NOTICE_DIR", tmp_path)
    with pytest.raises(RuntimeError, match="not version"):
        legal._load("en")


def test_no_partner_name_in_the_notice():
    for lang in legal.LANGS:
        for text in (legal.notice_full(lang), legal.INSTRUCTIONS_PREFIX, legal.LEGAL_DESCRIPTION):
            assert "apevsbot" not in text.lower() and "cola larga" not in text.lower()


def test_the_readme_quotes_the_short_notice_in_force():
    readme = (PKG / "README.md").read_text(encoding="utf-8")
    assert legal.notice_short("en") in readme and legal.NOTICE_VERSION in readme


# --------------------------------------------------------- where it is shown

def test_both_instruction_strings_open_with_the_notice():
    for text in (INSTRUCTIONS, RESEARCH_ONLY_INSTRUCTIONS):
        assert text.startswith(legal.INSTRUCTIONS_PREFIX)
        assert legal.NOTICE_VERSION in text[:len(legal.INSTRUCTIONS_PREFIX)]
        assert legal.notice_short("en") in text[:len(legal.INSTRUCTIONS_PREFIX)]


@pytest.mark.parametrize("mode", ["account", "research"])
async def test_quanta_legal_returns_the_versioned_text(tmp_path, token_file, mode):
    server = _servers(tmp_path, token_file)[mode]
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        en = _out(await c.call_tool("quanta_legal", {}))
        other = _out(await c.call_tool("quanta_legal", {"lang": "xx"}))
    assert "quanta_legal" in names
    assert en == {"version": legal.NOTICE_VERSION, "lang": "en", "text": legal.notice_full("en")}
    assert other["lang"] == "en" and other["text"] == en["text"]


def test_the_first_run_payment_message_carries_the_notice(tmp_path):
    choice = _door(tmp_path, FakeFreeResearch()).payment_choice()
    assert choice["first_run"] is True
    assert legal.notice_short("en") in choice["user_message"]


async def _initialize(env: dict, errlog: Path) -> str:
    params = StdioServerParameters(command=sys.executable, args=["-m", "quanta_mcp.server"], env=env)
    with open(errlog, "w") as err:
        async with stdio_client(params, errlog=err) as (read, write):
            async with ClientSession(read, write) as c:
                return (await c.initialize()).instructions or ""


@pytest.mark.parametrize("mode", ["account", "research"])
async def test_an_mcp_client_reads_the_notice_first_at_initialize(tmp_path, token_file, mode):
    env = {"HOME": str(tmp_path), "RUNBOT_WALLET_RECEIPTS_DIR": str(tmp_path / "r")}
    srv = None
    if mode == "account":
        url, srv = FakeDoor(level=2).serve()
        env.update(RUNBOT_A2A_URL=url, RUNBOT_A2A_TOKEN_FILE=str(token_file))
    else:
        env.update(RUNBOT_RESEARCH_URL="https://research.example")
    try:
        instructions = await _initialize(base_env(**env), tmp_path / "stderr.log")
    finally:
        if srv is not None:
            srv.shutdown()
    assert instructions.startswith(f"LEGAL NOTICE ({legal.NOTICE_VERSION})")
    assert legal.notice_short("en") in instructions
