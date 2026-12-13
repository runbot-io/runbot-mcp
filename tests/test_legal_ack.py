"""#3389 A3: the research door's LOCAL acknowledgement of the legal notice.

``runbot-mcp-wallet set-key`` (and ``ack``) print the notice and need the typed
word; the ``{version, at}`` record sits beside the key. A paid research call
without an acknowledgement of the notice in force is refused locally, carrying
the notice, before any limit, receipt or signature. Free calls never ask. A
reminder, not a control (README): these tests pin the reminder, nothing more.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from eth_account import Account
from fake_research import JOB_ID, FakeResearch
from quanta_mcp import legal, wallet
from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import ACK_FILE_SUFFIX, KeyStore, Wallet, WalletError

POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits: Windows reports 0o666 (quanta_mcp.files)")


@pytest.fixture(autouse=True)
def _ack_enforced(monkeypatch):
    """conftest assumes an acknowledged user everywhere else: not here."""
    monkeypatch.setattr(ResearchDoor, "require_legal_ack", True)


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("RUNBOT_", "QUANTA_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("RUNBOT_WALLET_RECEIPTS_DIR", str(tmp_path / "receipts"))
    return monkeypatch


@pytest.fixture
def acct():
    return Account.create()


@pytest.fixture
def key_file(tmp_path, acct) -> Path:
    p = tmp_path / "wallet.key"
    p.write_text(acct.key.hex().removeprefix("0x") + "\n")
    os.chmod(p, 0o600)
    return p


class SignSpy:
    """Wraps the real signer and counts its calls."""

    def __init__(self, monkeypatch):
        self.calls = 0
        real = Wallet.sign

        def spy(wallet_self, *a, **k):
            self.calls += 1
            return real(wallet_self, *a, **k)

        monkeypatch.setattr(Wallet, "sign", spy)


def _door(tmp_path, key_file, fake) -> ResearchDoor:
    receipts = ReceiptStore(tmp_path / "receipts")
    limits = Limits.from_env({"RUNBOT_WALLET_LIMIT_PER_CALL_USD": "1.00"})
    return ResearchDoor("https://research.example", Wallet(KeyStore(key_file)), Budget(limits, receipts.spent_since),
                        receipts, transport=fake.transport())


def _receipts(tmp_path) -> list:
    d = tmp_path / "receipts"
    return sorted(d.glob("*.json")) if d.exists() else []


def _ack_path(key_file: Path) -> Path:
    return key_file.with_name(key_file.name + ACK_FILE_SUFFIX)


# ------------------------------------------------------------- the paid call

async def test_a_paid_call_without_ack_is_refused_locally_with_the_notice_and_nothing_signed(
        tmp_path, key_file, monkeypatch):
    spy, fake = SignSpy(monkeypatch), FakeResearch()
    out = await _door(tmp_path, key_file, fake).call("backtest.run", {"strategy": {"x": 1}})
    assert out["error"] == "legal_ack_required" and out["status"] == 402 and out["signed"] is False
    assert out["notice"]["version"] == legal.NOTICE_VERSION and out["notice"]["text"] == legal.notice_full("en")
    assert out["ack_command"] == "runbot-mcp-wallet ack" and "runbot-mcp-wallet ack" in out["message"]
    assert "Nothing was signed and nothing was paid." in out["message"]
    assert out["acknowledged_version"] is None and out["quote"] == {"price_usd": "0.25"}
    assert spy.calls == 0 and fake.payments == [] and _receipts(tmp_path) == []
    assert not any("x-payment" in r.headers for r in fake.requests)


async def test_a_stale_ack_is_refused_the_same_way(tmp_path, key_file, monkeypatch):
    KeyStore(key_file).store_ack({"version": "mcp-legal-2020-01-01-old", "at": "2020-01-01T00:00:00Z"})
    spy, fake = SignSpy(monkeypatch), FakeResearch()
    out = await _door(tmp_path, key_file, fake).call("backtest.run", {})
    assert out["error"] == "legal_ack_required" and out["acknowledged_version"] == "mcp-legal-2020-01-01-old"
    assert legal.NOTICE_VERSION in out["message"]
    assert spy.calls == 0 and fake.payments == [] and _receipts(tmp_path) == []


async def test_a_garbled_ack_file_counts_as_no_ack(tmp_path, key_file, monkeypatch):
    _ack_path(key_file).write_text("not json")
    spy = SignSpy(monkeypatch)
    out = await _door(tmp_path, key_file, FakeResearch()).call("backtest.run", {})
    assert out["error"] == "legal_ack_required" and spy.calls == 0


async def test_a_paid_job_pay_without_ack_is_refused_too(tmp_path, key_file, monkeypatch):
    spy, fake = SignSpy(monkeypatch), FakeResearch()
    out = await _door(tmp_path, key_file, fake).pay(JOB_ID)
    assert out["error"] == "legal_ack_required" and spy.calls == 0 and fake.payments == []


async def test_a_current_ack_lets_the_paid_call_sign(tmp_path, key_file, acct, monkeypatch):
    KeyStore(key_file).store_ack(legal.ack_record("2026-12-12T00:00:00Z"))
    spy, fake = SignSpy(monkeypatch), FakeResearch()
    out = await _door(tmp_path, key_file, fake).call("backtest.run", {})
    assert out["status"] == 202 and out["job_id"] == JOB_ID
    assert spy.calls == 1 and fake.signers == [acct.address]


async def test_an_unreadable_keychain_ack_is_a_refusal_naming_why(tmp_path, monkeypatch):
    class BrokenKeyring:
        def get_password(self, service, user):
            raise RuntimeError("locked")

    spy = SignSpy(monkeypatch)
    receipts = ReceiptStore(tmp_path / "receipts")
    door = ResearchDoor("https://research.example", Wallet(KeyStore(keyring_module=BrokenKeyring())),
                        Budget(Limits.from_env({}), receipts.spent_since), receipts,
                        transport=FakeResearch().transport())
    out = await door.call("backtest.run", {})
    assert out["error"] == "legal_ack_required" and "cannot be read (WalletError" not in out["message"]
    assert "the OS keychain cannot be read (RuntimeError)" in out["message"] and spy.calls == 0


# ------------------------------------------------------------- free calls

async def test_free_calls_and_quotes_never_ask_for_the_ack(tmp_path, key_file, monkeypatch):
    spy, fake = SignSpy(monkeypatch), FakeResearch()
    door = _door(tmp_path, key_file, fake)
    free = await door.call("strategy.validate", {"document": "{}"})
    assert free["status"] == 200 and "error" not in free
    quote = await door.call("backtest.run", {}, quote_only=True)
    assert quote["quote_only"] is True and quote["would_sign"] is True and "error" not in quote
    assert spy.calls == 0 and fake.payments == [] and _receipts(tmp_path) == []


# ------------------------------------------------------------- the CLI

def test_set_key_prints_the_notice_and_stores_nothing_without_the_word(env, tmp_path, capsys):
    key_path = tmp_path / "new.key"
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    prompts: list[str] = []
    env.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "yes")
    assert wallet.main(["set-key", "--generate"]) == 2
    captured = capsys.readouterr()
    assert legal.NOTICE_VERSION in captured.out and legal.notice_full("en") in captured.out
    assert prompts == [legal.ACK_PROMPT] and '"agree"' in prompts[0]
    assert "nothing was stored" in captured.err
    assert not key_path.exists() and not _ack_path(key_path).exists()


def test_no_terminal_input_is_not_a_confirmation(env, tmp_path):
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(tmp_path / "k.key"))

    def eof(prompt):
        raise EOFError

    env.setattr("builtins.input", eof)
    assert wallet.main(["ack"]) == 2
    assert not _ack_path(tmp_path / "k.key").exists()


@POSIX_ONLY
def test_set_key_with_the_word_stores_the_key_and_the_ack_beside_it(env, tmp_path, capsys):
    key_path = tmp_path / "new.key"
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    env.setattr("builtins.input", lambda prompt: "  AGREE ")
    assert wallet.main(["set-key", "--generate"]) == 0
    out = capsys.readouterr().out
    ack_path = _ack_path(key_path)
    record = json.loads(ack_path.read_text())
    assert set(record) == {"version", "at"} and record["version"] == legal.NOTICE_VERSION
    assert record["at"].endswith("Z")
    assert oct(ack_path.stat().st_mode & 0o777) == "0o600"
    assert f"legal notice {legal.NOTICE_VERSION} acknowledged (stored in file {ack_path})" in out
    key = key_path.read_text().strip().removeprefix("0x")
    assert key not in out and key not in ack_path.read_text()


def test_ack_alone_for_a_hand_written_key_file(env, key_file, capsys):
    """A key file the user wrote themselves (RUNBOT_WALLET_KEY_FILE, no set-key):
    ``ack`` records the acknowledgement and leaves the key untouched."""
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_file))
    before = key_file.read_text()
    env.setattr("builtins.input", lambda prompt: "agree")
    assert wallet.main(["ack"]) == 0
    assert key_file.read_text() == before
    assert legal.ack_is_current(KeyStore(key_file).load_ack())
    out = capsys.readouterr().out
    assert legal.notice_full("en") in out and out.rstrip().endswith(f"(stored in file {_ack_path(key_file)})")


def test_status_shows_whether_the_notice_in_force_is_acknowledged(env, key_file, capsys):
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_file))
    assert wallet.main(["status"]) == 0
    view = json.loads(capsys.readouterr().out)["legal_ack"]
    assert view["current"] is False and view["notice_version"] == legal.NOTICE_VERSION
    KeyStore(key_file).store_ack(legal.ack_record("2026-12-12T00:00:00Z"))
    assert wallet.main(["status"]) == 0
    view = json.loads(capsys.readouterr().out)["legal_ack"]
    assert view["current"] is True and view["acknowledged_version"] == legal.NOTICE_VERSION
    assert view["at"] == "2026-12-12T00:00:00Z"


def test_the_keychain_keeps_the_ack_beside_the_key_under_its_own_entry():
    class FakeKeyring:
        def __init__(self):
            self.items: dict = {}

        def get_password(self, service, user):
            return self.items.get((service, user))

        def set_password(self, service, user, value):
            self.items[(service, user)] = value

    kr = FakeKeyring()
    keys = KeyStore(keyring_module=kr)
    assert keys.load_ack() is None
    keys.store_ack(legal.ack_record("2026-12-12T00:00:00Z"))
    assert list(kr.items) == [("runbot-mcp", "x402-wallet-legal-ack")]
    assert legal.ack_is_current(keys.load_ack())
    assert "x402-wallet-legal-ack" in keys.ack_where()


def test_an_unwritable_keychain_ack_is_an_explicit_error():
    class NoKeyring:
        def get_password(self, service, user):
            raise RuntimeError("no backend")

        set_password = get_password

    with pytest.raises(WalletError, match="cannot be written"):
        KeyStore(keyring_module=NoKeyring()).store_ack(legal.ack_record("2026-12-12T00:00:00Z"))


def test_the_confirmation_word():
    assert legal.ack_confirmed("agree") and legal.ack_confirmed(" Agree\n")
    assert not legal.ack_confirmed("yes") and not legal.ack_confirmed("") and not legal.ack_confirmed(None)
