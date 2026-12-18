"""In-process Observer bus for domain-local events; persisted API events use the DB outbox."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass(frozen=True)
class PaymentCompleted:
    payment_id: UUID
    customer_id: UUID
    amount: Any
    biller_code: str
    kind: str = "payment_completed"


@dataclass(frozen=True)
class PaymentFailed:
    payment_id: UUID
    customer_id: UUID
    reason: str
    kind: str = "payment_failed"


@dataclass(frozen=True)
class PaymentUnknown:
    payment_id: UUID
    customer_id: UUID
    kind: str = "payment_unknown"


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[type, list[Callable[[Any], None]]] = defaultdict(list)

    def subscribe(self, event_type: type, handler: Callable[[Any], None]) -> None:
        self._handlers[event_type].append(handler)

    def publish(self, event: Any) -> None:
        # A failing subscriber must not break the payment that published the event.
        for handler in self._handlers.get(type(event), []):
            try:
                handler(event)
            except Exception:
                import logging

                logging.getLogger(__name__).exception("Subscriber failed for %s", type(event).__name__)
