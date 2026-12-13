"""#3694 — research MCP audit lot P1 (2026-12-13): payment safety and the wallet.

One section per finding of the audit:
B1 (set-key replaced a funded key silently), M1 (optional max_usd, no default
ceiling), m4 (first-run order), m5 (the confirmation word needs a terminal),
m6 (the session limit follows the receipts), m7 (a damaged receipt never hides
an answer), m8 (a silent RPC is named), m9 (the two validities explained), n4
(not_sent is not a first payment), n8 (upto is off). Everything runs in process
against :mod:`fake_research`; nothing touches a chain or a real key file.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import httpx
import pytest
from eth_account import Account
from fake_research import JOB_ID, FakeResearch, failed_view, requirement
from mcp_compat import Client
from quanta_mcp import legal, wallet
from quanta_mcp.limits import ATOMIC_PER_USD, Budget, Limits
from quanta_mcp.receipts import ReceiptError, ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import KeyStore, PaymentRefused, Wallet, WalletError, check_requirement

#: Saved at import, before conftest's autouse fixture replaces it for the other CLI tests.
_REAL_STDIN_IS_TERMINAL = wallet._stdin_is_terminal
NOW = 1_795_700_000.0


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


class NoSign:
    """A wallet that fails the test if anything is signed."""
    keys = KeyStore(Path("/nonexistent"))
    rpc_url = None

    def sign(self, *a, **k):
        raise AssertionError("a signature was produced")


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


def _door(tmp_path, key_file, fake, env=None, clock=None, rpc_url=None) -> ResearchDoor:
    clock = clock or Clock()
    receipts = ReceiptStore(tmp_path / "receipts", clock=clock)
    budget = Budget(Limits.from_env(env or {}), receipts.spent_since, clock=clock)
    return ResearchDoor("https://research.example", Wallet(KeyStore(key_file), rpc_url=rpc_url), budget, receipts,
                        transport=fake.transport())


def _receipts(tmp_path) -> list[dict]:
    d = tmp_path / "receipts"
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []


# ============================================================ B1: set-key never replaces silently

def test_b1_set_key_refuses_to_replace_a_stored_key_and_prints_its_address(env, tmp_path, capsys):
    key_path = tmp_path / "new.key"
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    env.setattr("builtins.input", lambda prompt: "agree")
    assert wallet.main(["set-key", "--generate"]) == 0
    first_key = key_path.read_text()
    first_address = Wallet(KeyStore(key_path)).address()
    capsys.readouterr()
    prompts: list[str] = []
    env.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "agree")
    assert wallet.main(["set-key", "--generate"]) == 2
    captured = capsys.readouterr()
    assert key_path.read_text() == first_key  # the funded key is still there
    assert first_address in captured.err and "--replace" in captured.err and "Nothing was changed" in captured.err
    assert prompts == [] and legal.notice_full("en") not in captured.out  # refused before the notice
    assert first_key.strip() not in captured.out + captured.err


def test_b1_an_imported_key_is_refused_the_same_way(env, key_file, acct, capsys, monkeypatch):
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_file))
    monkeypatch.setattr(wallet.getpass, "getpass", lambda prompt: Account.create().key.hex())
    env.setattr("builtins.input", lambda prompt: "agree")
    before = key_file.read_text()
    assert wallet.main(["set-key"]) == 2
    assert key_file.read_text() == before and acct.address in capsys.readouterr().err


def test_b1_replace_replaces_and_names_the_old_address(env, key_file, acct, capsys):
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_file))
    env.setattr("builtins.input", lambda prompt: "agree")
    assert wallet.main(["set-key", "--generate", "--replace"]) == 0
    out = capsys.readouterr().out
    assert f"replacing the stored key (address {acct.address})" in out
    assert Wallet(KeyStore(key_file)).address() != acct.address
    assert "BACK UP THIS KEY NOW" in out


def test_b1_an_unreadable_stored_key_is_not_replaced_without_replace(env, tmp_path, capsys):
    key_path = tmp_path / "garbled.key"
    key_path.write_text("not a key\n")
    os.chmod(key_path, 0o600)
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    env.setattr("builtins.input", lambda prompt: "agree")
    assert wallet.main(["set-key", "--generate"]) == 2
    assert key_path.read_text() == "not a key\n" and "cannot be read" in capsys.readouterr().err


def test_b1_the_keychain_key_is_protected_too(env, acct, capsys, monkeypatch):
    class FakeKeyring:
        def __init__(self):
            self.items = {("runbot-mcp", "x402-wallet"): acct.key.hex()}

        def get_password(self, service, user):
            return self.items.get((service, user))

        def set_password(self, service, user, value):
            self.items[(service, user)] = value

    kr = FakeKeyring()
    monkeypatch.setattr(KeyStore, "from_env", classmethod(lambda cls, env=None: cls(keyring_module=kr)))
    env.setattr("builtins.input", lambda prompt: "agree")
    assert wallet.main(["set-key", "--generate"]) == 2
    assert kr.items[("runbot-mcp", "x402-wallet")] == acct.key.hex() and acct.address in capsys.readouterr().err


# ============================================================ M1: optional max_usd, no default ceiling

async def test_m1_a_price_above_max_usd_is_refused_before_anything_is_signed(tmp_path):
    fake = FakeResearch([requirement(amount=300_000)])  # the quote said 0.25; the service now asks 0.30
    door = _door(tmp_path, None, fake)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {}, max_usd="0.25")
    assert out["error"] == "above_max_usd" and out["signed"] is False and out["status"] == 402
    assert out["price_usd"] == "0.300000" and out["max_usd"] == "0.250000"
    assert "Nothing was signed and nothing was paid." in out["message"]
    assert fake.payments == [] and _receipts(tmp_path) == []


async def test_m1_the_quoted_price_passed_as_max_usd_pays(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    quote = await door.call("backtest.run", {}, quote_only=True)
    out = await door.call("backtest.run", {}, max_usd=quote["would_pay"]["max_usd_to_pass"])
    assert out["status"] == 202 and len(fake.payments) == 1
    out = await door.call("backtest.run", {}, max_usd=0.25)  # a JSON number works too
    assert out["status"] == 202 and len(fake.payments) == 2


async def test_m1_quote_only_says_a_max_usd_would_refuse(tmp_path):
    door = _door(tmp_path, None, FakeResearch())
    door.wallet = NoSign()
    out = await door.call("backtest.run", {}, quote_only=True, max_usd="0.10")
    assert out["would_sign"] is False and out["refusal"]["error"] == "above_max_usd"


async def test_m1_pay_takes_max_usd_too(tmp_path):
    fake = FakeResearch()
    door = _door(tmp_path, None, fake)
    door.wallet = NoSign()
    out = await door.pay(JOB_ID, max_usd="0.01")
    assert out["error"] == "above_max_usd" and fake.payments == []


@pytest.mark.parametrize("bad", ["abc", "-1", "0", 0, "NaN", "Infinity", True, "0.0000001", [1]])
async def test_m1_an_unreadable_max_usd_signs_nothing(tmp_path, bad):
    fake = FakeResearch()
    door = _door(tmp_path, None, fake)
    door.wallet = NoSign()
    for out in (await door.call("backtest.run", {}, max_usd=bad), await door.pay(JOB_ID, max_usd=bad)):
        assert out["error"] == "invalid_max_usd" and out["signed"] is False
    assert fake.requests == [] and _receipts(tmp_path) == []


async def test_m1_without_max_usd_there_is_still_no_default_ceiling(tmp_path, key_file):
    """Operator decision (Pierre 2026-12-08): no default limit. max_usd is opt-in."""
    fake = FakeResearch([requirement(amount=250 * ATOMIC_PER_USD)])
    out = await _door(tmp_path, key_file, fake).call("backtest.run", {})
    assert out["status"] == 202 and len(fake.payments) == 1


async def test_m1_the_tools_take_an_optional_max_usd(tmp_path, key_file):
    from quanta_mcp.server import MCPServer
    server = MCPServer("t")
    _door(tmp_path, key_file, FakeResearch()).register(server)
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    for name in ("quanta_research_call", "quanta_research_pay"):
        schema = tools[name].input_schema
        assert "max_usd" in schema["properties"] and "max_usd" not in schema.get("required", []), name
    assert "max_usd" in tools["quanta_research_call"].description
    assert "no default ceiling" in tools["quanta_research_call"].description


# ============================================================ m4: first-run order

async def test_m4_the_ack_refusal_names_a_missing_wallet_and_set_key(tmp_path, monkeypatch):
    monkeypatch.setattr(ResearchDoor, "require_legal_ack", True)
    fake = FakeResearch()
    door = _door(tmp_path, tmp_path / "absent.key", fake)
    out = await door.call("backtest.run", {})
    assert out["error"] == "legal_ack_required" and out["wallet_key"] == "missing"
    assert out["setup_command"] == "runbot-mcp-wallet set-key" and "set-key" in out["message"]
    assert "Nothing was signed and nothing was paid." in out["message"] and fake.payments == []


async def test_m4_with_a_key_the_ack_refusal_is_unchanged(tmp_path, key_file, monkeypatch):
    monkeypatch.setattr(ResearchDoor, "require_legal_ack", True)
    out = await _door(tmp_path, key_file, FakeResearch()).call("backtest.run", {})
    assert out["error"] == "legal_ack_required" and "wallet_key" not in out


def test_m4_set_key_tests_the_key_store_before_the_notice(env, capsys, monkeypatch):
    def no_keychain(self):
        raise WalletError("the keyring backend keyring.backends.fail.Keyring is not an OS keychain")

    monkeypatch.setattr(KeyStore, "_kr", no_keychain)
    prompts: list[str] = []
    env.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "agree")
    assert wallet.main(["set-key", "--generate"]) == 2
    captured = capsys.readouterr()
    assert prompts == [] and legal.notice_full("en") not in captured.out
    assert "not an OS keychain" in captured.err


def test_m4_ack_tests_the_store_before_the_notice(env, capsys, monkeypatch):
    def no_keychain(self):
        raise WalletError("the keyring library is not installed")

    monkeypatch.setattr(KeyStore, "_kr", no_keychain)
    prompts: list[str] = []
    env.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "agree")
    assert wallet.main(["ack"]) == 2
    assert prompts == [] and "not installed" in capsys.readouterr().err


# ============================================================ m5: a terminal, never a pipe

@pytest.mark.parametrize("cmd", [["ack"], ["set-key", "--generate"]])
def test_m5_a_piped_confirmation_word_is_refused(env, tmp_path, capsys, monkeypatch, cmd):
    key_path = tmp_path / "k.key"
    env.setenv("RUNBOT_WALLET_KEY_FILE", str(key_path))
    monkeypatch.setattr(wallet, "_stdin_is_terminal", _REAL_STDIN_IS_TERMINAL)
    monkeypatch.setattr(sys, "stdin", io.StringIO("agree\n"))  # echo agree | runbot-mcp-wallet ack
    assert wallet.main(cmd) == 2
    assert "in a terminal" in capsys.readouterr().err
    assert not key_path.exists() and not key_path.with_name(key_path.name + wallet.ACK_FILE_SUFFIX).exists()


def test_m5_no_stdin_at_all_is_not_a_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)
    assert _REAL_STDIN_IS_TERMINAL() is False


def test_m5_a_tty_is_a_terminal(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    assert _REAL_STDIN_IS_TERMINAL() is True


# ============================================================ m6: the session limit follows the receipts

async def test_m6_a_refused_payment_stops_counting_against_the_session_at_expiry(tmp_path, key_file):
    clock = Clock()
    fake = FakeResearch(verdict=403)
    door = _door(tmp_path, key_file, fake, env={"RUNBOT_WALLET_LIMIT_PER_SESSION_USD": "0.30"}, clock=clock)
    out = await door.call("backtest.run", {})
    assert out["receipt"]["state"] == "refused"
    # Until it expires the refused authorisation could still move funds: it counts, like the day limit.
    assert (await door.call("backtest.run", {}))["error"] == "limit_exceeded"
    [receipt] = _receipts(tmp_path)
    clock.t = receipt["valid_before"] + 1
    assert door.budget.session_atomic == 0
    fake.verdict = 202
    assert (await door.call("backtest.run", {}))["status"] == 202  # before #3694: limit_exceeded until restart


async def test_m6_a_not_charged_job_stops_counting_at_expiry(tmp_path, key_file):
    clock = Clock()
    fake = FakeResearch(job_view=failed_view())
    door = _door(tmp_path, key_file, fake, env={"RUNBOT_WALLET_LIMIT_PER_SESSION_USD": "0.30"}, clock=clock)
    assert (await door.call("backtest.run", {}))["status"] == 202
    await door.job(JOB_ID)
    [receipt] = _receipts(tmp_path)
    assert receipt["state"] == "not_charged"
    clock.t = receipt["valid_before"] + 1
    assert (await door.call("backtest.run", {}))["status"] == 202


async def test_m6_a_not_sent_payment_never_counts(tmp_path, key_file, monkeypatch):
    def broken(self, *a, **k):
        raise WalletError("the stored wallet key is not a valid private key")

    monkeypatch.setattr(Wallet, "sign", broken)
    door = _door(tmp_path, key_file, FakeResearch(), env={"RUNBOT_WALLET_LIMIT_PER_SESSION_USD": "0.30"})
    for _ in range(3):
        assert (await door.call("backtest.run", {}))["error"] == "wallet_unavailable"
    assert door.budget.session_atomic == 0


async def test_m6_a_settled_or_pending_payment_still_counts(tmp_path, key_file):
    clock = Clock()
    door = _door(tmp_path, key_file, FakeResearch(), env={"RUNBOT_WALLET_LIMIT_PER_SESSION_USD": "0.30"},
                 clock=clock)
    assert (await door.call("backtest.run", {}))["status"] == 202
    clock.t += 10 * 24 * 3600  # an authorised (not yet read) payment never stops counting by time
    assert (await door.call("backtest.run", {}))["error"] == "limit_exceeded"


def test_m6_a_receipt_file_that_is_gone_counts_its_committed_amount(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    assert store.counted_by_id({"0123456789abcdef": 250_000}) == 250_000


# ============================================================ m7: a damaged receipt never hides an answer

def _damage_a_receipt(tmp_path) -> None:
    d = tmp_path / "receipts"
    d.mkdir(exist_ok=True)
    (d / "ffffffffffffffff.json").write_text("{ damaged")


async def test_m7_job_reads_a_paid_result_beside_a_damaged_receipt(tmp_path, key_file):
    door = _door(tmp_path, key_file, FakeResearch())
    _damage_a_receipt(tmp_path)
    out = await door.job(JOB_ID)
    assert out["status"] == 200 and out["result"] == {"metrics": {"return_pct": 12.5}}
    [warning] = out["receipt_warnings"]
    assert warning["error"] == "receipts_unreadable" and "ffffffffffffffff.json" in warning["message"]


async def test_m7_pay_with_a_damaged_receipt_pays_and_names_it(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    _damage_a_receipt(tmp_path)
    out = await door.pay(JOB_ID)
    assert out["status"] == 200 and out["result"] == {"metrics": {"return_pct": 12.5}}
    assert len(fake.payments) == 1 and out["receipt_warnings"][0]["error"] == "receipts_unreadable"


async def test_m7_pay_with_a_damaged_receipt_and_a_day_limit_signs_nothing(tmp_path):
    fake = FakeResearch()
    door = _door(tmp_path, None, fake, env={"RUNBOT_WALLET_LIMIT_PER_DAY_USD": "5"})
    door.wallet = NoSign()
    _damage_a_receipt(tmp_path)
    out = await door.pay(JOB_ID)
    assert out["error"] == "receipts_unreadable" and "Nothing was signed" in out["message"]
    assert fake.payments == []


async def test_m7_a_receipt_write_failure_after_the_send_keeps_the_answer(tmp_path, key_file, monkeypatch):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    real = ReceiptStore.update

    def full_disk(self, receipt, **fields):
        if fields.get("state") == "authorised":
            raise ReceiptError(f"cannot update the receipt in {self.dir} (OSError)")
        return real(self, receipt, **fields)

    monkeypatch.setattr(ReceiptStore, "update", full_disk)
    out = await door.call("backtest.run", {})
    assert out["status"] == 202 and out["job_id"] == JOB_ID and len(fake.payments) == 1
    assert out["receipt_warnings"][0]["error"] == "receipts_unreadable"
    # The "signed" receipt is still on disk and still counts.
    assert [r["state"] for r in _receipts(tmp_path)] == ["signed"]


# ============================================================ m8: a silent RPC is named, with the next step

@pytest.mark.parametrize("answer", [
    lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")),
    lambda *a, **k: httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32000}}),
    lambda *a, **k: httpx.Response(502, text="bad gateway"),
])
async def test_m8_an_rpc_that_does_not_answer_names_it_and_the_next_step(tmp_path, key_file, monkeypatch, answer):
    monkeypatch.setattr(httpx, "post", answer)
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake, rpc_url="https://rpc.example/secret-key-in-path")
    out = await door.call("backtest.run", {})
    assert out["error"] == "wallet_unavailable" and "KeyError" not in out["message"]
    assert "RUNBOT_WALLET_RPC_URL" in out["message"] and "eth_chainId" in out["message"]
    assert "unset RUNBOT_WALLET_RPC_URL" in out["message"] and "secret-key-in-path" not in out["message"]
    assert fake.payments == [] and [r["state"] for r in _receipts(tmp_path)] == ["not_sent"]


# ============================================================ m9: the two validities, explained

async def test_m9_the_quote_explains_the_price_validity_and_the_authorisation_validity(tmp_path):
    fake = FakeResearch([requirement(timeout=14_400)])
    challenge = fake._challenge
    fake._challenge = lambda body: challenge({**body, "quote": {"price_usd": "0.02", "validity_s": 120}})
    door = _door(tmp_path, None, fake)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {}, quote_only=True)
    assert out["would_pay"]["authorisation_validity_s"] == 14_400
    note = out["validity_note"]
    assert "quote.validity_s (120 s) is how long this PRICE is held" in note
    assert "valid 14400 s" in note and "RUNBOT_WALLET_MAX_VALIDITY_S" in note


async def test_m9_the_note_names_the_users_own_cap(tmp_path):
    door = _door(tmp_path, None, FakeResearch(), env={"RUNBOT_WALLET_MAX_VALIDITY_S": "3600"})
    door.wallet = NoSign()
    out = await door.call("backtest.run", {}, quote_only=True)
    assert "caps it at 3600 s" in out["validity_note"]


# ============================================================ n4: not_sent is not a first payment

def test_n4_a_not_sent_receipt_keeps_the_first_run(tmp_path, key_file):
    door = _door(tmp_path, key_file, FakeResearch())
    receipt = door.receipts.create(tool="backtest.run", resource="/research/skills/backtest.run", scheme="exact",
                                   network="eip155:84532", asset="0x" + "0" * 40, pay_to="0x" + "1" * 40,
                                   amount_atomic=250_000, valid_before=2_000_000_000)
    door.receipts.update(receipt, state="not_sent")
    assert door.payment_choice()["first_run"] is True
    door.receipts.update(receipt, state="refused")
    assert door.payment_choice()["first_run"] is False


# ============================================================ n8: upto is off

def test_n8_upto_is_not_signed(tmp_path):
    with pytest.raises(PaymentRefused) as refused:
        check_requirement(requirement("upto"), allow_mainnet=True, max_validity_s=None)
    assert refused.value.code == "scheme_not_supported" and "exact only" in refused.value.message
    assert check_requirement(requirement(), allow_mainnet=True, max_validity_s=None).id == "eip155:84532"


async def test_n8_a_service_offering_only_upto_gets_nothing_signed(tmp_path):
    fake = FakeResearch([requirement("upto", amount=300_000)])
    door = _door(tmp_path, None, fake)
    door.wallet = NoSign()
    out = await door.call("expert.turn", {})
    assert out["error"] == "scheme_not_supported" and fake.payments == [] and _receipts(tmp_path) == []
