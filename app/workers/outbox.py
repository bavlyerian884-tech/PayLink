"""At-least-once outbox dispatcher; consumer writes are idempotent by event/channel key."""
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.outbox import retry_delay
from app.db.models import Notification, OutboxEvent

TEMPLATES = {
    "payment.completed": lambda p: f"Payment of {p['amount']} EGP to {p['biller_code']} completed.",
    "payment.failed": lambda p: f"Your payment failed: {p.get('reason') or 'Biller refused payment'}.",
}

class OutboxWorker:
    def run_once(self, db: Session, limit: int = 100) -> int:
        now = datetime.now(UTC)
        rows = db.scalars(select(OutboxEvent).where(or_(
            (OutboxEvent.status == "PENDING") & (OutboxEvent.available_at <= now),
            (OutboxEvent.status == "PROCESSING") & (OutboxEvent.locked_until < now)))
            .order_by(OutboxEvent.created_at).limit(limit).with_for_update(skip_locked=True)).all()
        done = 0
        for event in rows:
            event.status = "PROCESSING"; event.locked_until = now + timedelta(minutes=2)
            event.locked_by = "outbox-worker"; event.attempts += 1
            try:
                template = TEMPLATES.get(event.event_type)
                if template:
                    message = template(event.payload)
                    for channel in ("SMS", "PUSH"):
                        key = f"{event.event_key}:{channel}"
                        if not db.scalar(select(Notification.id).where(Notification.idempotency_key == key)):
                            db.add(Notification(user_id=UUID(event.payload["user_id"]), payment_id=event.aggregate_id,
                                channel=channel, message=message, status="PENDING", idempotency_key=key))
                elif event.event_type != "payment.unknown":
                    raise ValueError(f"No outbox consumer registered for {event.event_type}")
                # payment.unknown is durably consumed as a signal; the retry worker
                # schedules from the payment row's persisted next_requery_at field.
                event.status = "PROCESSED"; event.processed_at = now
                event.locked_until = None; event.locked_by = None; event.last_error = None; done += 1
            except Exception as exc:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
                event.status = "PENDING"; event.available_at = now + retry_delay(event.attempts)
                event.locked_until = None; event.locked_by = None; event.last_error = str(exc)
        db.commit()
        return done
