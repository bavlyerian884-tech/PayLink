"""Command pattern for Unknown payments: re-query at 1, 5 and 15 minutes, then leave it to reconciliation."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from app.core.clock import Clock
from app.domain.payments import PaymentService


class Command(Protocol):
    def execute(self) -> bool: ...  # True when the work is finished


@dataclass
class RequeryCommand:
    payments: PaymentService
    payment_id: UUID

    def execute(self) -> bool:
        return self.payments.requery(self.payment_id)


@dataclass
class _Scheduled:
    started_at: datetime  # when the payment became Unknown
    attempt: int
    command: Command


class RetryScheduler:
    def __init__(self, clock: Clock, delays_seconds: tuple[int, ...]) -> None:
        self.clock = clock
        self.delays = delays_seconds
        self._queue: list[_Scheduled] = []
        self.left_for_reconciliation: list[UUID] = []

    def schedule_requery(self, payments: PaymentService, payment_id: UUID) -> None:
        # Brief: re-query after 1, 5 and 15 minutes, counted from when the payment became Unknown.
        self._queue.append(_Scheduled(self.clock.now(), 0, RequeryCommand(payments, payment_id)))

    def _due(self, item: _Scheduled) -> datetime:
        return item.started_at + timedelta(seconds=self.delays[item.attempt])

    def pending(self) -> int:
        return len(self._queue)

    def run_due(self) -> int:
        """Run every command that is due. Returns how many ran."""
        now = self.clock.now()
        due = [s for s in self._queue if self._due(s) <= now]
        self._queue = [s for s in self._queue if self._due(s) > now]
        for item in due:
            if item.command.execute():
                continue
            next_attempt = item.attempt + 1
            if next_attempt < len(self.delays):
                self._queue.append(_Scheduled(item.started_at, next_attempt, item.command))
            else:
                self.left_for_reconciliation.append(item.command.payment_id)
        return len(due)
