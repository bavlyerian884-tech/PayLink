"""Deterministic recovery tests using isolated SQLite test data, not production services."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import Biller, Notification, OutboxEvent, Payment, Service, User, Wallet
from app.workers.outbox import OutboxWorker


def test_expired_outbox_lease_is_reclaimed_after_worker_interruption():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as db:
            user = User(full_name="Recovery User", phone="01099990001")
            wallet = Wallet(user=user)
            biller = Biller(name="ElectroCo", code="ELECTROCO", integration_type="REST")
            service = Service(biller=biller, name="Electricity", service_code="ELECTRICITY",
                              category="ELECTRICITY", min_amount=5, max_amount=10000)
            payment = Payment(user=user, wallet=wallet, service=service, amount=50,
                              fee_amount=2.5, total_amount=52.5, customer_reference="METER-REC",
                              status="COMPLETED")
            db.add_all([user, biller, payment]); db.flush()
            event = OutboxEvent(event_key=f"payment:{payment.id}:COMPLETED", event_type="payment.completed",
                aggregate_id=payment.id, payload={"user_id": str(user.id), "amount": "50.00",
                "biller_code": "ELECTROCO"}, status="PROCESSING", attempts=1,
                available_at=datetime.now(UTC)-timedelta(minutes=5),
                locked_until=datetime.now(UTC)-timedelta(seconds=1), locked_by="crashed-worker")
            db.add(event); db.commit()
            assert OutboxWorker().run_once(db) == 1
            db.refresh(event)
            assert event.status == "PROCESSED"
            assert event.locked_until is None and event.locked_by is None
            notifications = db.scalars(select(Notification).where(Notification.payment_id == payment.id)).all()
            assert len(notifications) == 2
            event.status = "PENDING"; db.commit()
            assert OutboxWorker().run_once(db) == 1
            assert len(db.scalars(select(Notification).where(Notification.payment_id == payment.id)).all()) == 2
    finally:
        engine.dispose()
