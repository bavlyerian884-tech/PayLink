"""Audit log (FR-25): who, when, what and why for every money movement and admin action."""

from dataclasses import dataclass
from datetime import datetime
from threading import Lock

from app.core.clock import Clock, SystemClock


@dataclass(frozen=True)
class AuditRecord:
    actor: str
    action: str
    entity_id: str
    reason: str
    occurred_at: datetime


class AuditLog:
    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._records: list[AuditRecord] = []
        self._lock = Lock()

    def record(self, actor: str, action: str, entity_id: str, reason: str) -> None:
        with self._lock:
            self._records.append(
                AuditRecord(actor, action, entity_id, reason, self._clock.now())
            )

    def for_entity(self, entity_id: str) -> list[AuditRecord]:
        return [r for r in self._records if r.entity_id == entity_id]

    @property
    def records(self) -> list[AuditRecord]:
        return list(self._records)
