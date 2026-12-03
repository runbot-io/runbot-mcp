"""Plan 3.8 — OPTIONAL live check of the signer on the real Base Sepolia
facilitator. Skipped unless ``RUNBOT_MCP_LIVE_TESTNET=1`` (or ``QUANTA_MCP_LIVE_TESTNET=1``).

The plugin's own wallet signs an ``exact`` payment (0.001 test USDC) for a
fake 402 served in process; the fake hands that payment to the x402.org
facilitator's ``/verify`` — **verify only, never settle**: nothing moves on
chain. The payer key comes from ``~/.config/x402-testnet/wallets.json``
(spike S2's throwaway testnet wallets, mode 600), copied for the test into a
mode-600 key file under ``tmp_path``. No key and no full address is printed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from fake_research import FakeResearch, requirement
from quanta_mcp.limits import Budget, Limits
from quanta_mcp.receipts import ReceiptStore
from quanta_mcp.research import ResearchDoor
from quanta_mcp.wallet import KeyStore, Wallet

FACILITATOR = os.environ.get("RUNBOT_MCP_LIVE_FACILITATOR") or os.environ.get("QUANTA_MCP_LIVE_FACILITATOR", "https://x402.org/facilitator")
WALLETS = Path(os.path.expanduser("~/.config/x402-testnet/wallets.json"))

pytestmark = [
    pytest.mark.live_testnet,
    pytest.mark.skipif("1" not in (os.environ.get("RUNBOT_MCP_LIVE_TESTNET"), os.environ.get("QUANTA_MCP_LIVE_TESTNET")),
                       reason="live Base Sepolia check: set RUNBOT_MCP_LIVE_TESTNET=1"),
]


def _wallets() -> dict:
    if not WALLETS.exists():
        pytest.skip("no ~/.config/x402-testnet/wallets.json")
    assert WALLETS.stat().st_mode & 0o077 == 0, "the testnet wallet file must be mode 600"
    w = json.loads(WALLETS.read_text())
    assert w["network"] == "eip155:84532", "testnet wallets only"
    return w


async def test_the_plugin_signature_verifies_on_the_real_base_sepolia_facilitator(tmp_path):
    w = _wallets()
    key_file = tmp_path / "payer.key"
    key_file.write_text(w["payer"]["key"])
    os.chmod(key_file, 0o600)
    req = {**requirement(amount=1_000, timeout=600), "payTo": w["payee"]["address"]}
    verdicts: list[dict] = []

    class VerifyingFake(FakeResearch):
        def _paid(self, request):
            super()._paid(request)
            payment = self.payments[-1]
            r = httpx.post(f"{FACILITATOR}/verify", timeout=60, json={
                "x402Version": 2, "paymentPayload": payment, "paymentRequirements": payment["accepted"]})
            verdicts.append({"http": r.status_code, **r.json()})

    fake = VerifyingFake([req])
    receipts = ReceiptStore(tmp_path / "receipts")
    door = ResearchDoor("https://research.example", Wallet(KeyStore(key_file)),
                        Budget(Limits.from_env({}), receipts.spent_since), receipts, transport=fake.transport())
    out = await door.call("backtest.run", {})
    assert out["status"] == 202
    [v] = verdicts
    # Only the verdict is shown: never the payer field the facilitator echoes.
    assert v["http"] == 200 and v.get("isValid") is True, {k: v.get(k) for k in ("http", "isValid", "invalidReason")}
    assert w["payer"]["key"].removeprefix("0x") not in json.dumps(out)
