"""1.0.5: the key-backup line after ``set-key --generate`` (never the key), the
``fund_with`` line of ``local_wallet`` (USDC on Base only, no ETH), the
``explorer_url`` of a settled payment, and the plain wording when the service
has not opened ``expert.ask``."""

from __future__ import annotations

import json
import os

import httpx
import pytest
from eth_account import Account
from fake_research import JOB_ID, TX, FakeResearch, settled_view
from quanta_mcp import wallet
from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import EXPERT_NOT_WIRED_TEXT, ResearchDoor, explorer_url, funding_line
from quanta_mcp.wallet import BASE_MAINNET, KeyStore, Wallet

MAINNET_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("RUNBOT_", "QUANTA_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("RUNBOT_WALLET_RECEIPTS_DIR", str(tmp_path / "receipts"))
    return monkeypatch


def _door(tmp_path, transport, *, key_file=None, limits_env=None) -> ResearchDoor:
    receipts = ReceiptStore(tmp_path / "receipts")
    budget = Budget(Limits.from_env(limits_env or {}), receipts.spent_since)
    return ResearchDoor("https://research.example", Wallet(KeyStore(key_file or tmp_path / "wallet.key")), budget,
                        receipts, transport=transport)


def _key_file(tmp_path):
    acct = Account.create()
    p = tmp_path / "wallet.key"
    p.write_text(acct.key.hex().removeprefix("0x") + "\n")
    os.chmod(p, 0o600)
    return p, acct


# ------------------------------------------------------------------ row 5: back up the key
def test_generate_prints_a_backup_line_and_never_the_key(env, tmp_path, capsys):
    key_path = tmp_path / "new.key"
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    env.setattr("builtins.input", lambda prompt: "agree")  # #3389 A3: the legal notice is acknowledged
    assert wallet.main(["set-key", "--generate"]) == 0
    out = capsys.readouterr().out
    stored, acked, backup = out.splitlines()[-3:]
    assert stored.startswith("stored in file ") and acked.startswith("legal notice ")
    assert backup.startswith("BACK UP THIS KEY NOW: ") and str(key_path) in backup
    assert "Losing the key loses the funds" in backup
    key = key_path.read_text().strip().removeprefix("0x")
    assert key not in out and key.lower() not in out.lower()


def test_the_keychain_backup_line_names_the_entry_not_the_key():
    line = wallet.backup_line(KeyStore(keyring_module=object()))
    assert "OS keychain (service runbot-mcp, account x402-wallet" in line and "Keychain Access" in line
    assert "no export" in line and "Losing the key loses the funds" in line


def test_an_imported_key_gets_no_backup_line(env, tmp_path, capsys, monkeypatch):
    key_path = tmp_path / "imported.key"
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    monkeypatch.setattr(wallet.getpass, "getpass", lambda prompt: Account.create().key.hex())
    monkeypatch.setattr("builtins.input", lambda prompt: "agree")
    assert wallet.main(["set-key"]) == 0
    assert "BACK UP" not in capsys.readouterr().out


# ------------------------------------------------------------------ row 6: what to send
def test_fund_with_says_usdc_on_base_only_no_eth_and_the_address(tmp_path):
    key_path, acct = _key_file(tmp_path)
    local = _door(tmp_path, FakeResearch().transport(), key_file=key_path).local_wallet()
    assert local["fund_with"] == (f"USDC on Base only (contract {MAINNET_USDC}), no ETH needed; "
                                  f"send it to {acct.address}")
    assert BASE_MAINNET.asset == MAINNET_USDC


def test_fund_with_without_a_key_says_create_it_first(tmp_path):
    local = _door(tmp_path, FakeResearch().transport()).local_wallet()
    assert local["state"] == "no_wallet"
    assert local["fund_with"].startswith("USDC on Base only") and "runbot-mcp-wallet set-key" in local["fund_with"]


def test_fund_with_on_testnet_only_names_base_sepolia(tmp_path):
    key_path, _ = _key_file(tmp_path)
    door = _door(tmp_path, FakeResearch().transport(), key_file=key_path,
                 limits_env={"RUNBOT_WALLET_TESTNET_ONLY": "true"})
    line = door.local_wallet()["fund_with"]
    assert line.startswith("test USDC on Base Sepolia only") and MAINNET_USDC not in line


# ------------------------------------------------------------------ row 9: explorer_url
@pytest.mark.parametrize("network,url", [
    ("eip155:8453", "https://basescan.org/tx/" + TX),
    ("eip155:84532", "https://sepolia.basescan.org/tx/" + TX),
])
def test_explorer_url_by_network(network, url):
    assert explorer_url(network, TX) == url


@pytest.mark.parametrize("network,tx", [
    ("eip155:8453", None), ("eip155:8453", ""), ("eip155:8453", "0xnothex"), ("eip155:1", TX), (None, TX),
])
def test_no_explorer_url_without_a_real_tx_on_a_known_network(network, tx):
    assert explorer_url(network, tx) is None


async def test_a_settled_job_answer_and_its_receipt_carry_the_explorer_url(tmp_path):
    key_path, _ = _key_file(tmp_path)
    fake = FakeResearch()
    door = _door(tmp_path, fake.transport(), key_file=key_path, limits_env={"RUNBOT_WALLET_TESTNET_ONLY": "true"})
    paid = await door.call("backtest.run", {"strategy": {"x": 1}})
    assert paid["status"] == 202 and "explorer_url" not in paid["receipt"]  # authorised: no tx yet
    job = await door.job(JOB_ID)
    assert job["receipt"]["state"] == "settled"
    assert job["explorer_url"] == job["receipt"]["explorer_url"] == "https://sepolia.basescan.org/tx/" + TX


async def test_a_job_without_a_tx_has_no_explorer_url(tmp_path):
    key_path, _ = _key_file(tmp_path)
    view = settled_view()
    view["payment"]["receipt"].pop("transaction")
    fake = FakeResearch(job_view=view)
    door = _door(tmp_path, fake.transport(), key_file=key_path)
    await door.call("backtest.run", {})
    job = await door.job(JOB_ID)
    assert job["receipt"]["state"] == "settled" and job["receipt"]["transaction"] is None
    assert "explorer_url" not in job and "explorer_url" not in job["receipt"]


def test_the_receipts_command_shows_the_explorer_url(env, tmp_path, capsys):
    store = ReceiptStore(tmp_path / "receipts")
    r = store.create(tool="backtest.run", resource="/research/skills/backtest.run", scheme="exact",
                     network="eip155:8453", asset=MAINNET_USDC, pay_to="0x" + "1" * 40, amount_atomic=20_000,
                     valid_before=2_000_000_000)
    store.update(r, state="settled", transaction=TX, amount_settled_atomic="20000")
    store.create(tool="backtest.run", resource="/research/skills/backtest.run", scheme="exact",
                 network="eip155:8453", asset=MAINNET_USDC, pay_to="0x" + "1" * 40, amount_atomic=20_000,
                 valid_before=2_000_000_000)
    assert wallet.main(["receipts"]) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert sorted(line.get("explorer_url") or "" for line in lines) == ["", "https://basescan.org/tx/" + TX]


# ------------------------------------------------------------------ row 14: expert not open
async def test_expert_not_wired_reads_as_not_open_yet(tmp_path):
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-payment") is None
        return httpx.Response(503, json={"code": "research_expert_not_wired",
                                         "message": "no shared brain (or no upto facilitator) is wired"})

    door = _door(tmp_path, httpx.MockTransport(handle))
    for quote_only in (False, True):
        out = await door.call("expert.ask", {"question": "q", "tier": "eco"}, quote_only=quote_only)
        assert out["status"] == 503 and out["code"] == "research_expert_not_wired"
        assert out["message"] == EXPERT_NOT_WIRED_TEXT
        assert out["message"].startswith("expert.ask is not open yet on this service")
        assert "brain" not in json.dumps(out)


def test_funding_line_is_pure():
    assert funding_line(True, None).endswith("create the key first (runbot-mcp-wallet set-key)")


def test_bot_trades_description_names_the_feed_gaps():
    from quanta_mcp.server import BOT_TRADES_DESCRIPTION
    assert "/partner/feed-gaps" in BOT_TRADES_DESCRIPTION and "lag|reinit|down" in BOT_TRADES_DESCRIPTION
