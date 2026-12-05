"""#3423 lot B: the partner link the service's ``start`` offers, and the paged
job read.

* With no ``RUNBOT_PARTNER_DOC_URL``, ``quanta_start``'s payment choice uses
  the service's ``partner.doc_url`` — only a plain https:// URL; the user's own
  setting wins.
* ``quanta_research_job`` passes ``part`` / ``offset`` / ``limit`` to the
  service (the trade list is paged there).
"""

from __future__ import annotations

import httpx
import pytest

from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import KeyStore, Wallet

JOB_ID = "rj_" + "a" * 43


class Service:
    def __init__(self, partner_url):
        self.partner_url = partner_url
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if request.url.path == "/research/skills/start":
                return httpx.Response(200, json={"capabilities": {}, "next_step": {},
                                                 "partner": {"doc_url": self.partner_url}})
            if request.url.path == f"/research/jobs/{JOB_ID}":
                return httpx.Response(200, json={"job_id": JOB_ID, "state": "succeeded", "result": {"data": {}}})
            return httpx.Response(404, json={"code": "unknown"})
        return httpx.MockTransport(handle)


def _door(tmp_path, service: Service, partner_doc=None) -> ResearchDoor:
    receipts = ReceiptStore(tmp_path / "receipts")
    budget = Budget(Limits.from_env({}), receipts.spent_since)
    return ResearchDoor("https://research.example", Wallet(KeyStore(tmp_path / "wallet.key")), budget, receipts,
                        transport=service.transport(), partner_doc=partner_doc)


async def test_the_service_partner_link_is_used_when_none_is_configured(tmp_path):
    choice = (await _door(tmp_path, Service("https://partner.example/app")).start())["payment_choice"]
    partner = choice["options"][1]
    assert partner["doc_url"] == "https://partner.example/app"
    assert "https://partner.example/app" in partner["summary"] and "no partner link" not in partner["summary"]
    assert "https://partner.example/app" in choice["user_message"]


async def test_the_users_setting_wins_over_the_service(tmp_path):
    door = _door(tmp_path, Service("https://partner.example/app"), partner_doc="https://mine.example/credits")
    assert (await door.start())["payment_choice"]["options"][1]["doc_url"] == "https://mine.example/credits"


@pytest.mark.parametrize("bad", [None, "", "http://partner.example", "javascript:alert(1)",
                                 "https://u:p@partner.example", "https://a b.example", 42])
async def test_a_missing_or_unsafe_service_link_is_never_shown(tmp_path, bad):
    choice = (await _door(tmp_path, Service(bad)).start())["payment_choice"]
    partner = choice["options"][1]
    assert partner["doc_url"] is None and "no partner link is configured" in partner["summary"]
    assert "http" not in choice["user_message"]


async def test_the_job_read_passes_the_trade_page(tmp_path):
    service = Service(None)
    door = _door(tmp_path, service)
    await door.job(JOB_ID)
    await door.job(JOB_ID, part="trades", offset=100, limit=500)
    first, paged = service.requests
    assert not first.url.params
    assert dict(paged.url.params) == {"part": "trades", "offset": "100", "limit": "500"}
