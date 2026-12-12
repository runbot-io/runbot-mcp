"""Research-only mode (#3281 A6): ``QUANTA_RESEARCH_URL`` alone starts the
plugin with no account and no token — the research tools plus the free
``quanta_start`` / ``quanta_tour``, and a first-run payment choice. Both
configured is unchanged; neither is refused with both options named."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fake_door import TOKEN, FakeDoor
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp_compat import Client
from proc_env import base_env
from quanta_mcp.client import ConfigError
from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor, partner_doc_url
from quanta_mcp.server import INSTRUCTIONS, RESEARCH_ONLY_INSTRUCTIONS, build_research_server
from quanta_mcp.wallet import KeyStore, Wallet

RESEARCH_TOOLS = {"quanta_research_call", "quanta_research_job", "quanta_research_pay", "quanta_wallet_status"}
FREE_TOOLS = {"quanta_start", "quanta_tour"}
#: #3389 A1: the free legal notice, in both modes.
LEGAL_TOOLS = {"quanta_legal", "quanta_guide"}
ACCOUNT_TOOLS = {
    "quanta_portfolio", "quanta_converse", "quanta_confirm", "quanta_get_task", "quanta_backtest", "quanta_cancel",
    "quanta_optimize", "quanta_expedition_launch", "quanta_expedition_read", "quanta_wait_approval",
    "quanta_markets", "quanta_backtest_trades", "quanta_optimize_read", "quanta_apply_variant",
    "quanta_backtest_read", "quanta_delete_strategy", "quanta_rename_strategy", "quanta_strategy_read",
    "quanta_set_param", "quanta_what_if", "quanta_operations", "quanta_bots", "quanta_bot_read",
    "quanta_bot_readiness", "quanta_bot_trades", "quanta_strategy_clone", "quanta_wait", "quanta_trades_aggregate",
    "quanta_backtest_batch", "quanta_validate_strategy", "quanta_import_strategy", "quanta_bot_stop",
    "quanta_bot_stop_all", "quanta_revoke_grant", "quanta_bot_deploy", "quanta_bot_restake"}
START_BODY = {"capabilities": {"free": ["start", "tour"]}, "prices": {"available": True}, "payment": {"state": "open"},
              "next_step": "call tour"}
TOUR_BODY = {"format": "research-tour/1", "markets": ["BTC-USDT"]}


class FakeFreeResearch:
    """The research service's two free tools, over loopback HTTP."""

    def __init__(self):
        self.requests: list[tuple[str, str, dict, dict]] = []

    def answer(self, method: str, path: str, headers: dict, body: dict) -> tuple[int, dict]:
        self.requests.append((method, path, headers, body))
        if method == "POST" and path == "/research/skills/start":
            return 200, {**START_BODY, "echo": body.get("input")}
        if method == "POST" and path == "/research/skills/tour":
            return 200, {**TOUR_BODY, "echo": body.get("input")}
        return 404, {"code": "unknown"}

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content or b"{}")
            status, out = self.answer(request.method, request.url.path, dict(request.headers), body)
            return httpx.Response(status, json=out)
        return httpx.MockTransport(handle)

    def serve(self) -> tuple[str, ThreadingHTTPServer]:
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                status, out = fake.answer("POST", self.path, {k.lower(): v for k, v in self.headers.items()}, body)
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{srv.server_address[1]}", srv


def _door(tmp_path, fake, partner_doc=None, limits_env=None) -> ResearchDoor:
    receipts = ReceiptStore(tmp_path / "receipts")
    budget = Budget(Limits.from_env(limits_env or {}), receipts.spent_since)
    return ResearchDoor("https://research.example", Wallet(KeyStore(tmp_path / "wallet.key")), budget, receipts,
                        transport=fake.transport(), partner_doc=partner_doc)


def _out(res) -> dict:
    out = res.structured_content if getattr(res, "structured_content", None) is not None \
        else json.loads(res.content[0].text)
    return out.get("result", out)


def _env(**kw) -> dict:
    return base_env(HOME=os.environ.get("HOME", "/nonexistent"), **kw)


# ------------------------------------------------------------------ in process

async def test_research_only_lists_research_and_free_tools_and_no_account_tool(tmp_path):
    server = build_research_server(_door(tmp_path, FakeFreeResearch()))
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == RESEARCH_TOOLS | FREE_TOOLS | LEGAL_TOOLS
    assert not names & ACCOUNT_TOOLS


async def test_start_answers_the_service_plus_the_local_payment_choice(tmp_path):
    fake = FakeFreeResearch()
    server = build_research_server(_door(tmp_path, fake))
    async with Client(server) as c:
        out = _out(await c.call_tool("quanta_start", {"wallet": "no_wallet"}))
        tour = _out(await c.call_tool("quanta_tour", {}))
    assert out["status"] == 200 and out["next_step"] == "call tour" and out["echo"] == {"wallet": "no_wallet"}
    choice = out["payment_choice"]
    assert choice["first_run"] is True
    assert [o["id"] for o in choice["options"]] == ["x402", "partner_credits"]
    x402 = choice["options"][0]
    # 1.0.0: no limit by default, and the network is the one the service asks for.
    assert x402["limits"]["per_call_usd"] is None and x402["limits"]["mainnet_allowed"] is True
    assert "no spending limit set" in x402["limitations"][0]
    assert "Base mainnet" in choice["user_message"] and "x402" in choice["user_message"]
    partner = choice["options"][1]
    assert partner["doc_url"] is None and "partner account" in partner["summary"]
    assert "http" not in partner["summary"] and "http" not in choice["user_message"]
    assert tour["status"] == 200 and tour["markets"] == ["BTC-USDT"]
    # Free calls carry no token and no payment.
    for _, _, headers, _ in fake.requests:
        assert "authorization" not in headers and "x-payment" not in headers


async def test_the_partner_doc_url_is_the_one_configured(tmp_path):
    door = _door(tmp_path, FakeFreeResearch(), partner_doc="https://partner.example/credits")
    choice = (await door.start())["payment_choice"]
    assert choice["options"][1]["doc_url"] == "https://partner.example/credits"
    assert "https://partner.example/credits" in choice["options"][1]["summary"]
    assert "https://partner.example/credits" in choice["user_message"]


async def test_payment_choice_follows_the_user_limits_and_first_run(tmp_path):
    door = _door(tmp_path, FakeFreeResearch(), limits_env={"QUANTA_WALLET_LIMIT_PER_CALL_USD": "0.125",
                                                           "QUANTA_WALLET_ALLOW_MAINNET": "true"})
    door.receipts.create(tool="backtest.run", resource="/research/skills/backtest.run", scheme="exact",
                         network="eip155:84532", asset="0x" + "0" * 40, pay_to="0x" + "1" * 40,
                         amount_atomic=1000, valid_before=2_000_000_000)
    choice = door.payment_choice()
    assert choice["first_run"] is False
    assert "$0.125 per call" in choice["options"][0]["limitations"][0]
    assert "Base mainnet" in choice["user_message"]


def test_no_partner_onboarding_text_in_the_plugin(tmp_path):
    from quanta_mcp import research, server
    texts = [RESEARCH_ONLY_INSTRUCTIONS, research.START_DESCRIPTION, research.TOUR_DESCRIPTION,
             json.dumps(_door(tmp_path, FakeFreeResearch()).payment_choice()), server.NOTHING_CONFIGURED]
    for text in texts:
        assert "apevsbot" not in text.lower() and "cola larga" not in text.lower()


@pytest.mark.parametrize("raw,ok", [
    ("", None), ("https://partner.example/doc#credits", "https://partner.example/doc#credits"),
    ("http://partner.example/doc", ConfigError), ("https://u:p@partner.example/", ConfigError),
    ("javascript:alert(1)", ConfigError), ("https://partner.example/a b", ConfigError),
])
def test_partner_doc_url_is_checked(raw, ok):
    env = {"QUANTA_PARTNER_DOC_URL": raw}
    if ok is ConfigError:
        with pytest.raises(ConfigError, match="QUANTA_PARTNER_DOC_URL"):  # the variable actually read
            partner_doc_url(env)
    else:
        assert partner_doc_url(env) == ok


# ---------------------------------------------------------------- stdio boot

async def _stdio_tools(env: dict, errlog, call: str | None = None) -> tuple[set, dict | None, str]:
    params = StdioServerParameters(command=sys.executable, args=["-m", "quanta_mcp.server"], env=env)
    with open(errlog, "w") as err:
        async with stdio_client(params, errlog=err) as (read, write):
            async with ClientSession(read, write) as c:
                init = await c.initialize()
                names = {t.name for t in (await c.list_tools()).tools}
                out = _out(await c.call_tool(call, {})) if call else None
    return names, out, init.instructions or ""


async def test_research_only_boots_over_stdio_without_any_token(tmp_path):
    fake = FakeFreeResearch()
    url, srv = fake.serve()
    errlog = tmp_path / "stderr.log"
    try:
        names, out, instructions = await _stdio_tools(
            _env(QUANTA_RESEARCH_URL=url, QUANTA_WALLET_RECEIPTS_DIR=tmp_path / "r"), errlog, call="quanta_start")
    finally:
        srv.shutdown()
    assert names == RESEARCH_TOOLS | FREE_TOOLS | LEGAL_TOOLS
    assert out["status"] == 200 and out["payment_choice"]["first_run"] is True
    assert instructions == RESEARCH_ONLY_INSTRUCTIONS
    log = errlog.read_text()
    assert "token" not in log.lower() and "QUANTA_A2A" not in log and "RUNBOT_A2A" not in log


async def test_research_only_boots_with_the_runbot_names(tmp_path):
    fake = FakeFreeResearch()
    url, srv = fake.serve()
    try:
        names, out, _ = await _stdio_tools(
            _env(RUNBOT_RESEARCH_URL=url, RUNBOT_WALLET_RECEIPTS_DIR=tmp_path / "r",
                 RUNBOT_PARTNER_DOC_URL="https://partner.example/credits"), tmp_path / "stderr.log",
            call="quanta_start")
    finally:
        srv.shutdown()
    assert names == RESEARCH_TOOLS | FREE_TOOLS | LEGAL_TOOLS
    assert out["payment_choice"]["options"][1]["doc_url"] == "https://partner.example/credits"


async def test_both_configured_is_unchanged(tmp_path, token_file):
    door = FakeDoor(level=2)
    url, srv = door.serve()
    errlog = tmp_path / "stderr.log"
    try:
        names, _, instructions = await _stdio_tools(
            _env(QUANTA_A2A_URL=url, QUANTA_A2A_TOKEN_FILE=token_file, QUANTA_RESEARCH_URL="https://research.example"),
            errlog)
    finally:
        srv.shutdown()
    assert names == ACCOUNT_TOOLS | RESEARCH_TOOLS | LEGAL_TOOLS
    assert instructions == INSTRUCTIONS
    assert TOKEN not in errlog.read_text()


def _refused(env: dict) -> subprocess.CompletedProcess:
    p = subprocess.run([sys.executable, "-m", "quanta_mcp.server"], env=env, capture_output=True, text=True,
                       timeout=60, stdin=subprocess.DEVNULL)
    assert p.returncode == 2
    return p


def test_neither_configured_is_refused_naming_both_options():
    p = _refused(_env())
    for name in ("RUNBOT_RESEARCH_URL", "RUNBOT_A2A_URL", "RUNBOT_A2A_TOKEN_FILE"):
        assert name in p.stderr


@pytest.mark.parametrize("extra", [{"QUANTA_A2A_URL": "https://q.example"},
                                   {"QUANTA_A2A_TOKEN_FILE": "/nonexistent/token"}])
def test_half_an_account_is_still_refused_even_with_research(extra):
    p = _refused(_env(QUANTA_RESEARCH_URL="https://research.example", **extra))
    assert "RUNBOT_A2A" in p.stderr


@pytest.mark.parametrize("env,want", [
    ({"RUNBOT_PARTNER_DOC_URL": "https://a.example/x"}, "https://a.example/x"),
    ({"QUANTA_PARTNER_DOC_URL": "https://b.example/x"}, "https://b.example/x"),
    ({"RUNBOT_PARTNER_DOC_URL": "https://a.example/x", "QUANTA_PARTNER_DOC_URL": "https://b.example/x"},
     "https://a.example/x"),
])
def test_partner_doc_runbot_name_and_quanta_fallback(env, want):
    assert partner_doc_url(env) == want


def test_a_bad_runbot_partner_doc_url_names_the_runbot_variable():
    with pytest.raises(ConfigError, match="RUNBOT_PARTNER_DOC_URL"):
        partner_doc_url({"RUNBOT_PARTNER_DOC_URL": "http://x.example"})


def test_research_door_reads_runbot_then_quanta(tmp_path):
    from quanta_mcp.research import ResearchDoor
    base = {"RUNBOT_WALLET_RECEIPTS_DIR": str(tmp_path / "r")}
    assert ResearchDoor.from_env(base) is None
    door = ResearchDoor.from_env({**base, "QUANTA_RESEARCH_URL": "https://old.example"})
    assert door.base_url == "https://old.example"
    door = ResearchDoor.from_env({**base, "QUANTA_RESEARCH_URL": "https://old.example",
                                  "RUNBOT_RESEARCH_URL": "https://new.example"})
    assert door.base_url == "https://new.example"
    assert door.receipts.dir == tmp_path / "r"


def test_receipts_dir_prefers_runbot_name_and_keeps_a_pre_1_0_dir(tmp_path):
    from quanta_mcp.receipts import default_dir
    assert default_dir({"QUANTA_WALLET_RECEIPTS_DIR": str(tmp_path / "q")}) == tmp_path / "q"
    assert default_dir({"QUANTA_WALLET_RECEIPTS_DIR": str(tmp_path / "q"),
                        "RUNBOT_WALLET_RECEIPTS_DIR": str(tmp_path / "n")}) == tmp_path / "n"
    xdg = {"XDG_DATA_HOME": str(tmp_path / "xdg")}
    assert default_dir(xdg) == tmp_path / "xdg" / "runbot-mcp" / "receipts"
    (tmp_path / "xdg" / "quanta-mcp" / "receipts").mkdir(parents=True)
    assert default_dir(xdg) == tmp_path / "xdg" / "quanta-mcp" / "receipts"


def test_a_bad_partner_doc_url_stops_the_start():
    p = _refused(_env(QUANTA_RESEARCH_URL="https://research.example", QUANTA_PARTNER_DOC_URL="http://x.example"))
    assert "QUANTA_PARTNER_DOC_URL" in p.stderr


# ------------------------------------------------------- the local wallet (#3423 G6)

SEPOLIA, MAINNET = "eip155:84532", "eip155:8453"


class FakeRailResearch(FakeFreeResearch):
    """``start`` that names its rail network, like the real service."""

    def __init__(self, network: str = SEPOLIA):
        super().__init__()
        self.network = network

    def answer(self, method, path, headers, body):
        status, out = super().answer(method, path, headers, body)
        if path == "/research/skills/start":
            out["payment"] = {"state": "open", "rail": {"network": self.network}, "wallet": "echo"}
        return status, out


def _key_door(tmp_path, fake, rpc_url=None) -> tuple[ResearchDoor, str]:
    from eth_account import Account
    acct = Account.create()
    p = tmp_path / "wallet.key"
    p.write_text(acct.key.hex().removeprefix("0x") + "\n")
    os.chmod(p, 0o600)
    door = _door(tmp_path, fake)
    door.wallet = Wallet(KeyStore(p), rpc_url=rpc_url)
    return door, acct.address


def _fake_rpc(monkeypatch, chain_id: int = 84532, balance: int = 20_000_000, fail: str | None = None) -> list:
    from quanta_mcp import wallet as wallet_mod
    calls: list = []

    def rpc(url, method, params):
        calls.append((method, params))
        if fail == method:
            raise wallet_mod.WalletError(f"RUNBOT_WALLET_RPC_URL did not answer {method} (ConnectError)")
        return hex(chain_id) if method == "eth_chainId" else hex(balance)

    monkeypatch.setattr(wallet_mod, "_rpc", rpc)
    return calls


async def test_start_without_a_key_says_no_wallet(tmp_path):
    fake = FakeRailResearch()
    out = await _door(tmp_path, fake).start()
    assert out["echo"] == {"wallet": "no_wallet"}
    assert out["local_wallet"]["state"] == "no_wallet" and out["local_wallet"]["address"] is None
    assert "no wallet key on this machine yet" in out["payment_choice"]["options"][0]["limitations"][3]


async def test_start_with_a_key_and_no_rpc_does_not_guess_the_balance(tmp_path):
    fake = FakeRailResearch()
    door, address = _key_door(tmp_path, fake)
    out = await door.start()
    local = out["local_wallet"]
    assert local["state"] == "key_configured" and local["address"] == address
    assert local["usdc_balance"] is None and "RUNBOT_WALLET_RPC_URL is not set" in local["balance_error"]
    assert out["echo"] == {}  # nothing claimed to the service: it says "unknown"
    line = out["payment_choice"]["options"][0]["limitations"][3]
    assert address in line and "balance not read" in line and "needs a funded wallet" not in line


@pytest.mark.parametrize("balance,state", [(20_000_000, "funded"), (0, "empty")])
async def test_start_reads_the_usdc_balance_through_the_rpc(tmp_path, monkeypatch, balance, state):
    calls = _fake_rpc(monkeypatch, balance=balance)
    fake = FakeRailResearch(SEPOLIA)
    door, address = _key_door(tmp_path, fake, rpc_url="https://rpc.example/SECRETPATH")
    out = await door.start()
    local = out["local_wallet"]
    assert local["state"] == state and local["network"] == SEPOLIA
    assert local["usdc_balance"] == f"{balance / 1e6:.6f}"
    assert out["echo"] == {"wallet": state}
    [(m1, _), (m2, [call, _])] = calls
    assert (m1, m2) == ("eth_chainId", "eth_call")
    assert call["to"] == "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
    assert call["data"] == "0x70a08231" + address[2:].lower().rjust(64, "0")
    assert "SECRETPATH" not in json.dumps(out)  # the RPC URL (and any key in it) never leaves


async def test_an_rpc_failure_is_said_never_guessed(tmp_path, monkeypatch):
    _fake_rpc(monkeypatch, fail="eth_call")
    fake = FakeRailResearch()
    door, _ = _key_door(tmp_path, fake, rpc_url="https://rpc.example")
    out = await door.start()
    local = out["local_wallet"]
    assert local["state"] == "key_configured" and local["usdc_balance"] is None
    assert local["balance_error"].startswith("the balance could not be read: ") and "eth_call" in local["balance_error"]
    assert out["echo"] == {}


async def test_a_balance_read_on_another_network_is_not_counted(tmp_path, monkeypatch):
    _fake_rpc(monkeypatch, chain_id=8453)
    fake = FakeRailResearch(SEPOLIA)
    door, _ = _key_door(tmp_path, fake, rpc_url="https://rpc.example")
    out = await door.start()
    local = out["local_wallet"]
    assert local["state"] == "key_configured" and MAINNET in local["balance_error"]
    assert SEPOLIA in local["balance_error"]
    assert out["echo"] == {}
    assert [r[3].get("input") for r in fake.requests] == [{"wallet": "funded"}, {}]


async def test_the_wallet_the_user_named_wins(tmp_path):
    fake = FakeRailResearch()
    out = await _door(tmp_path, fake).start("partner_credits")
    assert out["echo"] == {"wallet": "partner_credits"} and out["local_wallet"]["state"] == "no_wallet"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
async def test_an_unreadable_key_is_said(tmp_path):
    fake = FakeRailResearch()
    door, _ = _key_door(tmp_path, fake)
    os.chmod(door.wallet.keys.key_file, 0o644)
    out = await door.start()
    assert out["local_wallet"]["state"] == "key_unreadable" and "chmod 600" in out["local_wallet"]["error"]
    assert out["echo"] == {}
