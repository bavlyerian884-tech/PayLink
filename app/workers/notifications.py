"""Persistent notification delivery with idempotency and bounded retries."""
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import BusinessRules
from app.db.models import Notification, NotificationAttempt, User


class NotificationProvider(Protocol):
    name: str
    def send(self, recipient: str, message: str) -> None: ...

class LogProvider:
    """Local default provider; production deployments inject real SMS/push adapters."""
    def __init__(self, name: str): self.name = name
    def send(self, recipient: str, message: str) -> None:
        import logging
        logging.getLogger(__name__).info("%s notification to %s: %s", self.name, recipient, message)

class NotificationWorker:
    def __init__(self, providers: dict[str, NotificationProvider] | None = None, max_retries: int | None = None):
        self.providers = providers or {"SMS": LogProvider("SMS"), "PUSH": LogProvider("PUSH"), "EMAIL": LogProvider("EMAIL")}
        self.max_attempts = (BusinessRules().notification_retries if max_retries is None else max_retries) + 1

    def run_once(self, db: Session, limit: int = 100) -> int:
        now = datetime.now(UTC)
        rows = db.scalars(select(Notification).where(Notification.status.in_(["PENDING", "RETRY"]),
            or_(Notification.next_attempt_at.is_(None), Notification.next_attempt_at <= now))
            .order_by(Notification.created_at).limit(limit).with_for_update(skip_locked=True)).all()
        for item in rows:
            provider = self.providers.get(item.channel.upper())
            attempt_no = item.retry_count + 1; error = None
            try:
                if provider is None: raise RuntimeError(f"No provider configured for {item.channel}")
                user = db.get(User, item.user_id)
                recipient = user.phone if item.channel.upper() == "SMS" else str(item.user_id)
                provider.send(recipient, item.message)
                item.status = "DELIVERED"; item.sent_at = now; item.next_attempt_at = None; result = "SUCCESS"
            except Exception as exc:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
                error = str(exc); item.retry_count += 1; result = "FAILED"
                if attempt_no >= self.max_attempts:
                    item.status = "UNDELIVERED"; item.next_attempt_at = None
                else:
                    item.status = "RETRY"; item.next_attempt_at = now + timedelta(seconds=min(300, 2 ** attempt_no * 5))
            db.add(NotificationAttempt(notification_id=item.id, attempt_number=attempt_no,
                                       attempted_at=now, result=result, error_message=error))
        db.commit()
        return len(rows)
