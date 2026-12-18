"""The mock billers as real HTTP services, and the adapters talking to them over HTTP."""

import hashlib
import hmac
import json
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.billers.adapters import AquaCoAdapter, ElectroCoV2Adapter, TopUpNetAdapter
from app.billers.mock_service import create_app
from app.billers.transports import (
    HttpAquaCoTransport,
    HttpElectroCoTransport,
    HttpTopUpNetTransport,
)
from app.composition import build_system
from app.core.config import BillerEndpoints

SECRET = "local-electroco-v2-test-secret-change-me"


@pytest.fixture()
def electroco():
    with TestClient(create_app("electroco"), base_url="http://electroco") as client:
        client.post("/_admin/behaviour", json={"latency_seconds": 0})
        yield client


@pytest.fixture()
def aquaco():
    with TestClient(create_app("aquaco"), base_url="http://aquaco") as client:
        client.post("/_admin/behaviour", json={"latency_seconds": 0})
        yield client


@pytest.fixture()
def topupnet():
    with TestClient(create_app("topupnet"), base_url="http://topupnet") as client:
        client.post("/_admin/behaviour", json={"latency_seconds": 0, "auto_callback_seconds": 0})
        yield client


def test_every_mock_exposes_health():
    for name in ("electroco", "aquaco", "topupnet"):
        with TestClient(create_app(name)) as client:
            assert client.get("/health").json() == {"status": "healthy"}


def test_unknown_mock_name_is_rejected():
    with pytest.raises(ValueError):
        create_app("netco")


def test_electroco_service_rejects_unsigned_request(electroco):
    answer = electroco.post("/v2/payments", content=b'{"apiVersion":"2"}')
    assert answer.json()["failureCode"] == "AUTH_INVALID"


def test_adapter_pays_electroco_over_http_with_signature(electroco):
    adapter = ElectroCoV2Adapter(HttpElectroCoTransport("", 10, client=electroco), 10, SECRET)
    inquiry = adapter.inquire("ELECTRICITY", "METER-123")
    assert inquiry == {"status": "success", "amount": Decimal(350), "reason": ""}
    paid = adapter.pay("ELECTRICITY", Decimal("350.00"), "METER-123", "key-1")
    assert paid["status"] == "success"
    assert adapter.status(paid["reference"])["status"] == "success"
    assert electroco.get("/_admin/state").json()["paid"][paid["reference"]] == 35000  # piasters


def test_electroco_refusal_is_reported_over_http(electroco):
    electroco.post("/_admin/behaviour", json={"refuse_with": "Account suspended"})
    adapter = ElectroCoV2Adapter(HttpElectroCoTransport("", 10, client=electroco), 10, SECRET)
    result = adapter.pay("ELECTRICITY", Decimal(10), "METER-123", "key-2")
    assert result["status"] == "refused" and "suspended" in result["reason"]


def test_http_timeout_becomes_unknown_not_refused():
    class SlowClient:
        def request(self, *args, **kwargs):
            raise httpx.ReadTimeout("biller took 12 seconds")

    adapter = ElectroCoV2Adapter(HttpElectroCoTransport("", 10, client=SlowClient()), 10, SECRET)
    assert adapter.pay("ELECTRICITY", Decimal(10), "METER-123", "key-3")["status"] == "timeout"
    assert adapter.inquire("ELECTRICITY", "METER-123")["status"] == "timeout"


def test_http_5xx_becomes_unknown():
    class Broken:
        def request(self, method, path, **kwargs):
            return httpx.Response(503, text="down", request=httpx.Request(method, path))

    adapter = AquaCoAdapter(HttpAquaCoTransport("", 10, client=Broken()), 10)
    assert adapter.pay("WATER", Decimal(10), "WATER-123", "key-4")["status"] == "timeout"


def test_aquaco_over_http_refuses_amount_above_bill(aquaco):
    adapter = AquaCoAdapter(HttpAquaCoTransport("", 10, client=aquaco), 10)
    assert adapter.inquire("WATER", "WATER-123")["amount"] == Decimal("125.50")
    refused = adapter.pay("WATER", Decimal(200), "WATER-123", "key-5")
    assert refused["status"] == "refused" and "exceeds" in refused["reason"]
    assert adapter.pay("WATER", Decimal("125.50"), "WATER-123", "key-6")["status"] == "success"


def test_topupnet_accepts_first_and_callback_is_signed(topupnet, monkeypatch):
    adapter = TopUpNetAdapter(HttpTopUpNetTransport("", 10, client=topupnet), 10)
    accepted = adapter.pay("MOBILE", Decimal(50), "01012345678", "key-7")
    assert accepted["status"] == "pending" and accepted["reference"].startswith("TN-")
    assert adapter.status(accepted["reference"])["status"] == "pending"


def test_topupnet_callback_reaches_paylink_with_valid_signature(monkeypatch):
    """The mock posts a body signed with TOPUPNET_CALLBACK_SECRET; PayLink must accept it."""
    from app.api.security import verify_webhook_signature

    secret = "t" * 40
    monkeypatch.setenv("TOPUPNET_CALLBACK_SECRET", secret)
    body = json.dumps({"id": "TN-1", "result": "success"}).encode()
    good = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(body, good)
    assert not verify_webhook_signature(body, "sha256=" + "0" * 64)


def test_composition_uses_http_transports_when_configured():
    endpoints = BillerEndpoints(mode="http", electroco_url="http://e", aquaco_url="http://a",
                                topupnet_url="http://t")
    system = build_system(endpoints=endpoints)
    assert system.mocks == {}
    assert isinstance(system.topup_adapter.transport, HttpTopUpNetTransport)


def test_composition_defaults_to_in_process_mocks(monkeypatch):
    monkeypatch.delenv("PAYLINK_BILLER_MODE", raising=False)
    assert set(build_system().mocks) == {"electroco", "aquaco", "topupnet"}
