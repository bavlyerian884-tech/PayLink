from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import (
    Agent,
    AgentCommission,
    AuditLog,
    Biller,
    FeePolicy,
    IdempotencyRecord,
    LedgerEntry,
    Notification,
    NotificationAttempt,
    Payment,
    PaymentAttempt,
    PaymentEvent,
    Promotion,
    ReconciliationItem,
    ReconciliationRun,
    RefundRequest,
    Service,
    SystemConfig,
    User,
    Wallet,
)


@pytest.fixture
def db_engine():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_schema_has_at_least_ten_meaningful_tables_and_no_balance_cache(db_engine):
    inspector = inspect(db_engine)
    names = set(inspector.get_table_names())
    assert len(names) >= 23
    assert {"users", "wallets", "ledger_entries", "payments", "billers", "services",
            "fee_policies", "promotions", "payment_events", "audit_logs",
            "notifications", "reconciliation_runs", "reconciliation_items"} <= names
    assert "available_balance" not in {c["name"] for c in inspector.get_columns("wallets")}
    assert "held_balance" not in {c["name"] for c in inspector.get_columns("wallets")}


def test_user_wallet_catalog_payment_relationships_and_exact_money(db_engine):
    with Session(db_engine) as session:
        user = User(full_name="Sara Example", phone="01000000000", role="CUSTOMER")
        wallet = Wallet(currency="EGP", status="ACTIVE")
        user.wallet = wallet
        biller = Biller(name="ElectroCo", code="ELECTROCO", integration_type="REST_JSON")
        service = Service(name="Electricity", service_code="ELECTRICITY", category="ELECTRICITY",
                          min_amount=Decimal("5.00"), max_amount=Decimal("10000.00"),
                          required_fields=["meter_number"])
        biller.services.append(service)
        session.add_all([user, biller])
        session.flush()

        payment = Payment(user=user, wallet=wallet, service=service, amount=Decimal("350.00"),
                          fee_amount=Decimal("2.50"), total_amount=Decimal("352.50"),
                          customer_reference="METER-123", status="INITIATED")
        payment.events.append(PaymentEvent(from_status=None, to_status="INITIATED", reason="Created"))
        payment.attempts.append(PaymentAttempt(attempt_number=1, started_at=datetime.now(UTC)))
        payment.ledger_entries.append(LedgerEntry(wallet=wallet, entry_type="HOLD", bucket="HELD",
                                                  amount=Decimal("352.50"), reference="PAY-001"))
        session.add(payment)
        session.commit()

        loaded = session.get(User, user.id)
        assert loaded.wallet.id == wallet.id
        assert loaded.wallet.ledger_entries[0].amount == Decimal("352.50")
        assert loaded.payments[0].total_amount == Decimal("352.50")
        assert loaded.payments[0].events[0].to_status == "INITIATED"
        assert loaded.payments[0].attempts[0].attempt_number == 1
        assert loaded.wallet.ledger_entries[0].amount.as_tuple().exponent == -2


def test_financial_audit_notification_and_reconciliation_relationships(db_engine):
    with Session(db_engine) as session:
        user = User(full_name="Agent User", phone="01000000001", role="AGENT")
        user.agent = Agent(agent_code="AG-001", status="ACTIVE")
        user.wallet = Wallet(currency="EGP")
        biller = Biller(name="AquaCo", code="AQUACO", integration_type="SOAP_XML")
        service = Service(name="Water", service_code="WATER", category="WATER",
                          min_amount=Decimal(5), max_amount=Decimal(10000))
        biller.services.append(service)
        session.add_all([user, biller])
        session.flush()

        policy = FeePolicy(service=service, fee_type="FIXED", fixed_amount=Decimal("2.50"),
                           effective_from=datetime(2026, 1, 1, tzinfo=UTC))
        promo = Promotion(biller=biller, name="Winter", start_at=datetime(2026, 1, 1, tzinfo=UTC),
                          end_at=datetime(2026, 2, 1, tzinfo=UTC))
        audit = AuditLog(actor=user, action="ACCOUNT_CREATED", entity_type="USER",
                         entity_id=user.id, reason="Registration")
        config = SystemConfig(config_key="daily_limit_basic", config_value="5000", updater=user)
        run = ReconciliationRun(biller=biller, file_name="aqua.csv", started_at=datetime.now(UTC))
        run.items.append(ReconciliationItem(amount=Decimal("50.00"), difference_type="MISSING_IN_PAYLINK"))
        session.add_all([policy, promo, audit, config, run])
        session.flush()

        notification = Notification(user=user, channel="SMS", message="Paid", status="PENDING")
        notification.attempts.append(NotificationAttempt(attempt_number=1,
                                                         attempted_at=datetime.now(UTC),
                                                         result="FAILED", error_message="Provider down"))
        session.add(notification)
        session.commit()

        assert policy.service.biller.code == "AQUACO"
        assert promo.biller.services[0].service_code == "WATER"
        assert audit.actor.phone == user.phone
        assert config.updater.id == user.id
        assert run.items[0].amount == Decimal("50.00")
        assert notification.attempts[0].result == "FAILED"


def test_idempotency_and_agent_commission_are_linked(db_engine):
    with Session(db_engine) as session:
        customer = User(full_name="Customer", phone="01000000002")
        customer.wallet = Wallet()
        agent_user = User(full_name="Agent", phone="01000000003", role="AGENT")
        agent_user.wallet = Wallet()
        agent_user.agent = Agent(agent_code="AG-002")
        biller = Biller(name="ElectroCo", code="ELECTROCO", integration_type="REST_JSON")
        service = Service(name="Electricity", service_code="ELEC", category="ELECTRICITY",
                          min_amount=Decimal(5), max_amount=Decimal(10000))
        biller.services.append(service)
        session.add_all([customer, agent_user, biller])
        session.flush()
        payment = Payment(user=customer, wallet=customer.wallet, service=service, agent=agent_user.agent,
                          amount=Decimal(100), fee_amount=Decimal("2.50"), total_amount=Decimal("102.50"),
                          customer_reference="M-2", status="COMPLETED")
        session.add(payment)
        session.flush()
        idem = IdempotencyRecord(user_id=customer.id, payment=payment, operation="CREATE_PAYMENT",
                                 idempotency_key="key-1", request_hash="abc")
        commission = AgentCommission(agent=agent_user.agent, payment=payment, wallet=agent_user.wallet,
                                     fee_amount=Decimal("2.50"), commission_rate=Decimal("40.0000"),
                                     commission_amount=Decimal("1.00"))
        session.add_all([idem, commission])
        session.commit()
        assert payment.idempotency_records[0].idempotency_key == "key-1"
        assert payment.agent.commissions[0].commission_amount == Decimal("1.00")


def test_refund_request_supports_customer_and_reviewer_roles(db_engine):
    with Session(db_engine) as session:
        customer = User(full_name="Customer", phone="01000000004")
        reviewer = User(full_name="Support", phone="01000000005", role="SUPPORT")
        customer.wallet = Wallet()
        biller = Biller(name="TopUpNet", code="TOPUPNET", integration_type="REST_JSON")
        service = Service(name="Mobile", service_code="MOBILE", category="MOBILE",
                          min_amount=Decimal(5), max_amount=Decimal(10000))
        biller.services.append(service)
        session.add_all([customer, reviewer, biller])
        session.flush()
        payment = Payment(user=customer, wallet=customer.wallet, service=service,
                          amount=Decimal(20), fee_amount=Decimal(1), total_amount=Decimal(21),
                          customer_reference="01000000000", status="COMPLETED")
        session.add(payment)
        session.flush()
        refund = RefundRequest(payment=payment, customer=customer, reviewer=reviewer,
                               amount=Decimal(21), reason="Customer request", status="APPROVED")
        session.add(refund)
        session.commit()
        assert refund.customer.id == customer.id
        assert refund.reviewer.id == reviewer.id
        assert refund.payment.id == payment.id
