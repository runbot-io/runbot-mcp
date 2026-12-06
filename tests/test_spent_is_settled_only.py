"""``spent_*`` is what moved on-chain; ``committed_*`` is what the limits count.

SeimanHX test 2026-12-05: every payment of the session was refused at verify
or left unsettled (the facilitator could not settle), 0 USDC moved, and
``quanta_wallet_status`` read ``spent_session_usd: 9.44`` — the committed
(signed) total. The limits must keep counting every live authorisation; the
figure the user reads as "spent" must count settled receipts only.
"""

from __future__ import annotations

from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore

NOW = 1_795_700_000.0
USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
PAY_TO = "0x" + "ab" * 20


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _receipt(store: ReceiptStore, atomic: int, *, scheme: str = "exact") -> dict:
    return store.create(tool="backtest.run", resource="/research/skills/backtest.run", scheme=scheme,
                        network="eip155:84532", asset=USDC, pay_to=PAY_TO, amount_atomic=atomic,
                        valid_before=int(NOW) + 3600)


def _budget(tmp_path, clock):
    store = ReceiptStore(tmp_path / "receipts", clock=clock)
    budget = Budget(Limits.from_env({}), store.spent_since, clock=clock, settled_since=store.settled_since)
    return store, budget


def test_unsettled_and_refused_payments_are_committed_not_spent(tmp_path):
    clock = Clock()
    store, budget = _budget(tmp_path, clock)
    for atomic, state in ((20_000, "payment_required"), (310_000, "payment_required"), (3_600_000, "refused")):
        store.update(_receipt(store, atomic), state=state)
        budget.commit(atomic)
    view = budget.view()
    assert view["spent_session_usd"] == "0.000000"
    assert view["spent_last_24h_usd"] == "0.000000"
    # The limits still count them: each authorisation can move funds until it expires.
    assert view["committed_session_usd"] == "3.930000"
    assert view["committed_last_24h_usd"] == "3.930000"
    assert "amounts_note" in view


def test_settled_receipts_are_spent_at_their_settled_amount(tmp_path):
    clock = Clock()
    store, budget = _budget(tmp_path, clock)
    store.update(_receipt(store, 20_000), state="settled", amount_settled_atomic="20000", transaction="0x" + "1" * 64)
    # An upto ceiling of 3.60 settled for 0.42: spent is the settled amount.
    store.update(_receipt(store, 3_600_000, scheme="upto"), state="settled", amount_settled_atomic="420000",
                 transaction="0x" + "2" * 64)
    store.update(_receipt(store, 40_000), state="payment_required")
    view = budget.view()
    assert view["spent_session_usd"] == "0.440000"
    assert view["spent_last_24h_usd"] == "0.440000"
    assert view["committed_last_24h_usd"] == "0.480000"


def test_session_spent_ignores_receipts_from_before_the_session(tmp_path):
    clock = Clock()
    store = ReceiptStore(tmp_path / "receipts", clock=clock)
    store.update(_receipt(store, 20_000), state="settled", amount_settled_atomic="20000", transaction="0x" + "3" * 64)
    clock.t += 60
    budget = Budget(Limits.from_env({}), store.spent_since, clock=clock, settled_since=store.settled_since)
    view = budget.view()
    assert view["spent_session_usd"] == "0.000000"
    assert view["spent_last_24h_usd"] == "0.020000"


def test_without_a_settled_source_no_spent_figure_is_invented(tmp_path):
    store = ReceiptStore(tmp_path / "receipts", clock=Clock())
    view = Budget(Limits.from_env({}), store.spent_since, clock=Clock()).view()
    assert "spent_session_usd" not in view and "committed_session_usd" in view
