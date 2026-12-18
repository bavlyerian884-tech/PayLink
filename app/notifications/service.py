"""Observer pattern: subscribes to payment events and sends SMS and push with retries (FR-22, FR-23)."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from app.core.config import BusinessRules
from app.core.events import EventBus, PaymentCompleted, PaymentFailed, PaymentUnknown


class Channel(Protocol):
    name: str

    def send(self, recipient: str, text: str) -> None: ...


@dataclass
class Delivery:
    customer_id: UUID
    channel: str
    text: str
    status: str  # "delivered" or "undelivered"
    attempts: int


TEMPLATES = {
    "completed": "Payment of {amount} EGP to {biller} completed.",
    "failed": "Your payment failed: {reason}. The amount was returned to your wallet.",
    "unknown": "Your payment is being processed. Money stays reserved until it is confirmed.",
}


class NotificationService:
    def __init__(self, sms: Channel, push: Channel, rules: BusinessRules | None = None) -> None:
        self.channels = [sms, push]
        self.retries = (rules or BusinessRules()).notification_retries
        self.contacts: dict[UUID, str] = {}
        self.deliveries: list[Delivery] = []

    def register_contact(self, customer_id: UUID, phone: str) -> None:
        self.contacts[customer_id] = phone

    def subscribe(self, bus: EventBus) -> None:
        bus.subscribe(PaymentCompleted, self.on_completed)
        bus.subscribe(PaymentFailed, self.on_failed)
        bus.subscribe(PaymentUnknown, self.on_unknown)

    def on_completed(self, e: PaymentCompleted) -> None:
        self._notify(e.customer_id, TEMPLATES["completed"].format(amount=e.amount, biller=e.biller_code))

    def on_failed(self, e: PaymentFailed) -> None:
        self._notify(e.customer_id, TEMPLATES["failed"].format(reason=e.reason))

    def on_unknown(self, e: PaymentUnknown) -> None:
        self._notify(e.customer_id, TEMPLATES["unknown"])

    def _notify(self, customer_id: UUID, text: str) -> None:
        phone = self.contacts.get(customer_id, "")
        for channel in self.channels:
            self._deliver(customer_id, channel, phone, text)

    def _deliver(self, customer_id: UUID, channel: Channel, recipient: str, text: str) -> None:
        # One attempt plus `retries` retries. Then the message is marked undelivered.
        attempts = 0
        for _ in range(1 + self.retries):
            attempts += 1
            try:
                channel.send(recipient, text)
                self.deliveries.append(Delivery(customer_id, channel.name, text, "delivered", attempts))
                return
            except Exception:  # noqa: BLE001, S112 - provider outage must not break the payment
                continue
        self.deliveries.append(Delivery(customer_id, channel.name, text, "undelivered", attempts))
