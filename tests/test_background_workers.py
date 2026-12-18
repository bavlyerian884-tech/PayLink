from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.outbox import enqueue_event
from app.db.base import Base
from app.db.models import (
    Biller,
    LedgerEntry,
    Notification,
    NotificationAttempt,
    OutboxEvent,
    Payment,
    ReconciliationRun,
    Service,
    User,
    Wallet,
)
from app.workers.notifications import NotificationWorker
from app.workers.outbox import OutboxWorker
from app.workers.payment_retries import PaymentRetryWorker
from app.workers.reconciliation import ReconciliationWorker


@pytest.fixture
def db():
    engine=create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()

def seed_payment(db, status="COMPLETED", reference="BILL-1"):
    user=User(full_name="Test",phone="01012345678"); wallet=Wallet(user=user)
    biller=Biller(name="ElectroCo",code="ELECTROCO",integration_type="REST")
    service=Service(biller=biller,name="Electricity",service_code="ELECTRICITY",category="ELECTRICITY",min_amount=Decimal(5),max_amount=Decimal(10000))
    payment=Payment(user=user,wallet=wallet,service=service,amount=Decimal(50),fee_amount=Decimal("2.50"),total_amount=Decimal("52.50"),customer_reference="METER",biller_reference=reference,status=status)
    db.add_all([user,biller,payment]); db.flush()
    return user,wallet,biller,service,payment

def test_outbox_event_is_atomic_and_duplicate_safe(db):
    user, wallet, biller, service, payment=seed_payment(db)
    enqueue_event(db,event_key=f"payment:{payment.id}:COMPLETED",event_type="payment.completed",aggregate_id=payment.id,
                  payload={"user_id":str(user.id),"amount":"50.00","biller_code":"ELECTROCO"})
    enqueue_event(db,event_key=f"payment:{payment.id}:COMPLETED",event_type="payment.completed",aggregate_id=payment.id,
                  payload={"user_id":str(user.id),"amount":"50.00","biller_code":"ELECTROCO"})
    db.commit()
    assert db.scalar(select(OutboxEvent).where(OutboxEvent.aggregate_id==payment.id)) is not None
    assert db.scalar(select(OutboxEvent).where(OutboxEvent.aggregate_id==payment.id).with_for_update()).event_key.endswith("COMPLETED")

def test_outbox_dispatch_is_idempotent_under_duplicate_delivery(db):
    user, wallet, biller, service, payment=seed_payment(db)
    enqueue_event(db,event_key=f"payment:{payment.id}:COMPLETED",event_type="payment.completed",aggregate_id=payment.id,
                  payload={"user_id":str(user.id),"amount":"50.00","biller_code":"ELECTROCO"})
    db.commit(); worker=OutboxWorker()
    assert worker.run_once(db)==1
    event=db.scalar(select(OutboxEvent)); event.status="PENDING"; db.commit()
    assert worker.run_once(db)==1
    assert db.scalar(select(Notification).where(Notification.payment_id==payment.id)).idempotency_key.endswith((":SMS", ":PUSH"))
    assert len(db.scalars(select(Notification).where(Notification.payment_id==payment.id)).all())==2

class FailingProvider:
    name="SMS"
    def __init__(self, failures): self.failures=failures; self.calls=0
    def send(self, recipient, message):
        self.calls+=1
        if self.calls <= self.failures: raise ConnectionError("provider unavailable")

def test_notification_retries_then_marks_undelivered(db):
    user, wallet, biller, service, payment=seed_payment(db)
    item=Notification(user_id=user.id,payment_id=payment.id,channel="SMS",message="paid",status="PENDING",idempotency_key="evt:sms")
    db.add(item); db.commit()
    provider=FailingProvider(4); worker=NotificationWorker({"SMS":provider})
    for attempt in range(4):
        item.next_attempt_at=None; db.commit(); assert worker.run_once(db)==1
    db.refresh(item)
    assert item.status=="UNDELIVERED" and item.retry_count==4
    assert len(db.scalars(select(NotificationAttempt).where(NotificationAttempt.notification_id==item.id)).all())==4

def test_unknown_payment_requery_success_captures_held_funds_and_emits_event(db):
    user,wallet,biller,service,payment=seed_payment(db,status="UNKNOWN")
    payment.unknown_since=datetime.now(UTC)-timedelta(minutes=10)
    payment.next_requery_at=datetime.now(UTC)-timedelta(seconds=1)
    db.add(LedgerEntry(wallet_id=wallet.id,payment_id=payment.id,entry_type="HOLD",bucket="HELD",amount=payment.total_amount,reference=str(payment.id)))
    db.commit()
    class Gateway:
        def status(self,*args): return {"status":"success"}
    assert PaymentRetryWorker(Gateway()).run_once(db)==1
    db.refresh(payment)
    assert payment.status=="COMPLETED"
    assert db.scalar(select(OutboxEvent).where(OutboxEvent.event_type=="payment.completed")) is not None
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.entry_type=="CAPTURE")) is not None

def test_unknown_payment_retry_failure_keeps_unknown_for_reconciliation(db):
    user,wallet,biller,service,payment=seed_payment(db,status="UNKNOWN")
    payment.unknown_since=datetime.now(UTC)-timedelta(minutes=30); payment.requery_attempts=2
    payment.next_requery_at=datetime.now(UTC)-timedelta(seconds=1); db.commit()
    class Gateway:
        def status(self,*args): return {"status":"pending","reason":"still processing"}
    PaymentRetryWorker(Gateway()).run_once(db); db.refresh(payment)
    assert payment.status=="UNKNOWN" and payment.requery_attempts==3 and payment.next_requery_at is None

def test_reconciliation_persists_match_and_difference_report(db,tmp_path,monkeypatch):
    user,wallet,biller,service,payment=seed_payment(db,status="COMPLETED")
    db.add(LedgerEntry(wallet_id=wallet.id,payment_id=payment.id,entry_type="CAPTURE",bucket="AVAILABLE",amount=payment.total_amount,reference=str(payment.id)))
    db.commit()
    source=tmp_path/"ELECTROCO_2026-12-17.csv"
    source.write_text("biller_reference,amount,status\nBILL-1,50.00,paid\nMISSING-2,10.00,paid\n",encoding="utf-8")
    reports=tmp_path/"reports"; monkeypatch.setenv("PAYLINK_RECONCILIATION_REPORT_DIR",str(reports))
    result=ReconciliationWorker(tmp_path).run_file(db,source)
    assert result["status"]=="COMPLETED" and result["items"]==2
    run=db.scalar(select(ReconciliationRun).where(ReconciliationRun.file_name==source.name))
    assert len(run.items)==2
    assert any(i.difference_type=="MISSING_IN_PAYLINK" for i in run.items)
    assert (reports/"ELECTROCO_2026-12-17.report.json").exists()
    assert ReconciliationWorker(tmp_path).run_file(db,source)["status"]=="ALREADY_PROCESSED"


def test_outbox_rollback_does_not_leave_event(db):
    user, wallet, biller, service, payment = seed_payment(db)
    try:
        enqueue_event(db,event_key="rollback-event",event_type="payment.completed",aggregate_id=payment.id,
                      payload={"user_id":str(user.id)})
        raise RuntimeError("simulate transaction failure")
    except RuntimeError:
        db.rollback()
    assert db.scalar(select(OutboxEvent).where(OutboxEvent.event_key=="rollback-event")) is None


def test_outbox_failed_consumer_is_not_discarded_and_can_recover(db):
    user, wallet, biller, service, payment = seed_payment(db)
    enqueue_event(db,event_key="bad-event",event_type="payment.completed",aggregate_id=payment.id,payload={})
    db.commit(); worker=OutboxWorker()
    assert worker.run_once(db)==0
    event=db.scalar(select(OutboxEvent).where(OutboxEvent.event_key=="bad-event"))
    assert event.status=="PENDING" and event.attempts==1 and event.last_error
    event.payload={"user_id":str(user.id),"amount":"50.00","biller_code":"ELECTROCO"}; event.available_at=datetime.now(UTC)-timedelta(seconds=1); db.commit()
    assert worker.run_once(db)==1
    db.refresh(event); assert event.status=="PROCESSED"


def test_daily_reconciliation_waits_for_files_and_runs_once(db,tmp_path,monkeypatch):
    from app.db.models import SystemConfig
    seed_payment(db)
    db.commit()
    monkeypatch.setenv("PAYLINK_RECONCILIATION_UTC_HOUR","1")
    worker=ReconciliationWorker(tmp_path)
    after_hour=datetime(2026,12,17,2,tzinfo=UTC)
    assert worker.run_daily_if_due(db,after_hour)==0
    assert db.get(SystemConfig,"worker.reconciliation.last_run_date") is None
    (tmp_path/"ELECTROCO_2026-12-16.csv").write_text("biller_reference,amount,status\n",encoding="utf-8")
    assert worker.run_daily_if_due(db,after_hour)==1
    assert worker.run_daily_if_due(db,after_hour)==0


def test_unknown_payment_refusal_releases_hold_and_ends_refunded(db):
    user,wallet,biller,service,payment=seed_payment(db,status="UNKNOWN")
    payment.unknown_since=datetime.now(UTC)-timedelta(minutes=5)
    payment.next_requery_at=datetime.now(UTC)-timedelta(seconds=1)
    db.add(LedgerEntry(wallet_id=wallet.id,payment_id=payment.id,entry_type="HOLD",bucket="HELD",amount=payment.total_amount,reference=str(payment.id)))
    db.commit()
    class Gateway:
        def status(self,*args): return {"status":"refused","reason":"Not payable"}
    PaymentRetryWorker(Gateway()).run_once(db); db.refresh(payment)
    assert payment.status=="REFUNDED"
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.entry_type=="RELEASE")) is not None


def test_unknown_success_credits_agent_commission_once(db):
    from app.db.models import Agent, AgentCommission
    customer,wallet,biller,service,payment=seed_payment(db,status="UNKNOWN")
    agent_user=User(full_name="Agent",phone="01011111111",role="AGENT"); Wallet(user=agent_user)
    agent=Agent(user=agent_user,agent_code="AG-1"); db.add_all([agent_user,agent]); db.flush()
    payment.agent_id=agent.id; payment.unknown_since=datetime.now(UTC)-timedelta(minutes=2)
    payment.next_requery_at=datetime.now(UTC)-timedelta(seconds=1)
    db.add(LedgerEntry(wallet_id=wallet.id,payment_id=payment.id,entry_type="HOLD",bucket="HELD",amount=payment.total_amount,reference=str(payment.id)))
    db.commit()
    class Gateway:
        def status(self,*args): return {"status":"success"}
    worker=PaymentRetryWorker(Gateway()); worker.run_once(db)
    assert db.scalar(select(AgentCommission).where(AgentCommission.payment_id==payment.id)).commission_amount==Decimal("1.00")
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.payment_id==payment.id,LedgerEntry.entry_type=="COMMISSION")) is not None


def test_stale_sent_to_biller_is_recovered_as_unknown_not_failed(db):
    user,wallet,biller,service,payment=seed_payment(db,status="SENT_TO_BILLER")
    payment.updated_at=datetime.now(UTC)-timedelta(seconds=30); db.commit()
    assert PaymentRetryWorker().run_once(db)==1
    db.refresh(payment)
    assert payment.status=="UNKNOWN" and payment.next_requery_at is not None
    assert payment.failure_reason.startswith("Recovered after worker/API interruption")


def test_notification_success_records_delivery_attempt(db):
    user, wallet, biller, service, payment=seed_payment(db)
    item=Notification(user_id=user.id,payment_id=payment.id,channel="SMS",message="paid",status="PENDING",idempotency_key="delivery:sms")
    db.add(item); db.commit()
    class Provider:
        name="SMS"
        def send(self,recipient,message): self.called=(recipient,message)
    provider=Provider()
    assert NotificationWorker({"SMS":provider}).run_once(db)==1
    db.refresh(item)
    assert item.status=="DELIVERED" and item.sent_at is not None
    assert db.scalar(select(NotificationAttempt).where(NotificationAttempt.notification_id==item.id)).result=="SUCCESS"


def test_requery_timeout_schedules_next_attempt_without_releasing_hold(db):
    user,wallet,biller,service,payment=seed_payment(db,status="UNKNOWN")
    payment.unknown_since=datetime.now(UTC)-timedelta(minutes=2)
    payment.next_requery_at=datetime.now(UTC)-timedelta(seconds=1)
    db.commit()
    class Gateway:
        def status(self,*args): return {"status":"timeout","reason":"still unavailable"}
    PaymentRetryWorker(Gateway()).run_once(db); db.refresh(payment)
    assert payment.status=="UNKNOWN" and payment.requery_attempts==1
    assert payment.next_requery_at is not None and payment.requery_last_error=="still unavailable"


def test_reconciliation_amount_mismatch_does_not_capture_unknown(db,tmp_path):
    user,wallet,biller,service,payment=seed_payment(db,status="UNKNOWN")
    db.add(LedgerEntry(wallet_id=wallet.id,payment_id=payment.id,entry_type="HOLD",bucket="HELD",amount=payment.total_amount,reference=str(payment.id)))
    db.commit()
    source=tmp_path/"ELECTROCO_2026-12-17.csv"
    source.write_text("biller_reference,amount,status\nBILL-1,49.00,paid\n",encoding="utf-8")
    ReconciliationWorker(tmp_path).run_file(db,source); db.refresh(payment)
    assert payment.status=="UNKNOWN"
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.payment_id==payment.id,LedgerEntry.entry_type=="CAPTURE")) is None
    run=db.scalar(select(ReconciliationRun).where(ReconciliationRun.file_name==source.name))
    assert any(item.difference_type=="AMOUNT_MISMATCH" for item in run.items)
