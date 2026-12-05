"""The ``runbot-mcp-wallet`` CLI (#3423 M3, M4, M5): an empty receipt list
says so, a cp1252 console never crashes nor shows garbage, and ``status``
reads the same settings as ``quanta_wallet_status`` and says where they came from."""

from __future__ import annotations

import io
import json
import os
import sys

import pytest
from eth_account import Account
from quanta_mcp import wallet
from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import KeyStore, Wallet


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("RUNBOT_", "QUANTA_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("RUNBOT_WALLET_RECEIPTS_DIR", str(tmp_path / "receipts"))
    return monkeypatch


@pytest.fixture
def key_file(tmp_path, env):
    acct = Account.create()
    p = tmp_path / "wallet.key"
    p.write_text(acct.key.hex().removeprefix("0x") + "\n")
    os.chmod(p, 0o600)
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(p))
    return acct


def _cp1252_console(monkeypatch) -> io.BytesIO:
    """A Windows console without PYTHONIOENCODING=utf-8: cp1252, strict."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict"))
    return raw


def test_receipts_with_no_receipt_says_so(env, capsys, tmp_path):
    assert wallet.main(["receipts"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("no receipts yet in ") and str(tmp_path / "receipts") in out


def test_receipts_lists_one_line_per_receipt(env, capsys, tmp_path):
    ReceiptStore(tmp_path / "receipts").create(
        tool="backtest.run", resource="/research/skills/backtest.run", scheme="exact", network="eip155:84532",
        asset="0x" + "0" * 40, pay_to="0x" + "1" * 40, amount_atomic=20_000, valid_before=2_000_000_000)
    assert wallet.main(["receipts"]) == 0
    [line] = capsys.readouterr().out.splitlines()
    assert json.loads(line)["amount_signed_usd"] == "0.020000"


def test_the_short_address_is_ascii_on_a_cp1252_console(key_file, env):
    raw = _cp1252_console(env)
    assert wallet.main(["address"]) == 0
    sys.stdout.flush()
    text = raw.getvalue().decode("ascii")  # ASCII only: no ellipsis character
    assert text.strip() == key_file.address[:6] + "..." + key_file.address[-4:]


def test_a_cp1252_console_never_crashes_on_a_path_it_cannot_encode(env, tmp_path):
    env.setenv("RUNBOT_WALLET_RECEIPTS_DIR", str(tmp_path / "Жreceipts"))  # not in cp1252
    raw = _cp1252_console(env)
    assert wallet.main(["receipts"]) == 0
    sys.stdout.flush()
    assert b"no receipts yet in " in raw.getvalue() and b"?receipts" in raw.getvalue()


@pytest.mark.parametrize("settings,allowed,source", [
    ({}, True, "default (no RUNBOT_WALLET_TESTNET_ONLY set)"),
    ({"RUNBOT_WALLET_TESTNET_ONLY": "true"}, False, "RUNBOT_WALLET_TESTNET_ONLY=true"),
    ({"RUNBOT_WALLET_TESTNET_ONLY": "false"}, True, "RUNBOT_WALLET_TESTNET_ONLY=false"),
    ({"QUANTA_WALLET_ALLOW_MAINNET": "false"}, False, "QUANTA_WALLET_ALLOW_MAINNET=false"),
])
def test_status_says_where_mainnet_allowed_comes_from_and_matches_the_server(env, capsys, tmp_path, settings,
                                                                             allowed, source):
    for k, v in settings.items():
        env.setenv(k, v)
    assert wallet.main(["status"]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli["mainnet_allowed"] is allowed and cli["mainnet_allowed_from"] == source
    assert "this shell's environment" in cli["settings_read_from"]
    assert "registration" in cli["settings_read_from"]
    # The MCP tool, built from the SAME environment, answers the same values.
    receipts = ReceiptStore(tmp_path / "receipts")
    door = ResearchDoor("https://research.example", Wallet(KeyStore(tmp_path / "k")),
                        Budget(Limits.from_env(), receipts.spent_since), receipts)
    mcp = door.status()
    for k in ("mainnet_allowed", "mainnet_allowed_from", "networks", "per_call_usd", "per_day_usd", "limits_set"):
        assert cli[k] == mcp[k], k
    assert "MCP server" in mcp["settings_read_from"]
