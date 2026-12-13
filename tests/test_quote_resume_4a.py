"""#3423 lot 4A, plugin side: a quote without signing, and the resume after a
network cut (the same payment resent once; the service answers its job).

Everything runs in process against :mod:`fake_research`. Nothing touches a chain.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from eth_account import Account
from fake_research import JOB_ID, FakeResearch, requirement
from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import KeyStore, Wallet

NOW = 1_795_700_000.0


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


class NoSign:
    keys = KeyStore(Path("/nonexistent"))

    def sign(self, *a, **k):
        raise AssertionError("a signature was produced")


@pytest.fixture
def key_file(tmp_path) -> Path:
    p = tmp_path / "wallet.key"
    p.write_text(Account.create().key.hex().removeprefix("0x") + "\n")
    os.chmod(p, 0o600)
    return p


def _limits(call="1.00") -> Limits:
    return Limits.from_env({"QUANTA_WALLET_LIMIT_PER_CALL_USD": call})


def _door(tmp_path, key_file, fake, *, limits=None, clock=None):
    clock = clock or Clock()
    receipts = ReceiptStore(tmp_path / "receipts", clock=clock)
    budget = Budget(limits or _limits(), receipts.spent_since, clock=clock)
    return ResearchDoor("https://research.example", Wallet(KeyStore(key_file)), budget, receipts,
                        transport=fake.transport())


def _receipts(tmp_path) -> list[dict]:
    d = tmp_path / "receipts"
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []


class CutResearch(FakeResearch):
    """The service as the 4A backend behaves: a paid request is RECEIVED and
    opens its job, then the answer is lost (``lose`` times). A resend of the
    same payment answers the job it opened (``replayed``); a new payment
    after a job would be a second job (never expected here)."""

    def __init__(self, *, lose: int = 1, reach: bool = True, resend_answer: str = "job"):
        super().__init__()
        self.lose = lose
        self.reach = reach
        self.resend_answer = resend_answer
        self.headers_sent: list[str] = []
        self.jobs: dict[str, str] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        header = request.headers.get("x-payment")
        if header is None or request.method != "POST" or not request.url.path.startswith("/research/skills/"):
            return super().handle(request)
        self.requests.append(request)
        self.headers_sent.append(header)
        self._paid(request)
        known = header in self.jobs
        if not known and self.reach:
            self.jobs[header] = JOB_ID
        if self.lose > 0:
            self.lose -= 1
            raise httpx.ReadError("connection reset after the request was sent")
        if known:
            if self.resend_answer == "409":
                return httpx.Response(409, json={"code": "payment_authorisation_used", "message": "used"})
            return httpx.Response(200, json={"job_id": JOB_ID, "tool": "backtest.run", "state": "running",
                                             "payment": {"state": "authorised"}, "replayed": True})
        self.jobs[header] = JOB_ID
        return httpx.Response(202, json={"job_id": JOB_ID, "tool": "backtest.run", "state": "running",
                                         "payment": {"state": "authorised"}})


# ------------------------------------------------------------------ quote_only
async def test_quote_only_signs_nothing_writes_nothing_and_says_what_it_would_pay(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {"strategy": {"x": 1}}, quote_only=True)
    assert out["quote_only"] is True and out["signed"] is False and out["status"] == 402
    assert out["quote"] == {"price_usd": "0.25"}
    assert out["would_sign"] is True
    # #3694 M1 + m9: the price to pass back as max_usd, and how long the authorisation would hold.
    assert out["would_pay"] == {"scheme": "exact", "network": "eip155:84532", "amount_atomic": "250000",
                                "amount_usd": "0.250000", "max_usd_to_pass": "0.250000",
                                "authorisation_validity_s": 1200}
    assert out["accepts"][0]["amount"] == "250000" and "x402" not in out
    assert fake.payments == [] and _receipts(tmp_path) == []
    assert all("x-payment" not in r.headers for r in fake.requests) and len(fake.requests) == 1
    assert door.budget.session_atomic == 0


async def test_quote_only_above_a_limit_says_it_would_not_sign(tmp_path, key_file):
    fake = FakeResearch(accepts=[requirement(amount=2_000_000)])
    door = _door(tmp_path, key_file, fake, limits=_limits("1.00"))
    door.wallet = NoSign()
    out = await door.call("backtest.run", {}, quote_only=True)
    assert out["would_sign"] is False and out["refusal"]["error"] == "limit_exceeded"
    assert fake.payments == [] and _receipts(tmp_path) == []


async def test_quote_only_refuses_a_network_the_user_does_not_allow(tmp_path, key_file):
    from fake_research import MAINNET_USDC

    fake = FakeResearch(accepts=[requirement(network="eip155:8453", asset=MAINNET_USDC)])
    limits = Limits.from_env({"RUNBOT_WALLET_TESTNET_ONLY": "true"})
    door = _door(tmp_path, key_file, fake, limits=limits)
    door.wallet = NoSign()
    out = await door.call("backtest.run", {}, quote_only=True)
    assert out["would_sign"] is False and out["signed"] is False and "refusal" in out
    assert fake.payments == []


async def test_quote_only_on_a_free_skill_just_runs_it_unsigned(tmp_path, key_file):
    fake = FakeResearch()
    door = _door(tmp_path, key_file, fake)
    door.wallet = NoSign()
    out = await door.call("strategy.validate", {"document": "{}"}, quote_only=True)
    assert out["status"] == 200 and out["quote_only"] is True and out["signed"] is False
    assert fake.payments == [] and _receipts(tmp_path) == []


# ------------------------------------------------------------------ resume
async def test_a_lost_answer_is_resent_once_with_the_same_payment_and_resumes_the_job(tmp_path, key_file):
    fake = CutResearch(lose=1, reach=True)
    door = _door(tmp_path, key_file, fake)
    out = await door.call("backtest.run", {})
    assert out["status"] == 200 and out["job_id"] == JOB_ID and out["replayed"] is True
    assert out["resent_after_network_error"] is True
    # ONE signature, sent twice byte-identical: one authorisation, one job.
    assert len(fake.headers_sent) == 2 and fake.headers_sent[0] == fake.headers_sent[1]
    assert len(set(fake.jobs.values())) == 1
    [receipt] = _receipts(tmp_path)
    assert receipt["state"] == "authorised" and receipt["job_id"] == JOB_ID
    assert door.budget.session_atomic == 250_000


async def test_a_send_that_never_arrived_is_accepted_fresh_on_the_resend(tmp_path, key_file):
    fake = CutResearch(lose=1, reach=False)
    door = _door(tmp_path, key_file, fake)
    out = await door.call("backtest.run", {})
    assert out["status"] == 202 and out["job_id"] == JOB_ID and "replayed" not in out
    [receipt] = _receipts(tmp_path)
    assert receipt["state"] == "authorised"


async def test_two_lost_answers_expose_a_send_unknown_receipt_released_at_expiry(tmp_path, key_file):
    clock = Clock()
    fake = CutResearch(lose=2)
    door = _door(tmp_path, key_file, fake, clock=clock)
    out = await door.call("backtest.run", {})
    assert out["error"] == "research_unreachable" and out["receipt"]["state"] == "send_unknown"
    assert len(fake.headers_sent) == 2 and fake.headers_sent[0] == fake.headers_sent[1]  # one resend, no loop
    [receipt] = _receipts(tmp_path)
    assert receipt["state"] == "send_unknown" and receipt["job_id"] is None
    # Until valid_before the service may still settle it: counted.
    assert door.receipts.spent_since(0) == 250_000
    clock.t = receipt["valid_before"] - 1
    assert door.receipts.spent_since(0) == 250_000
    clock.t = receipt["valid_before"]
    assert door.receipts.spent_since(0) == 0
    assert len(_receipts(tmp_path)) == 1  # the record stays


async def test_a_resend_answered_409_is_send_unknown_not_refused(tmp_path, key_file):
    """The resend found its first send claimed but no job to answer with: the
    first send may still run and settle, so it is NOT 'refused'."""
    fake = CutResearch(lose=1, reach=True, resend_answer="409")
    door = _door(tmp_path, key_file, fake)
    out = await door.call("backtest.run", {})
    assert out["status"] == 409
    [receipt] = _receipts(tmp_path)
    assert receipt["state"] == "send_unknown"
