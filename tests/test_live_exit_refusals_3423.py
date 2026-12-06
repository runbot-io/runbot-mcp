"""#3423 lot 4B: the service's named refusals reach the agent whole, and
nothing is signed for them.

* A deploy / live request answers 403 ``live_trading_at_partner`` with the
  partner link and the import steps: ``quanta_research_call`` returns them.
* A paid call whose strategy the service refuses at quote (``invalid_strategy``,
  ``unknown_indicator_market``) answers 422 before any 402: no receipt, no
  signature.
* The call tool's description names both, so an agent knows before it asks.
"""

from __future__ import annotations

import httpx
import pytest

from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import CALL_DESCRIPTION, ResearchDoor
from quanta_mcp.wallet import KeyStore, Wallet

STEPS = ["Validate the strategy here.", "Import the file at the partner."]


def _service(requests: list) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/research/skills/bot.deploy":
            return httpx.Response(403, json={"code": "live_trading_at_partner", "message": "never trades live",
                                             "partner_url": "https://partner.example/app", "steps": STEPS})
        if request.url.path == "/research/skills/backtest.run":
            return httpx.Response(422, json={"code": "unknown_indicator_market", "message": "Nothing was quoted.",
                                             "details": {"errors": [{"code": "unknown_indicator_market",
                                                                     "path": "params.indicators.0.configs.market",
                                                                     "indicator": "Rsi"}]}})
        return httpx.Response(404, json={"code": "unknown_skill"})
    return httpx.MockTransport(handle)


def _door(tmp_path, requests: list) -> ResearchDoor:
    receipts = ReceiptStore(tmp_path / "receipts")
    budget = Budget(Limits.from_env({}), receipts.spent_since)
    return ResearchDoor("https://research.example", Wallet(KeyStore(tmp_path / "wallet.key")), budget, receipts,
                        transport=_service(requests))


async def test_the_live_exit_reaches_the_agent_with_the_link_and_the_steps(tmp_path):
    requests: list = []
    door = _door(tmp_path, requests)
    out = await door.call("bot.deploy", {})
    assert out["status"] == 403 and out["code"] == "live_trading_at_partner"
    assert out["partner_url"] == "https://partner.example/app" and out["steps"] == STEPS
    assert len(requests) == 1 and "X-PAYMENT" not in requests[0].headers
    assert door.receipts.all() == []


@pytest.mark.parametrize("skill", ["backtest.run"])
async def test_a_strategy_refused_at_quote_signs_nothing(tmp_path, skill):
    requests: list = []
    door = _door(tmp_path, requests)
    out = await door.call(skill, {"strategy": {"params": {}}})
    assert out["status"] == 422 and out["code"] == "unknown_indicator_market"
    assert out["details"]["errors"][0]["path"] == "params.indicators.0.configs.market"
    assert len(requests) == 1 and "X-PAYMENT" not in requests[0].headers
    assert door.receipts.all() == []


def test_the_call_description_names_the_refusals_and_the_live_exit():
    for word in ("markets.read", "invalid_strategy", "unknown_indicator_market", "live_trading_at_partner"):
        assert word in CALL_DESCRIPTION, word
