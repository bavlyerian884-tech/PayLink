"""Durable UNKNOWN payment re-query worker; never resends a payment instruction."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BusinessRules
from app.db.models import Biller, Payment, PaymentEvent, Service
from app.workers.payment_settlement import capture_unknown, refuse_unknown

RULES = BusinessRules()
REQUERY_DELAYS = RULES.requery_delays_seconds

class PaymentRetryWorker:
    def __init__(self, gateway=None): self.gateway = gateway

    def _gateway(self):
        if self.gateway is not None: return self.gateway
        from app.composition import build_system
        return build_system().payments.gateway

    def run_once(self, db: Session, limit: int = 100) -> int:
        now = datetime.now(UTC)
        # Recover a process crash after dispatch: synchronous billers left SENT_TO_BILLER
        # beyond the contractual timeout become UNKNOWN, never failed/refunded.
        stale = db.scalars(select(Payment).join(Payment.service).where(
            Payment.status == "SENT_TO_BILLER", Payment.updated_at <= now - timedelta(seconds=RULES.biller_timeout_seconds),
            Payment.service.has(Service.biller.has(Biller.code != "TOPUPNET")))
            .limit(limit).with_for_update(skip_locked=True)).all()
        recovered = 0
        for payment in stale:
            payment.status = "UNKNOWN"; payment.unknown_since = now
            payment.next_requery_at = now + timedelta(seconds=REQUERY_DELAYS[0])
            payment.requery_attempts = 0
            payment.failure_reason = "Recovered after worker/API interruption; biller outcome is uncertain"
            db.add(PaymentEvent(payment_id=payment.id, from_status="SENT_TO_BILLER", to_status="UNKNOWN",
                                reason=payment.failure_reason))
            from app.core.outbox import enqueue_event
            enqueue_event(db,event_key=f"payment:{payment.id}:UNKNOWN",event_type="payment.unknown",
                          aggregate_id=payment.id,payload={"user_id":str(payment.user_id)})
            recovered += 1
        payments = db.scalars(select(Payment).where(Payment.status == "UNKNOWN",
            Payment.requery_attempts < 3, Payment.next_requery_at.is_not(None), Payment.next_requery_at <= now)
            .order_by(Payment.next_requery_at).limit(limit).with_for_update(skip_locked=True)).all()
        processed = recovered
        for payment in payments:
            payment.requery_attempts += 1
            payment.next_requery_at = None
            try:
                if not payment.biller_reference:
                    raise RuntimeError("No biller reference is available for a safe status re-query")
                response = self._gateway().status(payment.service.biller.code, payment.service.service_code,
                                                  payment.biller_reference)
            except Exception as exc:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
                response = {"status": "timeout", "reason": str(exc)}
            status = response.get("status")
            if status == "success":
                capture_unknown(db, payment, "Unknown payment confirmed by biller re-query")
                db.add(PaymentEvent(payment_id=payment.id, from_status="UNKNOWN", to_status="COMPLETED", reason="Confirmed by re-query"))
                from app.core.outbox import enqueue_event
                enqueue_event(db, event_key=f"payment:{payment.id}:COMPLETED", event_type="payment.completed",
                    aggregate_id=payment.id, payload={"user_id":str(payment.user_id),"amount":str(payment.amount),"biller_code":payment.service.biller.code})
            elif status == "refused":
                reason = response.get("reason") or "Biller confirmed refusal"
                refuse_unknown(db, payment, reason)
                db.add(PaymentEvent(payment_id=payment.id, from_status="UNKNOWN", to_status="FAILED", reason=reason))
                db.add(PaymentEvent(payment_id=payment.id, from_status="FAILED", to_status="REFUNDED", reason="Held funds released after confirmed refusal"))
                from app.core.outbox import enqueue_event
                enqueue_event(db, event_key=f"payment:{payment.id}:FAILED", event_type="payment.failed",
                    aggregate_id=payment.id, payload={"user_id":str(payment.user_id),"reason":payment.failure_reason})
            else:
                payment.requery_last_error = response.get("reason") or "Biller still has no definitive result"
                if payment.requery_attempts < 3:
                    payment.next_requery_at = (payment.unknown_since or now) + timedelta(seconds=REQUERY_DELAYS[payment.requery_attempts])
                # After the third re-query, keep UNKNOWN and its funds held for reconciliation.
            processed += 1
        db.commit()
        return processed
