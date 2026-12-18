import os

os.environ.setdefault("PAYLINK_JWT_SECRET", "test-only-secret-value-with-more-than-32-chars")

from app.main import app


def register(client):
    r=client.post("/api/v1/auth/register",json={"full_name":"Test Customer","phone":"01000000000","email":"test@example.com","password":"very-secure-pass"})
    assert r.status_code==201, r.text
    return r.json()

def test_register_login_profile_and_wallet(client):
    register(client)
    login=client.post("/api/v1/auth/login",json={"phone":"01000000000","password":"very-secure-pass"})
    assert login.status_code==200
    token=login.json()["access_token"]; headers={"Authorization":f"Bearer {token}"}
    assert client.get("/api/v1/users/me",headers=headers).status_code==200
    summary=client.get("/api/v1/wallet",headers=headers)
    assert summary.status_code==200 and summary.json()["available_balance"]==0

def test_duplicate_registration_and_bad_login(client):
    register(client)
    assert client.post("/api/v1/auth/register",json={"full_name":"Test Customer","phone":"01000000000","password":"very-secure-pass"}).status_code==409
    assert client.post("/api/v1/auth/login",json={"phone":"01000000000","password":"wrong-password"}).status_code==401

def test_topup_ledger_and_idempotency(client):
    register(client); token=client.post("/api/v1/auth/login",json={"phone":"01000000000","password":"very-secure-pass"}).json()["access_token"]
    headers={"Authorization":f"Bearer {token}","Idempotency-Key":"topup-001"}
    first=client.post("/api/v1/wallet/top-ups",json={"amount":"100.00"},headers=headers)
    second=client.post("/api/v1/wallet/top-ups",json={"amount":"100.00"},headers=headers)
    assert first.status_code==201 and first.json()==second.json()
    summary=client.get("/api/v1/wallet",headers=headers).json()
    assert float(summary["available_balance"])==100.0
    assert len(client.get("/api/v1/wallet/transactions",headers=headers).json())==1

def test_auth_required_and_openapi(client):
    assert client.get("/api/v1/wallet").status_code==401
    spec=client.get("/openapi.json")
    assert spec.status_code==200 and "/api/v1/payments" in spec.json()["paths"]


def test_persisted_payment_and_duplicate_idempotency(client):
    from app.db.models import Biller, Service
    Session = app.state.TestSession
    with Session() as db:
        db.add(Biller(code="ELECTROCO", name="ElectroCo", integration_type="REST", status="ACTIVE"))
        db.flush()
        biller = db.query(Biller).filter_by(code="ELECTROCO").one()
        db.add(Service(biller_id=biller.id, name="Electricity", service_code="ELECTRICITY", category="ELECTRICITY", min_amount=5, max_amount=10000, required_fields=["customer_reference"]))
        db.commit()
    register(client)
    token=client.post("/api/v1/auth/login",json={"phone":"01000000000","password":"very-secure-pass"}).json()["access_token"]
    headers={"Authorization":f"Bearer {token}","Idempotency-Key":"funds-1"}
    assert client.post("/api/v1/wallet/top-ups",json={"amount":"100.00"},headers=headers).status_code==201
    payment_headers={"Authorization":f"Bearer {token}","Idempotency-Key":"pay-1"}
    payload={"biller_code":"ELECTROCO","service_code":"ELECTRICITY","customer_reference":"METER-123","amount":"50.00"}
    first=client.post("/api/v1/payments",json=payload,headers=payment_headers)
    second=client.post("/api/v1/payments",json=payload,headers=payment_headers)
    assert first.status_code==201 and first.json()["status"]=="COMPLETED"
    assert first.json()==second.json()
    from app.db.models import OutboxEvent
    with Session() as db:
        outcome_events=db.query(OutboxEvent).filter_by(aggregate_id=__import__("uuid").UUID(first.json()["id"]),event_type="payment.completed").all()
        assert len(outcome_events)==1
    wallet=client.get("/api/v1/wallet",headers=payment_headers).json()
    assert float(wallet["available_balance"])==47.5


def test_topupnet_callback_rejects_missing_or_invalid_signature(client, monkeypatch):
    monkeypatch.setenv("TOPUPNET_CALLBACK_SECRET", "t" * 32)
    body = b'{"id":"TN-UNTRUSTED","result":"success"}'
    assert client.post("/api/v1/callbacks/topupnet", content=body).status_code == 401
    assert client.post("/api/v1/callbacks/topupnet", content=body,
                       headers={"X-TopUpNet-Signature": "sha256=" + "0" * 64}).status_code == 401


def test_topupnet_callback_requires_configured_secret(client, monkeypatch):
    monkeypatch.delenv("TOPUPNET_CALLBACK_SECRET", raising=False)
    response = client.post("/api/v1/callbacks/topupnet", content=b'{"id":"x","result":"success"}',
                           headers={"X-TopUpNet-Signature": "sha256=" + "0" * 64})
    assert response.status_code == 401


def test_topupnet_callback_accepts_valid_hmac_signature_for_unknown_reference(client, monkeypatch):
    import hashlib
    import hmac

    from app.db.models import Biller
    monkeypatch.setenv("TOPUPNET_CALLBACK_SECRET", "t" * 32)
    Session = app.state.TestSession
    with Session() as db:
        db.add(Biller(code="TOPUPNET", name="TopUpNet", integration_type="REST", status="ACTIVE"))
        db.commit()
    body = b'{"id":"TN-UNKNOWN","result":"success"}'
    signature = "sha256=" + hmac.new(b"t" * 32, body, hashlib.sha256).hexdigest()
    response = client.post("/api/v1/callbacks/topupnet", content=body,
                           headers={"X-TopUpNet-Signature": signature})
    assert response.status_code == 200
    assert response.json() == {"accepted": True, "duplicate": True}


def test_live_electroco_bill_inquiry_uses_biller_amount(client):
    from app.db.models import Biller, Service
    Session = app.state.TestSession
    with Session() as db:
        biller = Biller(code="ELECTROCO", name="ElectroCo", integration_type="REST", status="ACTIVE")
        db.add(biller); db.flush()
        db.add(Service(biller_id=biller.id, name="Electricity", service_code="ELECTRICITY",
                       category="ELECTRICITY", min_amount=5, max_amount=10000,
                       required_fields=["customer_reference"]))
        db.commit()
    register(client)
    token = client.post("/api/v1/auth/login", json={
        "phone":"01000000000", "password":"very-secure-pass"
    }).json()["access_token"]
    response = client.post("/api/v1/inquiries", headers={"Authorization":f"Bearer {token}"},
                           json={"biller_code":"ELECTROCO","service_code":"ELECTRICITY",
                                 "customer_reference":"METER-123"})
    assert response.status_code == 201, response.text
    from decimal import Decimal
    assert Decimal(str(response.json()["bill_amount"])) == Decimal("350.00")
    assert Decimal(str(response.json()["fee_amount"])) == Decimal("2.50")
    assert Decimal(str(response.json()["total_amount"])) == Decimal("352.50")


def test_live_aquaco_bill_inquiry_uses_biller_amount(client):
    from app.db.models import Biller, Service
    Session = app.state.TestSession
    with Session() as db:
        biller = Biller(code="AQUACO", name="AquaCo", integration_type="SOAP_XML", status="ACTIVE")
        db.add(biller); db.flush()
        db.add(Service(biller_id=biller.id, name="Water", service_code="WATER",
                       category="WATER", min_amount=5, max_amount=10000,
                       required_fields=["customer_reference"]))
        db.commit()
    register(client)
    token = client.post("/api/v1/auth/login", json={
        "phone":"01000000000", "password":"very-secure-pass"
    }).json()["access_token"]
    response = client.post("/api/v1/inquiries", headers={"Authorization":f"Bearer {token}"},
                           json={"biller_code":"AQUACO","service_code":"WATER",
                                 "customer_reference":"WATER-123"})
    assert response.status_code == 201, response.text
    from decimal import Decimal
    assert Decimal(str(response.json()["bill_amount"])) == Decimal("125.50")
    assert Decimal(str(response.json()["fee_amount"])) == Decimal("2.50")
    assert Decimal(str(response.json()["total_amount"])) == Decimal("128.00")


def test_live_bill_inquiry_returns_not_found_for_unknown_meter(client):
    from app.db.models import Biller, Service
    Session = app.state.TestSession
    with Session() as db:
        biller = Biller(code="ELECTROCO", name="ElectroCo", integration_type="REST", status="ACTIVE")
        db.add(biller); db.flush()
        db.add(Service(biller_id=biller.id, name="Electricity", service_code="ELECTRICITY",
                       category="ELECTRICITY", min_amount=5, max_amount=10000,
                       required_fields=["customer_reference"]))
        db.commit()
    register(client)
    token = client.post("/api/v1/auth/login", json={
        "phone":"01000000000", "password":"very-secure-pass"
    }).json()["access_token"]
    response = client.post("/api/v1/inquiries", headers={"Authorization":f"Bearer {token}"},
                           json={"biller_code":"ELECTROCO","service_code":"ELECTRICITY",
                                 "customer_reference":"UNKNOWN-METER"})
    assert response.status_code == 404


def test_concurrent_duplicate_key_returns_first_result_instead_of_500(client, monkeypatch):
    """Two requests with one Idempotency-Key race: the loser must replay the winner's result."""
    from app.api import router as router_module
    from app.db.models import Biller, Service
    Session = app.state.TestSession
    with Session() as db:
        db.add(Biller(code="ELECTROCO", name="ElectroCo", integration_type="REST", status="ACTIVE"))
        db.flush()
        biller = db.query(Biller).filter_by(code="ELECTROCO").one()
        db.add(Service(biller_id=biller.id, name="Electricity", service_code="ELECTRICITY", category="ELECTRICITY", min_amount=5, max_amount=10000, required_fields=["customer_reference"]))
        db.commit()
    register(client)
    token = client.post("/api/v1/auth/login", json={"phone": "01000000000", "password": "very-secure-pass"}).json()["access_token"]
    client.post("/api/v1/wallet/top-ups", json={"amount": "500.00"}, headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fund"})
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "race-1"}
    payload = {"biller_code": "ELECTROCO", "service_code": "ELECTRICITY", "customer_reference": "METER-123", "amount": "50.00"}
    first = client.post("/api/v1/payments", json=payload, headers=headers)
    assert first.status_code == 201

    # Simulate the race: the loser's first lookup finds nothing (the winner had not committed yet).
    real_lookup, calls = router_module._idempotent_replay, []

    def lookup_missed_the_winner(*args, **kwargs):
        calls.append(1)
        return None if len(calls) == 1 else real_lookup(*args, **kwargs)

    monkeypatch.setattr(router_module, "_idempotent_replay", lookup_missed_the_winner)
    loser = client.post("/api/v1/payments", json=payload, headers=headers)
    assert loser.status_code == 201 and loser.json() == first.json()
    assert float(client.get("/api/v1/wallet", headers=headers).json()["available_balance"]) == 447.5  # charged once
