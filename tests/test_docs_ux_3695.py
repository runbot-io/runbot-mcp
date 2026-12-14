"""1.0.11 (#3695, research MCP audit 2026-12-13, lot P2): docs, guide and
agent UX. One test (or more) per finding id; the id is in each test's name."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest
from conftest import SIGNER_MISSING, SIGNER_SKIP_REASON
from fake_research import JOB_ID, FakeResearch, requirement
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp_compat import Client
from proc_env import base_env
from test_release_105 import _door as _paying_door
from test_release_105 import _key_file
from test_research_only import FakeFreeResearch, _door

import quanta_mcp
from quanta_mcp import guide, research
from quanta_mcp.server import SERVER_NAME, USAGE, build_research_server, main

PKG = Path(__file__).resolve().parents[1]
README = (PKG / "README.md").read_text(encoding="utf-8")
FRANCE_EN = ("not available to residents of regulated countries such as France")
FRANCE_FR = "n'est pas ouvert aux résidents de pays réglementés comme la France"


def _out(res) -> dict:
    """A tool's dict answer (unwrapped only when the SDK wrapped it: a job's own result key stays)."""
    out = res.structured_content if getattr(res, "structured_content", None) is not None \
        else json.loads(res.content[0].text)
    return out["result"] if isinstance(out, dict) and set(out) == {"result"} else out


# --------------------------------------------------------------- M6: install

def test_M6_the_readme_says_where_the_plugin_runs_and_has_a_desktop_block():
    head = README.split("## ", 1)[0]
    assert "Claude Code or Claude Desktop on a computer" in head and "not claude.ai on the web" in head
    block = re.search(r"Claude Desktop.*?```json\n(.*?)```", README, re.DOTALL)
    assert block, "no Claude Desktop JSON block"
    config = json.loads(block.group(1))
    server = config["mcpServers"]["runbot"]
    assert server["command"] == "uvx" and server["args"][-1] == "runbot-mcp"
    assert server["env"]["RUNBOT_RESEARCH_URL"] == "https://mcp.runbot.io"


# ------------------------------------------------------- m2: optimisation length

@pytest.mark.parametrize("lang,needle", [
    ("en", "duration_secs is any whole number from 120 to 3600"),
    ("fr", "duration_secs est un nombre entier de 120 à 3600"),
])
def test_m2_the_guide_says_what_the_door_sells(lang, needle):
    text = guide.guide_view(lang=lang)["text"]
    assert needle in text
    assert "120 to 3600" in research.CALL_DESCRIPTION  # the door's own words


# ---------------------------------------------------------- m3: one failure field

async def test_m3_every_local_refusal_carries_code_and_error(tmp_path):
    fake = FakeResearch([requirement(amount=2_000_000)])
    door = _paying_door(tmp_path, fake.transport(), limits_env={"RUNBOT_WALLET_LIMIT_PER_CALL_USD": "1"})
    server = build_research_server(door)
    async with Client(server) as c:
        bad_skill = _out(await c.call_tool("quanta_research_call", {"skill_id": "Not A Skill"}))
        bad_max = _out(await c.call_tool("quanta_research_call", {"skill_id": "backtest.run", "max_usd": "-1"}))
        over = _out(await c.call_tool("quanta_research_call", {"skill_id": "backtest.run", "input": {}}))
        quote = _out(await c.call_tool("quanta_research_call", {"skill_id": "backtest.run", "quote_only": True}))
        bad_job = _out(await c.call_tool("quanta_research_job", {"job_id": "rj_short"}))
        bad_pay = _out(await c.call_tool("quanta_research_pay", {"job_id": "x"}))
    for out, code in ((bad_skill, "invalid_skill"), (bad_max, "invalid_max_usd"), (over, "limit_exceeded"),
                      (bad_job, "invalid_job"), (bad_pay, "invalid_job")):
        assert out["code"] == out["error"] == code
    assert quote["refusal"]["code"] == quote["refusal"]["error"] == "limit_exceeded"
    assert fake.payments == []


def test_m3_a_service_code_is_kept_and_a_message_is_not_a_code():
    assert research.coded({"error": "x", "code": "service_code"})["code"] == "service_code"
    assert "code" not in research.coded({"state": "no_wallet", "error": "No key stored. Run set-key."})
    assert research.coded("text") == "text"


def test_m3_the_descriptions_say_how_a_failure_reads():
    for text in (research.CALL_DESCRIPTION, research.JOB_DESCRIPTION, research.PAY_DESCRIPTION):
        assert "not an MCP error: test its code field" in text


def test_m3_the_guide_unknown_section_carries_code():
    out = guide.guide_view("nope")
    assert out["code"] == out["error"] == "unknown_section"


# ------------------------------------------------------------ m14: polling pace

def test_m14_a_queued_or_running_job_says_when_to_read_it_again():
    assert research.paced({"job_id": JOB_ID, "state": "queued", "tool": "backtest.run"})["poll_after_s"] == 10
    assert research.paced({"job_id": JOB_ID, "state": "running", "tool": "optimize.run"})["poll_after_s"] == 30
    assert research.paced({"job_id": JOB_ID, "state": "queued"}, "optimize.run")["poll_after_s"] == 30
    assert "poll_after_s" not in research.paced({"job_id": JOB_ID, "state": "succeeded", "tool": "backtest.run"})
    assert "poll_after_s" not in research.paced({"code": "x"})
    for text in (research.CALL_DESCRIPTION, research.JOB_DESCRIPTION):
        assert "poll_after_s" in text and "30 s for optimize.run" in text


# --------------------------------------------------- m15: France, past results

def test_m15_the_france_rule_is_in_the_readme_going_live_and_both_guides():
    going_live = README.split("**Going live.**", 1)[1].split("\n\n", 1)[0]
    assert FRANCE_EN in going_live
    assert FRANCE_EN in guide.guide_view(lang="en")["text"]
    assert FRANCE_FR in guide.guide_view(lang="fr")["text"]
    assert FRANCE_EN in guide.guide_view(research_only=True)["text"]


def test_m15_a_paid_result_carries_the_past_results_note():
    done = {"job_id": JOB_ID, "tool": "backtest.run", "state": "succeeded", "result": {"x": 1}}
    assert research.paced(done)["past_results_note"].startswith("Results on past data: past results do not "
                                                                "predict future results.")
    assert "past_results_note" not in research.paced({**done, "tool": "strategy.validate"})
    assert "past_results_note" not in research.paced({**done, "result": None})


@pytest.mark.skipif(SIGNER_MISSING, reason=SIGNER_SKIP_REASON)
async def test_m15_the_job_tool_returns_the_note_with_a_settled_result(tmp_path):
    key_path, _ = _key_file(tmp_path)
    fake = FakeResearch()
    door = _paying_door(tmp_path, fake.transport(), key_file=key_path,
                        limits_env={"RUNBOT_WALLET_TESTNET_ONLY": "true"})
    async with Client(build_research_server(door)) as c:
        paid = _out(await c.call_tool("quanta_research_call", {"skill_id": "backtest.run", "input": {}}))
        job = _out(await c.call_tool("quanta_research_job", {"job_id": JOB_ID}))
    assert paid["status"] == 202 and paid["poll_after_s"] == 10  # m14 on the real answer
    assert job["result"] and job["past_results_note"] == research.PAST_RESULTS_NOTE


# ---------------------------------------------------------- m16: input example

def test_m16_the_call_description_shows_an_input_and_points_at_the_tools():
    text = research.CALL_DESCRIPTION
    assert "/research/skills" not in text and "GET" not in text.split(".")[0]
    assert 'quanta_research_call("backtest.run", {"strategy": <the strategy file as a JSON object>' in text
    assert "quanta_start lists the skills" in text and '{"document": <file>}' in text


# ------------------------------------------- m17: account-only lines, wording

@pytest.mark.parametrize("lang", ["en", "fr"])
def test_m17_research_only_leaves_out_the_account_only_lines(lang):
    account = guide.guide_view(lang=lang)["text"]
    research_only = guide.guide_view(research_only=True, lang=lang)["text"]
    line = {"en": "give each banked strategy's id in the app too",
            "fr": "donnez aussi l'id de chaque stratégie conservée dans l'application"}[lang]
    assert line in account and line not in research_only
    assert "<!--" not in account and "<!--" not in research_only  # the flag never reaches the served guide
    assert not re.search(r"\bid\b", research_only)  # no strategy id left in research-only mode


def test_m17_the_reworded_lines_read_as_method():
    text = guide.guide_view()["text"].lower()
    for phrase in ("making it positive is what the optimizer is for", "aim for at least 200",
                   "softer than an expert's", "as straight as possible"):
        assert phrase not in text
    assert "nothing ensures it finds a better result" in text and "not targets and not a forecast" in text
    fr = guide.guide_view(lang="fr")["text"].lower()
    assert "le rendre positif, c'est le rôle de l'optimiseur" not in fr and "visez au moins 200" not in fr


def test_m17_a_flag_on_a_free_text_line_or_emptying_a_section_is_refused():
    with pytest.raises(RuntimeError, match="flags a line"):
        guide.parse("<!-- section: a -->\n## A\n- Suggested: x\nfree <!-- account -->\n")
    with pytest.raises(RuntimeError, match="no line left"):
        guide.parse("<!-- section: a -->\n## A\n- Suggested: x <!-- account -->\n")


# --------------------------------------------------------- m19: expert coming

def test_m19_the_expert_is_marked_coming_in_the_readme_and_server_json():
    feature = next(line for line in README.splitlines() if "strategy expert" in line and line.startswith("- "))
    assert "coming" in feature
    server = json.loads((PKG / "server.json").read_text(encoding="utf-8"))
    assert "expert coming" in server["description"] and len(server["description"]) <= 100


# --------------------------------------------- m20: a constrained install

def _pins() -> dict[str, str]:
    out = {}
    for line in (PKG / "constraints.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, _, version = line.partition("==")
            out[re.sub(r"[-_.]+", "-", name).lower()] = version
    return out


def test_m20_constraints_pin_every_direct_dependency_and_the_signer_stack():
    pins = _pins()
    for name in ("mcp", "httpx", "x402", "keyring", "eth-account", "web3", "cryptography", "pydantic"):
        assert name in pins, name
    assert pins["x402"] == "2.15.0"  # the same as pyproject's own pin


def test_m20_the_closure_of_a_default_install_is_pinned():
    """Every package a default install pulls in, as resolved here, is in
    constraints.txt — on the pinned stack only (the 1.x SDK job resolves
    another closure, by design)."""
    pins = _pins()
    if metadata.version("mcp") != pins["mcp"]:
        pytest.skip("not the pinned stack (mcp 1.x job)")
    import tomllib

    from packaging.requirements import Requirement

    # Seeded from pyproject's own [project].dependencies, not from the installed
    # runbot-mcp metadata: a suite may run with the package uninstalled, testing
    # the source tree on sys.path. Extras requested on an edge (x402[evm]) are
    # followed: they are part of a default install.
    project = tomllib.loads((PKG / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    seen: set[str] = set()
    visited: set[tuple[str, frozenset[str]]] = set()
    todo = [r for r in map(Requirement, project["dependencies"])
            if r.marker is None or r.marker.evaluate({"extra": ""})]
    while todo:
        req = todo.pop()
        key = re.sub(r"[-_.]+", "-", req.name).lower()
        extras = frozenset(req.extras)
        if (key, extras) in visited:
            continue
        visited.add((key, extras))
        seen.add(key)
        for raw in metadata.requires(req.name) or []:
            sub = Requirement(raw)
            if sub.marker is None or any(sub.marker.evaluate({"extra": e}) for e in {"", *extras}):
                todo.append(sub)
    missing = sorted(k for k in seen if k not in pins and not k.startswith("pywin32"))
    assert missing == []


def test_m20_the_readme_documents_the_constrained_install():
    assert "uvx --constraints constraints.txt runbot-mcp" in README
    assert '--pip-args="--constraint constraints.txt"' in README


# ------------------------------------------------- n1 / n2: name, version, flags

async def test_n1_server_info_carries_the_name_and_the_version(tmp_path):
    env = base_env(HOME=tmp_path, PYTHONPATH=PKG, RUNBOT_RESEARCH_URL="https://research.example")
    params = StdioServerParameters(command=sys.executable, args=["-m", "quanta_mcp.server"], env=env,
                                   cwd=str(tmp_path))
    with open(tmp_path / "stderr.log", "w") as err:
        async with stdio_client(params, errlog=err) as (read, write):
            async with ClientSession(read, write) as c:
                init = await c.initialize()
    info = getattr(init, "server_info", None) or init.serverInfo
    assert (info.name, info.version) == (SERVER_NAME, quanta_mcp.__version__) == ("runbot", "1.0.11")


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_n2_version_prints_and_exits_0_without_any_setting(flag, capsys, monkeypatch):
    for name in ("RUNBOT_RESEARCH_URL", "QUANTA_RESEARCH_URL", "RUNBOT_A2A_URL", "QUANTA_A2A_URL"):
        monkeypatch.delenv(name, raising=False)
    assert main([flag]) == 0
    assert capsys.readouterr().out == f"runbot-mcp {quanta_mcp.__version__}\n"


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_n2_help_prints_usage_and_exits_0(flag, capsys):
    assert main([flag]) == 0
    out = capsys.readouterr().out
    assert out == USAGE and "RUNBOT_RESEARCH_URL" in out and "nothing to connect to" not in out


def test_n2_an_unknown_argument_is_refused_with_the_usage(capsys):
    assert main(["--bogus"]) == 2
    assert "unknown arguments" in capsys.readouterr().err


def test_n2_the_console_script_answers_version(tmp_path):
    p = subprocess.run([sys.executable, "-m", "quanta_mcp.server", "--version"], capture_output=True, text=True,
                       timeout=60, env=base_env(HOME=tmp_path, PYTHONPATH=PKG), cwd=str(tmp_path))
    assert p.returncode == 0 and p.stdout.strip() == f"runbot-mcp {quanta_mcp.__version__}"


def test_n2_the_wallet_command_answers_version(capsys):
    from quanta_mcp import wallet
    with pytest.raises(SystemExit) as exit_:
        wallet.main(["--version"])
    assert exit_.value.code == 0 and capsys.readouterr().out.strip() == f"runbot-mcp-wallet {quanta_mcp.__version__}"


# ----------------------------------------------------------- n5: user_message

def test_n5_the_user_message_speaks_to_the_user_and_names_the_service_network(tmp_path):
    door = _door(tmp_path, FakeFreeResearch())
    mainnet = door.payment_choice(service_network="eip155:8453")["user_message"]
    assert "(the user can set one)" not in mainnet and "you can set one" in mainnet
    assert "Base mainnet (real USDC), the network this service charges on" in mainnet
    assert "Sepolia" not in mainnet
    unknown = door.payment_choice()["user_message"]
    assert "Base mainnet" in unknown and "Base Sepolia" in unknown  # unknown network: both, as before


async def test_n5_start_passes_the_service_network(tmp_path):
    class MainnetStart(FakeFreeResearch):
        def answer(self, method, path, headers, body):
            status, out = super().answer(method, path, headers, body)
            if path == "/research/skills/start":
                out = {**out, "payment": {"state": "open", "rail": {"network": "eip155:8453"}}}
            return status, out

    out = await _door(tmp_path, MainnetStart()).start()
    assert "Sepolia" not in out["payment_choice"]["user_message"]


# --------------------------------------------------------- n7: interpreters

def test_n7_every_python_the_classifiers_name_runs_in_ci():
    pyproject = (PKG / "pyproject.toml").read_text(encoding="utf-8")
    named = set(re.findall(r'"Programming Language :: Python :: (3\.\d+)"', pyproject))
    ci = (PKG / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    matrix = set(re.findall(r'"(3\.\d+)"', re.search(r"python: \[(.*?)\]", ci).group(1)))
    assert named == matrix and "3.14" in named


# ----------------------------------------------------- n9: no signer, skipped

def test_n9_a_missing_signer_skips_with_its_reason():
    assert "pip install -c constraints.txt -e '.[test]'" in SIGNER_SKIP_REASON
    assert isinstance(SIGNER_MISSING, bool)


# ---------------------------------------------------------- n10: annotations

async def test_n10_free_tools_are_read_only_and_paid_ones_are_not(tmp_path):
    async with Client(build_research_server(_door(tmp_path, FakeFreeResearch()))) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}

    def read_only(tool):
        ann = tool.annotations
        return getattr(ann, "read_only_hint", None) if hasattr(ann, "read_only_hint") else ann.readOnlyHint

    free = {"quanta_start", "quanta_tour", "quanta_legal", "quanta_guide", "quanta_research_job",
            "quanta_wallet_status"}
    paid = {"quanta_research_call", "quanta_research_pay"}
    assert set(tools) == free | paid
    assert all(read_only(tools[n]) is True for n in free)
    assert all(read_only(tools[n]) is False for n in paid)
