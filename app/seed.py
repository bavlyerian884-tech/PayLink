"""Idempotent seed data, run by the one-shot ``migrate`` service after the migrations.

* Biller catalog: ElectroCo, AquaCo, TopUpNet (NetCo is batch-only and stays disabled).
* Business-rule configuration rows (limits, commission) so an admin can edit them at runtime.
* Demo staff accounts (admin, support, agent) ONLY when PAYLINK_SEED_DEMO_USERS=true and a
  password is configured. Never enable this in a real deployment.

Running it twice changes nothing.
"""

import logging
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import hash_password
from app.core.config import BusinessRules
from app.db.models import Agent, Biller, Service, SystemConfig, User, Wallet
from app.db.session import session_scope

log = logging.getLogger("paylink.seed")

CATALOG = [
    # code, name, integration type, status, [(service code, name, category, required fields)]
    ("ELECTROCO", "ElectroCo", "REST_JSON", "ACTIVE", [("ELECTRICITY", "Electricity bill", "ELECTRICITY", ["customer_reference"])]),
    ("AQUACO", "AquaCo", "SOAP_XML", "ACTIVE", [("WATER", "Water bill", "WATER", ["customer_reference"])]),
    ("TOPUPNET", "TopUpNet", "REST_ASYNC", "ACTIVE", [("MOBILE", "Mobile top-up", "MOBILE", ["customer_reference"])]),
    ("NETCO", "NetCo", "BATCH_CSV", "DISABLED", [("INTERNET", "Internet bill", "INTERNET", ["customer_reference"])]),
]

DEMO_USERS = [
    ("ADMIN", "PayLink Admin", "01000000001", "admin@paylink.local"),
    ("SUPPORT", "PayLink Support", "01000000002", "support@paylink.local"),
    ("AGENT", "Demo Agent", "01000000003", "agent@paylink.local"),
]


def seed_catalog(db: Session) -> None:
    rules = BusinessRules()
    for code, name, integration, status, services in CATALOG:
        biller = db.scalar(select(Biller).where(Biller.code == code))
        if biller is None:
            biller = Biller(code=code, name=name, integration_type=integration, status=status)
            db.add(biller)
            db.flush()
        for service_code, service_name, category, fields in services:
            exists = db.scalar(select(Service).where(
                Service.biller_id == biller.id, Service.service_code == service_code))
            if exists is None:
                db.add(Service(biller_id=biller.id, name=service_name, service_code=service_code,
                               category=category, min_amount=rules.min_single_payment,
                               max_amount=rules.max_single_payment, required_fields=fields))
    defaults = {
        "daily_limit_basic": str(rules.daily_limit_basic),
        "daily_limit_verified": str(rules.daily_limit_verified),
        "min_single_payment": str(rules.min_single_payment),
        "max_single_payment": str(rules.max_single_payment),
        "agent_commission_percent": str(rules.agent_commission_percent),
    }
    for key, value in defaults.items():
        if db.get(SystemConfig, key) is None:
            db.add(SystemConfig(config_key=key, config_value=value))


def seed_demo_users(db: Session, password: str) -> None:
    for role, name, phone, email in DEMO_USERS:
        if db.scalar(select(User).where(User.phone == phone)):
            continue
        user = User(full_name=name, phone=phone, email=email, role=role,
                    password_hash=hash_password(password), verification_level="VERIFIED")
        db.add(user)
        db.flush()
        db.add(Wallet(user=user, currency="EGP"))
        if role == "AGENT":
            db.add(Agent(user=user, agent_code="AG-DEMO"))


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    with session_scope() as db:
        seed_catalog(db)
        password = os.getenv("PAYLINK_DEMO_PASSWORD", "")
        if os.getenv("PAYLINK_SEED_DEMO_USERS", "false").lower() == "true":
            if len(password) < 12:
                raise SystemExit("PAYLINK_DEMO_PASSWORD must be at least 12 characters")
            seed_demo_users(db, password)
            log.info("demo staff accounts ensured: %s", [u[2] for u in DEMO_USERS])
    log.info("seed complete")


if __name__ == "__main__":
    main()
