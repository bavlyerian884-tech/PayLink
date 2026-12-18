"""Transactional outbox publisher. Call before committing the business transaction."""
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import OutboxEvent


def enqueue_event(db: Session, *, event_key: str, event_type: str, aggregate_id: UUID,
                  payload: dict, available_at: datetime | None = None) -> OutboxEvent:
    existing = db.scalar(select(OutboxEvent).where(OutboxEvent.event_key == event_key))
    if existing:
        return existing
    event = OutboxEvent(event_key=event_key, event_type=event_type, aggregate_id=aggregate_id,
                        payload=payload, status="PENDING",
                        available_at=available_at or datetime.now(UTC))
    db.add(event)
    return event


def retry_delay(attempt: int) -> timedelta:
    return timedelta(seconds=min(300, 2 ** min(attempt, 8)))
