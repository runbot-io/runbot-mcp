"""Plan 3.8 — the local x402 signer: limits (P9), network allowlist, receipts
(P10), `upto` signs the ceiling, and the key never leaves the wallet.

Everything runs in process against :mod:`fake_research` (an httpx
MockTransport that checks each payment's EIP-712 signature). Nothing touches
a chain.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

import pytest
from conftest import SIGNER_MISSING, SIGNER_SKIP_REASON
from eth_account import Account
from fake_research import (
    JOB_ID,
    MAINNET_USDC,
    TX,
    FakeResearch,
    failed_view,
    requirement,
    settled_view,
    signed_amount,
)
from mcp_compat import Client
from quanta_mcp.limits import ATOMIC_PER_USD, Budget, Limits, LimitsConfigError
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import KeyStore, Wallet, WalletError

NOW = 1_795_700_000.0
POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits: Windows reports 0o666 (quanta_mcp.files)")


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def acct():
    return Account.create()


@pytest.fixture
def key_hex(acct) -> str:
    return acct.key.hex().removeprefix("0x")


@pytest.fixture
def key_file(tmp_path, key_hex) -> Path:
    p = tmp_path / "wallet.key"
    p.write_text(key_hex + "\n")
    os.chmod(p, 0o600)
    return p


@pytest.fixture
def upto_signable(monkeypatch):
    """#3694 n8: ``upto`` is off by default; its signing path stays tested."""
    from quanta_mcp import wallet
    monkeypatch.setattr(wallet, "SIGNABLE_SCHEMES", (wallet.SCHEME_EXACT, wallet.SCHEME_UPTO))


def _limits(call="1.00", session="5.00", day="10.00", **kw) -> Limits:
    env = {"QUANTA_WALLET_LIMIT_PER_CALL_USD": call, "QUANTA_WALLET_LIMIT_PER_SESSION_USD": session,
           "QUANTA_WALLET_LIMIT_PER_DAY_USD": day}
    env.update({k: str(v) for k, v in kw.items()})
    return Limits.from_env(env)


def _door(tmp_path, key_file, fake, limits=None, clock=None):
    clock = clock or Clock()
    receipts = ReceiptStore(tmp_path / "receipts", clock=clock)
    budget = Budget(limits or _limits(), receipts.spent_since, clock=clock)
    return ResearchDoor("https://research.example", Wallet(KeyStore(key_file)), budget, receipts,
                        transport=fake.transport())


def _receipt_files(tmp_path) -> list[dict]:
    d = tmp_path / "receipts"
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []


class NoSign:
    """A wallet that fails the test if anything is signed."""
    keys = KeyStore(Path("/nonexistent"))

    def sign(self, *a, **k):
        raise AssertionError("a signature was produced")


# ------------------------------------------------------------- paid flow + receipt

async def test_exact_paid_call_signs_once_and_writes_the_receipt(tmp_path, key_file, acct):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    out = await door.call("backtest.run", {"strategy": {"x": 1}})
    assert out["status"] == 202 and out["job_id"] == JOB_ID
    assert len(fake.payments) == 1 and fake.signers == [acct.address]
    sent = [r for r in fake.requests if "x-payment" in r.headers]
    assert len(sent) == 1
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == "authorised" and receipt["job_id"] == JOB_ID
    assert receipt["amount_signed_atomic"] == "250000" and receipt["amount_signed_usd"] == "0.250000"
    assert receipt["tool"] == "backtest.run" and receipt["scheme"] == "exact"
    assert receipt["strategy_hash"] == "sha256:" + "0" * 64
    assert out["receipt"]["receipt_id"] == receipt["receipt_id"]
    d = tmp_path / "receipts"
    if os.name != "nt":  # POSIX mode bits only (quanta_mcp.files)
        assert oct(d.stat().st_mode & 0o777) == "0o700"
        assert all(oct(p.stat().st_mode & 0o777) == "0o600" for p in d.glob("*.json"))

    job = await door.job(JOB_ID)
    assert job["status"] == 200 and job["result"] == {"metrics": {"return_pct": 12.5}}
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == "settled" and receipt["transaction"] == TX
    assert receipt["amount_settled_atomic"] == "250000" and receipt["settled_at"]
    assert job["receipt"]["transaction"] == TX


async def test_a_free_call_signs_nothing(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    door.wallet = NoSign()
    out = await door.call("strategy.validate", {"document": "{}"})
    assert out["status"] == 200 and fake.payments == [] and _receipt_files(tmp_path) == []


async def test_a_failed_job_is_recorded_not_charged_and_stops_counting_at_expiry(tmp_path, key_file):
    clock = Clock()
    fake = FakeResearch(job_view=failed_view())
    door = _door(tmp_path, key_file, fake, clock=clock)
    await door.call("backtest.run", {})
    await door.job(JOB_ID)
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == "not_charged" and receipt["transaction"] is None
    # Until the authorisation expires it could still move funds: it counts.
    assert door.receipts.spent_since(0) == 250_000
    clock.t = receipt["valid_before"] + 1
    assert door.receipts.spent_since(0) == 0


async def test_a_refused_payment_is_recorded_refused(tmp_path, key_file):
    fake = FakeResearch(verdict=402)
    door = _door(tmp_path, key_file, fake)
    out = await door.call("backtest.run", {})
    assert out["status"] == 402 and "x402" not in out
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == "refused" and len(fake.payments) == 1  # one try, no retry loop


async def test_withheld_result_is_paid_again_with_its_own_receipt(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    await door.call("backtest.run", {})
    fake.pay_due = True
    job = await door.job(JOB_ID)
    assert job["status"] == 402 and "quanta_research_pay" in job["next_step"]
    paid = await door.pay(JOB_ID)
    # main's /pay settles at once and answers the released result (200).
    assert paid["status"] == 200 and len(fake.payments) == 2
    assert paid["receipt"]["state"] == "settled" and paid["receipt"]["transaction"] == TX
    states = sorted(r["state"] for r in _receipt_files(tmp_path))
    assert states == ["payment_required", "settled"]
    assert all(r["job_id"] == JOB_ID for r in _receipt_files(tmp_path))


async def test_a_repayment_whose_settle_fails_is_payment_required_again(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    await door.call("backtest.run", {})
    fake.pay_due = fake.repay_settle_fails = True
    paid = await door.pay(JOB_ID)
    assert paid["status"] == 402 and "x402" not in paid and len(fake.payments) == 2
    assert paid["receipt"]["state"] == "payment_required" and paid["receipt"]["job_id"] == JOB_ID


# ---------------------------------------------------------------- limits: no signature

async def test_above_the_per_call_limit_nothing_is_signed(tmp_path, key_file):
    fake = FakeResearch([requirement(amount=2 * ATOMIC_PER_USD)])
    door = _door(tmp_path, key_file, fake)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {})
    assert out["error"] == "limit_exceeded" and out["limit"] == "per_call"
    assert "Nothing was signed" in out["message"] and "only the user" in out["message"].lower()
    assert fake.payments == [] and _receipt_files(tmp_path) == []
    assert not [r for r in fake.requests if "x-payment" in r.headers]


async def test_above_the_session_limit_nothing_is_signed(tmp_path, key_file):
    fake = FakeResearch([requirement(amount=400_000)])
    door = _door(tmp_path, key_file, fake, limits=_limits(call="1", session="0.70", day="10"))
    assert (await door.call("backtest.run", {}))["status"] == 202
    out = await door.call("backtest.run", {})
    assert out["error"] == "limit_exceeded" and out["limit"] == "per_session"
    assert len(fake.payments) == 1 and len(_receipt_files(tmp_path)) == 1


async def test_the_day_limit_counts_earlier_sessions_receipts(tmp_path, key_file):
    clock = Clock()
    fake = FakeResearch([requirement(amount=600_000)])
    earlier = _door(tmp_path, key_file, fake, limits=_limits(day="1.00"), clock=clock)
    assert (await earlier.call("backtest.run", {}))["status"] == 202
    # A new process (fresh session counter), same receipts directory, 2 h later.
    clock.t += 7200
    later = _door(tmp_path, key_file, fake, limits=_limits(day="1.00"), clock=clock)
    out = await later.call("backtest.run", {})
    assert out["error"] == "limit_exceeded" and out["limit"] == "per_day"
    assert len(fake.payments) == 1
    # 25 h after the first payment, the rolling day has room again.
    clock.t += 23 * 3600
    assert (await later.call("backtest.run", {}))["status"] == 202


async def test_parallel_calls_cannot_both_pass_one_limit(tmp_path, key_file):
    fake = FakeResearch([requirement(amount=600_000)])
    door = _door(tmp_path, key_file, fake, limits=_limits(call="1", session="1.00", day="10"))
    results = await asyncio.gather(*(door.call("backtest.run", {}) for _ in range(4)))
    assert sorted(r.get("status") for r in results) == [202, 402, 402, 402]
    assert len(fake.payments) == 1


async def test_an_unreadable_receipt_stops_payments(tmp_path, key_file):
    (tmp_path / "receipts").mkdir()
    (tmp_path / "receipts" / "0123456789abcdef.json").write_text("{not json")
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {})
    assert out["error"] == "receipts_unreadable" and fake.payments == []


def test_limit_settings_are_validated():
    with pytest.raises(LimitsConfigError):
        Limits.from_env({"QUANTA_WALLET_LIMIT_PER_CALL_USD": "lots"})
    with pytest.raises(LimitsConfigError):
        Limits.from_env({"QUANTA_WALLET_LIMIT_PER_DAY_USD": "-1"})
    with pytest.raises(LimitsConfigError):
        Limits.from_env({"QUANTA_WALLET_ALLOW_MAINNET": "maybe"})
    with pytest.raises(LimitsConfigError, match="RUNBOT_WALLET_TESTNET_ONLY"):
        Limits.from_env({"RUNBOT_WALLET_TESTNET_ONLY": "yes"})
    with pytest.raises(LimitsConfigError, match="RUNBOT_WALLET_MAX_VALIDITY_S"):
        Limits.from_env({"RUNBOT_WALLET_MAX_VALIDITY_S": "0"})
    # 1.0.0 (2026-12-03): no limit by default, mainnet on, validity = the service's.
    d = Limits.from_env({})
    assert (d.per_call_atomic, d.per_session_atomic, d.per_day_atomic) == (None, None, None)
    assert d.allow_mainnet is True and d.max_validity_s is None


# ------------------------------------------------------------------ network allowlist

@pytest.mark.parametrize("req,code", [
    (requirement(network="eip155:1"), "network_not_allowed"),
    (requirement(network="eip155:196"), "network_not_allowed"),
    (requirement(asset="0x" + "11" * 20), "asset_not_allowed"),
    (requirement(name="Evil Token"), "asset_not_allowed"),
    ({**requirement(), "scheme": "batch-settlement"}, "scheme_not_supported"),
])
async def test_the_allowlist_refuses_before_any_signature(tmp_path, key_file, req, code):
    fake = FakeResearch([req])
    door = _door(tmp_path, key_file, fake)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {})
    assert out["error"] == code and "Nothing was signed" in out["message"]
    assert fake.payments == [] and _receipt_files(tmp_path) == []


async def test_the_first_allowed_option_is_chosen(tmp_path, key_file):
    mainnet = requirement(network="eip155:8453", asset=MAINNET_USDC, name="USD Coin")
    fake = FakeResearch([mainnet, requirement()])
    door = _door(tmp_path, key_file, fake, limits=_limits(RUNBOT_WALLET_TESTNET_ONLY="true"))
    assert (await door.call("backtest.run", {}))["status"] == 202
    assert fake.payments[0]["accepted"]["network"] == "eip155:84532"


async def test_mainnet_is_paid_by_default(tmp_path, key_file, acct):
    """1.0.0: the plugin pays on the network the service's 402 asks for."""
    mainnet = requirement(network="eip155:8453", asset=MAINNET_USDC, name="USD Coin")
    fake = FakeResearch([mainnet, requirement()])
    door = _door(tmp_path, key_file, fake, limits=Limits.from_env({}))
    out = await door.call("backtest.run", {})
    assert out["status"] == 202 and fake.signers == [acct.address]
    assert _receipt_files(tmp_path)[0]["network"] == "eip155:8453"


@pytest.mark.parametrize("env", [{"RUNBOT_WALLET_TESTNET_ONLY": "true"}, {"QUANTA_WALLET_TESTNET_ONLY": "true"},
                                 {"QUANTA_WALLET_ALLOW_MAINNET": "false"}, {"RUNBOT_WALLET_ALLOW_MAINNET": "false"},
                                 {"RUNBOT_WALLET_TESTNET_ONLY": "true", "QUANTA_WALLET_ALLOW_MAINNET": "true"}])
async def test_the_testnet_only_opt_out_refuses_mainnet(tmp_path, key_file, env):
    mainnet = requirement(network="eip155:8453", asset=MAINNET_USDC, name="USD Coin")
    fake = FakeResearch([mainnet])
    door = _door(tmp_path, key_file, fake, limits=Limits.from_env(env))
    door.wallet = NoSign()
    out = await door.call("backtest.run", {})
    assert out["error"] == "mainnet_refused" and "RUNBOT_WALLET_TESTNET_ONLY" in out["message"]
    assert fake.payments == [] and _receipt_files(tmp_path) == []
    assert door.status()["networks"] == ["eip155:84532"]


async def test_validity_follows_the_service_unless_the_user_caps_it(tmp_path, key_file, acct):
    week = 7 * 24 * 3600
    fake = FakeResearch([requirement(timeout=week)])
    door = _door(tmp_path, key_file, fake, limits=Limits.from_env({}))
    assert (await door.call("backtest.run", {}))["status"] == 202 and fake.signers == [acct.address]
    capped_fake = FakeResearch([requirement(timeout=week)])
    capped = _door(tmp_path / "capped", key_file, capped_fake,
                   limits=Limits.from_env({"RUNBOT_WALLET_MAX_VALIDITY_S": "21600"}))
    capped.wallet = NoSign()
    out = await capped.call("backtest.run", {})
    assert out["error"] == "validity_too_long" and "RUNBOT_WALLET_MAX_VALIDITY_S" in out["message"]
    assert capped_fake.payments == []


async def test_no_limit_by_default(tmp_path, key_file, acct):
    """A large price passes with no limit set: nothing blocks a user at the start."""
    fake = FakeResearch([requirement(amount=250_000_000)])  # 250 USDC
    door = _door(tmp_path, key_file, fake, limits=Limits.from_env({}))
    out = await door.call("backtest.run", {})
    assert out["status"] == 202 and fake.signers == [acct.address]
    view = door.status()
    assert view["per_call_usd"] is None and view["limits_set"] is False
    assert "no spending limit set" in door.payment_choice()["user_message"]


@pytest.mark.parametrize("name", ["RUNBOT_WALLET_LIMIT_PER_CALL_USD", "QUANTA_WALLET_LIMIT_PER_CALL_USD"])
async def test_a_limit_applies_when_the_user_sets_one(tmp_path, key_file, name):
    fake = FakeResearch([requirement(amount=2_000_000)])
    door = _door(tmp_path, key_file, fake, limits=Limits.from_env({name: "1.50"}))
    door.wallet = NoSign()
    out = await door.call("backtest.run", {})
    assert out["error"] == "limit_exceeded" and out["limit"] == "per_call" and out["limit_usd"] == "1.500000"
    assert fake.payments == [] and _receipt_files(tmp_path) == []
    assert "at most $1.50 per call" in door.payment_choice()["user_message"]


def test_runbot_names_win_over_quanta_fallbacks():
    both = Limits.from_env({"RUNBOT_WALLET_LIMIT_PER_DAY_USD": "3", "QUANTA_WALLET_LIMIT_PER_DAY_USD": "9",
                            "QUANTA_WALLET_LIMIT_PER_SESSION_USD": "2", "RUNBOT_WALLET_LIMIT_PER_SESSION_USD": ""})
    assert both.per_day_atomic == 3_000_000 and both.per_session_atomic == 2_000_000
    assert both.per_call_atomic is None


# -------------------------------------------------------------------- upto = the ceiling

async def test_upto_signs_the_ceiling_never_more(tmp_path, key_file, acct, upto_signable):
    ceiling = 450_000
    fake = FakeResearch([requirement("upto", amount=ceiling)],
                        job_view={**settled_view(amount=1_858), "tool": "expert.turn"})
    door = _door(tmp_path, key_file, fake)
    out = await door.call("expert.turn", {"message": "why?"})
    assert out["status"] == 202
    [payment] = fake.payments
    assert signed_amount(payment) == ceiling and fake.signers == [acct.address]
    auth = payment["payload"]["permit2Authorization"]
    assert auth["witness"]["facilitator"].lower() == "0x" + "fa" * 20
    # The deadline is the requirement's own validity, not the plugin's maximum.
    assert int(auth["deadline"]) <= time.time() + 1200 + 5
    [receipt] = _receipt_files(tmp_path)
    assert receipt["amount_signed_atomic"] == str(ceiling)
    await door.job(JOB_ID)
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == "settled" and receipt["amount_settled_atomic"] == "1858"
    assert door.receipts.spent_since(0) == 1_858


async def test_upto_ceiling_above_the_limit_is_refused_whatever_the_estimate(tmp_path, key_file, upto_signable):
    fake = FakeResearch([requirement("upto", amount=1_500_000)])
    door = _door(tmp_path, key_file, fake)  # per call 1.00 < ceiling 1.50, quote says 0.25
    door.wallet = NoSign()
    out = await door.call("expert.turn", {})
    assert out["error"] == "limit_exceeded" and out["price_usd"] == "1.500000"


async def test_a_signed_amount_above_the_approved_one_is_never_sent(tmp_path, key_file, monkeypatch):
    exact = pytest.importorskip("x402.mechanisms.evm.exact", reason=SIGNER_SKIP_REASON)  # #3695 n9
    ExactEvmClientScheme = exact.ExactEvmClientScheme
    real = ExactEvmClientScheme.create_payment_payload

    def inflated(self, requirements, extensions=None):
        bumped = requirements.model_copy(update={"amount": str(int(requirements.amount) + 1)})
        return real(self, bumped, extensions)

    monkeypatch.setattr(ExactEvmClientScheme, "create_payment_payload", inflated)
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    out = await door.call("backtest.run", {})
    assert out["error"] == "wallet_unavailable" and "not sent" in out["message"]
    assert fake.payments == []
    assert [r["state"] for r in _receipt_files(tmp_path)] == ["not_sent"]
    assert door.budget.session_atomic == 0 and door.receipts.spent_since(0) == 0


# ------------------------------------------------------------------- the key stays put

async def test_the_key_never_appears_in_logs_results_receipts_or_requests(tmp_path, key_file, key_hex, acct,
                                                                          caplog, capsys, upto_signable):
    caplog.set_level(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)
    fake = FakeResearch([requirement(), requirement("upto", amount=300_000)])
    door = _door(tmp_path, key_file, fake)
    results = [await door.call("backtest.run", {}), await door.job(JOB_ID), door.status()]
    fake.accepts = [requirement("upto", amount=300_000)]
    results.append(await door.call("expert.turn", {}))
    fake.accepts = [requirement(amount=9 * ATOMIC_PER_USD)]
    results.append(await door.call("backtest.run", {}))
    bad = tmp_path / "bad.key"
    bad.write_text(key_hex[:-2] + "zz")
    os.chmod(bad, 0o600)
    door.wallet = Wallet(KeyStore(bad))
    fake.accepts = [requirement()]
    results.append(await door.call("backtest.run", {}))
    assert results[-1]["error"] == "wallet_unavailable"
    out, err = capsys.readouterr()
    haystacks = [json.dumps(results), caplog.text, out, err, repr(door), repr(door.wallet), repr(door.wallet.keys)]
    haystacks += [p.read_text() for p in (tmp_path / "receipts").glob("*.json")]
    haystacks += [json.dumps(dict(r.headers)) + r.content.decode(errors="replace") for r in fake.requests]
    for needle in {key_hex.lower(), key_hex.upper(), key_hex[:-2]}:
        for hay in haystacks:
            assert needle not in hay and needle not in hay.lower()
    # The payer's address is not written into the receipts either.
    for p in (tmp_path / "receipts").glob("*.json"):
        assert acct.address.lower() not in p.read_text().lower()


@POSIX_ONLY
def test_a_key_file_readable_by_others_is_refused(tmp_path, key_hex):
    p = tmp_path / "loose.key"
    p.write_text(key_hex)
    os.chmod(p, 0o644)
    with pytest.raises(WalletError, match="chmod 600") as info:
        KeyStore(p).load()
    assert key_hex not in str(info.value)


class FakeKeyring:
    def __init__(self):
        self.items: dict = {}

    def get_password(self, service, user):
        return self.items.get((service, user))

    def set_password(self, service, user, value):
        self.items[(service, user)] = value


class NoKeyring:
    def get_password(self, service, user):
        raise RuntimeError("No recommended backend was available")

    set_password = get_password


def test_the_keychain_is_the_default_store(key_hex, acct):
    kr = FakeKeyring()
    keys = KeyStore(keyring_module=kr)
    keys.store("0x" + key_hex)
    assert kr.items == {("runbot-mcp", "x402-wallet"): "0x" + key_hex}
    assert Wallet(keys).address() == acct.address
    assert "keychain" in keys.where()


def test_a_pre_1_0_keychain_entry_is_still_read(key_hex, acct):
    kr = FakeKeyring()
    kr.items[("quanta-mcp", "x402-wallet")] = key_hex
    assert Wallet(KeyStore(keyring_module=kr)).address() == acct.address


def test_no_keychain_is_an_explicit_error_not_a_silent_file(tmp_path):
    with pytest.raises(WalletError, match="RUNBOT_WALLET_KEY_FILE"):
        KeyStore(keyring_module=NoKeyring()).load()
    with pytest.raises(WalletError, match="set-key"):
        KeyStore(keyring_module=FakeKeyring()).load()
    assert not list(tmp_path.iterdir())


def test_the_key_file_store_writes_mode_600(tmp_path, key_hex):
    p = tmp_path / "sub" / "wallet.key"
    KeyStore(p).store(key_hex)
    if os.name != "nt":  # POSIX mode bits only (quanta_mcp.files)
        assert oct(p.stat().st_mode & 0o777) == "0o600"
    assert KeyStore(p).load() == key_hex
    with pytest.raises(WalletError):
        KeyStore(p).store("not a key")


# --------------------------------------------------------------- the server.py hook

@pytest.mark.skipif(SIGNER_MISSING, reason=SIGNER_SKIP_REASON)  # #3695 n9: the skip cannot cross the MCP server
async def test_the_research_tools_register_on_the_stdio_server(tmp_path, key_file, token_file):
    from fake_door import FakeDoor
    from quanta_mcp.client import A2AClient, DoorConfig
    from quanta_mcp.server import build_server

    fake = FakeResearch()
    server = build_server(A2AClient(DoorConfig("https://q.example", token_file), transport=FakeDoor().transport()))
    door = _door(tmp_path, key_file, fake)
    door.register(server)
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        res = await c.call_tool("quanta_research_call", {"skill_id": "backtest.run", "input": {"a": 1}})
    assert {"quanta_research_call", "quanta_research_job", "quanta_research_pay", "quanta_wallet_status"} <= names
    out = res.structured_content if getattr(res, "structured_content", None) is not None \
        else json.loads(res.content[0].text)
    out = out.get("result", out)
    assert out["status"] == 202 and len(fake.payments) == 1


def test_without_a_research_url_there_is_no_research_door():
    assert ResearchDoor.from_env({}) is None


def test_the_door_reaches_research_paths_only(tmp_path, key_file):
    door = _door(tmp_path, key_file, FakeResearch())
    assert door.url("/research/skills/backtest.run") == "https://research.example/research/skills/backtest.run"
    assert door.url(f"/research/jobs/{JOB_ID}/pay").endswith("/pay")
    for other in ("/api/a2a", "/research/skills/../../api", "/research/jobs/x", "https://evil.example/x", ""):
        with pytest.raises(ValueError):
            door.url(other)


# ------------------------------------------------- review round 1 (#3206)

@pytest.mark.parametrize("scheme,ceiling,reported,counted", [
    ("exact", 250_000, "-50000000", 250_000),   # never lifts the day limit
    ("exact", 250_000, "0", 250_000),           # exact settles in full: the server amount is ignored
    ("exact", 250_000, "1858", 250_000),
    ("upto", 450_000, "1.5", 450_000),          # not an unsigned int
    ("upto", 450_000, "-1", 450_000),
    ("upto", 450_000, "900000", 450_000),       # above the ceiling
    ("upto", 450_000, 1858, 1_858),             # an int is fine
    ("upto", 450_000, "0", 0),                  # a 0-settle moved nothing
    ("upto", 450_000, None, 450_000),           # no amount: the ceiling
])
async def test_the_server_settle_amount_is_trusted_only_for_upto_within_the_ceiling(
        tmp_path, key_file, scheme, ceiling, reported, counted, upto_signable):
    view = settled_view()
    if reported is None:
        view["payment"]["receipt"].pop("amount")
    else:
        view["payment"]["receipt"]["amount"] = reported
    fake = FakeResearch([requirement(scheme, amount=ceiling)], job_view=view)
    door = _door(tmp_path, key_file, fake)
    await door.call("backtest.run", {})
    await door.job(JOB_ID)
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == "settled" and receipt["amount_settled_atomic"] == str(counted)
    assert door.receipts.spent_since(0) == counted
    # Later reads keep working (a bad value never bricks all()).
    assert len(door.receipts.all()) == 1


def test_a_malformed_stored_settle_amount_counts_the_signed_amount_and_never_raises(tmp_path):
    clock = Clock()
    store = ReceiptStore(tmp_path / "receipts", clock=clock)
    for bad in ("1.5", "-50000000", "lots", None, 10**30):
        r = store.create(tool="t", resource="/r", scheme="upto", network="eip155:84532", asset="0x" + "1" * 40,
                         pay_to="0x" + "2" * 40, amount_atomic=300_000, valid_before=int(NOW) + 600)
        path = tmp_path / "receipts" / f"{r['receipt_id']}.json"
        path.write_text(json.dumps({**r, "state": "settled", "amount_settled_atomic": bad}))
    assert len(store.all()) == 5
    assert store.spent_since(0) == 5 * 300_000


@pytest.mark.parametrize("response,state", [
    ("500", "send_unknown"),
    ("503", "send_unknown"),
    ("200-not-json", "send_unknown"),
    ("202-no-job", "send_unknown"),
    ("400", "refused"),
])
async def test_an_answer_that_says_nothing_about_the_authorisation_counts_until_expiry(tmp_path, key_file, response,
                                                                                     state):
    import httpx
    clock = Clock()
    fake = FakeResearch()
    fake.raw_paid = {"500": httpx.Response(500, json={"code": "boom"}),
                     "503": httpx.Response(503, text="Service Unavailable"),
                     "200-not-json": httpx.Response(200, text="<html>ok</html>"),
                     "202-no-job": httpx.Response(202, json={"state": "queued"}),
                     "400": httpx.Response(400, json={"code": "payment_invalid"})}[response]
    door = _door(tmp_path, key_file, fake, clock=clock)
    out = await door.call("backtest.run", {})
    [receipt] = _receipt_files(tmp_path)
    assert receipt["state"] == state and out["receipt"]["state"] == state
    assert door.receipts.spent_since(0) == 250_000
    clock.t = receipt["valid_before"] + 1
    # #3423 lot 4A: past valid_before the authorisation can move nothing: send_unknown is released too.
    assert door.receipts.spent_since(0) == 0


async def test_an_unexpected_signing_error_is_not_sent_and_hides_its_text(tmp_path, key_file, caplog):
    class Exploding:
        keys = KeyStore(key_file)

        def sign(self, *a, **k):
            raise ValueError("SECRET-PAYLOAD-TEXT 0xdeadbeef")

    caplog.set_level(logging.DEBUG)
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    door.wallet = Exploding()
    out = await door.call("backtest.run", {})
    assert out["error"] == "wallet_unavailable" and "ValueError" in out["message"]
    assert "SECRET-PAYLOAD-TEXT" not in json.dumps(out) and "SECRET-PAYLOAD-TEXT" not in caplog.text
    assert [r["state"] for r in _receipt_files(tmp_path)] == ["not_sent"]
    assert fake.payments == [] and door.budget.session_atomic == 0 and door.receipts.spent_since(0) == 0


@pytest.mark.parametrize("raw,ok", [("true", True), ("false", False), ("", True), (" true ", True),
                                    ("True", None), ("TRUE", None), ("1", None), ("yes", None), ("on", None)])
def test_legacy_mainnet_setting_is_exactly_true_or_false(raw, ok):
    env = {"QUANTA_WALLET_ALLOW_MAINNET": raw}
    if ok is None:
        with pytest.raises(LimitsConfigError, match="exactly true"):
            Limits.from_env(env)
    else:
        assert Limits.from_env(env).allow_mainnet is ok


def _backend(module: str, name: str):
    return type(name, (), {"__module__": module})()


class KeyringWith(FakeKeyring):
    def __init__(self, backend):
        super().__init__()
        self._backend = backend

    def get_keyring(self):
        return self._backend


@pytest.mark.parametrize("backend", [
    _backend("keyring.backends.fail", "Keyring"),
    _backend("keyrings.alt.file", "PlaintextKeyring"),
    type("ChainerBackend", (), {"__module__": "keyring.backends.chainer",
                                "backends": [_backend("keyrings.alt.file", "PlaintextKeyring"),
                                             _backend("keyring.backends.fail", "Keyring")]})(),
])
def test_plaintext_and_fail_keyring_backends_are_refused(backend, key_hex):
    kr = KeyringWith(backend)
    kr.items[("runbot-mcp", "x402-wallet")] = key_hex
    for op in (lambda ks: ks.load(), lambda ks: ks.store(key_hex)):
        with pytest.raises(WalletError, match="RUNBOT_WALLET_KEY_FILE") as info:
            op(KeyStore(keyring_module=kr))
        assert key_hex not in str(info.value)


def test_a_real_os_keychain_backend_is_accepted(key_hex, acct):
    kr = KeyringWith(_backend("keyring.backends.SecretService", "Keyring"))
    KeyStore(keyring_module=kr).store(key_hex)
    assert Wallet(KeyStore(keyring_module=kr)).address() == acct.address
    chained = type("ChainerBackend", (), {"__module__": "keyring.backends.chainer", "backends": [
        _backend("keyrings.alt.file", "PlaintextKeyring"), _backend("keyring.backends.macOS", "Keyring")]})()
    from quanta_mcp.wallet import refused_backend
    assert refused_backend(KeyringWith(chained)) is None


async def test_the_receipts_lock_is_taken_around_the_limit_check(tmp_path, key_file, monkeypatch):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    seen = []
    real = door.receipts.process_lock

    import contextlib

    @contextlib.contextmanager
    def spy():
        with real():
            seen.append("in")
            yield
        seen.append("out")

    monkeypatch.setattr(door.receipts, "process_lock", spy)
    await door.call("backtest.run", {})
    assert seen == ["in", "out"] and (tmp_path / "receipts" / ".lock").exists()
