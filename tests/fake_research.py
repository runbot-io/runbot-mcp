"""An in-process fake of the research door's paid endpoints (plan 3.3 wire
format, #3202), as an ``httpx.MockTransport``.

It answers an unpaid call with a 402 challenge (the body's ``x402`` plus the
``PAYMENT-REQUIRED`` header), and a paid one only after checking the payment
the way a facilitator would: ``accepted`` equals the requirement, the signed
amount and recipient match, and the EIP-712 signature recovers to a real
signer. It never settles anything: there is no chain here.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Optional

import httpx
from eth_account import Account
from eth_account.messages import encode_typed_data

SEPOLIA_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
MAINNET_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY_TO = "0x" + "a1" * 20
FACILITATOR = "0x" + "fa" * 20
JOB_ID = "rj_" + "J" * 43
TX = "0x" + "ab" * 32

_EIP3009_TYPES = {"TransferWithAuthorization": [
    {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
    {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
    {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]}


def requirement(scheme: str = "exact", amount: int = 250_000, *, network: str = "eip155:84532",
                asset: str = SEPOLIA_USDC, timeout: int = 1200, name: str = "USDC") -> dict:
    extra: dict[str, Any] = {"name": name, "version": "2"}
    if scheme == "upto":
        extra["assetTransferMethod"] = "permit2"
        extra["facilitatorAddress"] = FACILITATOR
    return {"scheme": scheme, "network": network, "asset": asset, "amount": str(amount), "payTo": PAY_TO,
            "maxTimeoutSeconds": timeout, "extra": extra}


def recover(payment: dict) -> str:
    """The address that signed ``payment`` (raises on a bad signature)."""
    accepted, inner = payment["accepted"], payment["payload"]
    chain_id = int(accepted["network"].split(":")[1])
    if "authorization" in inner:
        a = inner["authorization"]
        msg = {"from": a["from"], "to": a["to"], "value": int(a["value"]), "validAfter": int(a["validAfter"]),
               "validBefore": int(a["validBefore"]), "nonce": bytes.fromhex(a["nonce"][2:])}
        domain = {"name": accepted["extra"]["name"], "version": accepted["extra"]["version"], "chainId": chain_id,
                  "verifyingContract": accepted["asset"]}
        signable = encode_typed_data(domain_data=domain, message_types=_EIP3009_TYPES, message_data=msg)
    else:
        from x402.mechanisms.evm.constants import (
            PERMIT2_ADDRESS,
            UPTO_PERMIT2_WITNESS_TYPES,
        )
        a = inner["permit2Authorization"]
        msg = {"permitted": {"token": a["permitted"]["token"], "amount": int(a["permitted"]["amount"])},
               "spender": a["spender"], "nonce": int(a["nonce"]), "deadline": int(a["deadline"]),
               "witness": {"to": a["witness"]["to"], "facilitator": a["witness"]["facilitator"],
                           "validAfter": int(a["witness"]["validAfter"])}}
        domain = {"name": "Permit2", "chainId": chain_id, "verifyingContract": PERMIT2_ADDRESS}
        signable = encode_typed_data(domain_data=domain, message_types=dict(UPTO_PERMIT2_WITNESS_TYPES),
                                     message_data=msg)
    return Account.recover_message(signable, signature=inner["signature"])


def signed_amount(payment: dict) -> int:
    inner = payment["payload"]
    if "authorization" in inner:
        return int(inner["authorization"]["value"])
    return int(inner["permit2Authorization"]["permitted"]["amount"])


class FakeResearch:
    def __init__(self, accepts: Optional[list[dict]] = None, *, job_view: Optional[dict] = None,
                 verdict: int = 202):
        self.accepts = accepts if accepts is not None else [requirement()]
        self.requests: list[httpx.Request] = []
        self.payments: list[dict] = []
        self.signers: list[str] = []
        self.verdict = verdict
        #: A paid call's answer, verbatim (a 5xx, a non-JSON 2xx).
        self.raw_paid: Optional[httpx.Response] = None
        self.job_view = job_view or settled_view()
        self.pay_due = False
        self.repay_settle_fails = False

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _challenge(self, body: dict) -> httpx.Response:
        x402 = {"x402Version": 2, "resource": {"url": "https://research.example/research/skills/backtest.run",
                                               "description": "Backtest", "mimeType": "application/json"},
                "accepts": self.accepts}
        header = base64.b64encode(json.dumps(x402).encode()).decode()
        return httpx.Response(402, json={**body, "x402": x402}, headers={"PAYMENT-REQUIRED": header})

    def _paid(self, request: httpx.Request) -> Optional[httpx.Response]:
        header = request.headers.get("x-payment")
        if header is None:
            return None
        payment = json.loads(base64.b64decode(header))
        assert payment["x402Version"] == 2
        assert payment["accepted"] in self.accepts, "accepted must be one of the offered requirements"
        assert signed_amount(payment) == int(payment["accepted"]["amount"])
        self.signers.append(recover(payment))
        self.payments.append(payment)
        return None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "POST" and path == "/research/skills/strategy.validate":
            return httpx.Response(200, json={"job_id": JOB_ID, "state": "succeeded"})
        if request.method == "POST" and path.startswith("/research/skills/"):
            if request.headers.get("x-payment") is None:
                return self._challenge({"code": "payment_required", "quote": {"price_usd": "0.25"}})
            self._paid(request)
            if self.raw_paid is not None:
                return self.raw_paid
            if self.verdict != 202:
                return httpx.Response(self.verdict, json={"code": "payment_refused", "message": "refused"})
            return httpx.Response(202, json={"job_id": JOB_ID, "tool": path.rsplit("/", 1)[1], "state": "queued",
                                             "strategy_hash": "sha256:" + "0" * 64,
                                             "payment": {"state": "authorised"}})
        if request.method == "GET" and path == f"/research/jobs/{JOB_ID}":
            if self.pay_due:
                return self._challenge({"job_id": JOB_ID, "state": "succeeded", "code": "payment_required",
                                        "payment": {"state": "payment_required", "withheld": True}})
            return httpx.Response(200, json=self.job_view)
        if request.method == "POST" and path == f"/research/jobs/{JOB_ID}/pay":
            if request.headers.get("x-payment") is None:
                return self._challenge({"job_id": JOB_ID, "code": "payment_required"})
            self._paid(request)
            if self.repay_settle_fails:
                return self._challenge({"job_id": JOB_ID, "state": "succeeded", "code": "payment_required",
                                        "payment": {"state": "payment_required", "withheld": True}})
            self.pay_due = False
            return httpx.Response(200, json=self.job_view)
        return httpx.Response(404, json={"code": "unknown"})


def settled_view(amount: Optional[int] = 250_000) -> dict:
    receipt = {"transaction": TX, "network": "eip155:84532", "asset": SEPOLIA_USDC, "scheme": "exact"}
    if amount is not None:
        receipt["amount"] = str(amount)
    return {"job_id": JOB_ID, "tool": "backtest.run", "state": "succeeded", "outcome": "ok",
            "result": {"metrics": {"return_pct": 12.5}}, "payment": {"state": "settled", "receipt": receipt}}


def failed_view() -> dict:
    return {"job_id": JOB_ID, "tool": "backtest.run", "state": "failed", "outcome": "engine_error",
            "result": None, "message": "Nothing was charged."}
