"""FR-2: an admin can upgrade a customer to VERIFIED, which raises the daily payment limit."""

import pytest

from app.api.security import hash_password
from app.db.models import AuditLog, Biller, Service, User
from app.main import app
from tests.test_api import register


def _login(client, phone, password):
    token = client.post("/api/v1/auth/login", json={"phone": phone, "password": password}).json()
    return {"Authorization": f"Bearer {token['access_token']}"}


@pytest.fixture()
def admin_headers(client):
    with app.state.TestSession() as db:
        db.add(User(full_name="Admin", phone="01099999999", role="ADMIN",
                    password_hash=hash_password("admin-secure-pass")))
        db.add(Biller(code="ELECTROCO", name="ElectroCo", integration_type="REST", status="ACTIVE"))
        db.flush()
        biller = db.query(Biller).filter_by(code="ELECTROCO").one()
        db.add(Service(biller_id=biller.id, name="Electricity", service_code="ELECTRICITY",
                       category="ELECTRICITY", min_amount=5, max_amount=10000,
                       required_fields=["customer_reference"]))
        db.commit()
    return _login(client, "01099999999", "admin-secure-pass")


def _pay(client, headers, key, amount):
    return client.post("/api/v1/payments", headers={**headers, "Idempotency-Key": key}, json={
        "biller_code": "ELECTROCO", "service_code": "ELECTRICITY",
        "customer_reference": "METER-123", "amount": amount})


def test_verified_upgrade_raises_the_daily_limit(client, admin_headers):
    customer = register(client)
    headers = _login(client, "01000000000", "very-secure-pass")
    client.post("/api/v1/wallet/top-ups", json={"amount": "9000.00"},
                headers={**headers, "Idempotency-Key": "fund"})
    assert _pay(client, headers, "p1", "4000.00").status_code == 201
    over = _pay(client, headers, "p2", "2000.00")           # 6,000 > basic limit of 5,000
    assert over.status_code == 422 and "Daily payment limit" in over.json()["error"]["message"]

    upgrade = client.post(f"/api/v1/admin/users/{customer['id']}/verification", headers=admin_headers,
                          json={"level": "VERIFIED", "reason": "ID document checked"})
    assert upgrade.status_code == 200
    assert upgrade.json()["previous_level"] == "BASIC" and upgrade.json()["verification_level"] == "VERIFIED"
    assert client.get("/api/v1/users/me", headers=headers).json()["verification_level"] == "VERIFIED"
    assert _pay(client, headers, "p3", "2000.00").status_code == 201   # now within 30,000

    with app.state.TestSession() as db:
        audit = db.query(AuditLog).filter_by(action="user.verification_changed").one()
        assert audit.reason == "ID document checked" and audit.actor_user_id is not None


def test_only_admin_can_change_verification(client, admin_headers):
    customer = register(client)
    headers = _login(client, "01000000000", "very-secure-pass")
    denied = client.post(f"/api/v1/admin/users/{customer['id']}/verification", headers=headers,
                         json={"level": "VERIFIED", "reason": "self-service attempt"})
    assert denied.status_code == 403


def test_verification_validates_input_and_target(client, admin_headers):
    customer = register(client)
    bad_level = client.post(f"/api/v1/admin/users/{customer['id']}/verification", headers=admin_headers,
                            json={"level": "GOLD", "reason": "not a level"})
    assert bad_level.status_code == 422
    missing = client.post("/api/v1/admin/users/00000000-0000-0000-0000-000000000001/verification",
                          headers=admin_headers, json={"level": "VERIFIED", "reason": "unknown user"})
    assert missing.status_code == 404
