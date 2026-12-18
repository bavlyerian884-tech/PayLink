"""Payment life cycle (brief section 2.5) as a State pattern.

Each state class knows which states it may move to. Nothing else can change a payment's status.
"""

from enum import Enum


class Status(str, Enum):
    INITIATED = "initiated"
    REJECTED = "rejected"
    FUNDS_HELD = "funds_held"
    SENT_TO_BILLER = "sent_to_biller"
    COMPLETED = "completed"
    FAILED = "failed"
    UNKNOWN = "unknown"
    REFUNDED = "refunded"


class InvalidTransition(Exception):
    pass


class PaymentState:
    status: Status
    allowed: frozenset[Status] = frozenset()

    def can_move_to(self, target: Status) -> bool:
        return target in self.allowed


class Initiated(PaymentState):
    status = Status.INITIATED
    allowed = frozenset({Status.FUNDS_HELD, Status.REJECTED})


class FundsHeld(PaymentState):
    status = Status.FUNDS_HELD
    allowed = frozenset({Status.SENT_TO_BILLER, Status.FAILED})


class SentToBiller(PaymentState):
    status = Status.SENT_TO_BILLER
    allowed = frozenset({Status.COMPLETED, Status.FAILED, Status.UNKNOWN})


class Unknown(PaymentState):
    status = Status.UNKNOWN
    allowed = frozenset({Status.COMPLETED, Status.FAILED})


class Failed(PaymentState):
    status = Status.FAILED
    allowed = frozenset({Status.REFUNDED})


class Completed(PaymentState):
    status = Status.COMPLETED
    allowed = frozenset()


class Rejected(PaymentState):
    status = Status.REJECTED
    allowed = frozenset()


class Refunded(PaymentState):
    status = Status.REFUNDED
    allowed = frozenset()


STATES: dict[Status, PaymentState] = {
    cls.status: cls()
    for cls in (Initiated, FundsHeld, SentToBiller, Unknown, Failed, Completed, Rejected, Refunded)
}


def move(current: Status, target: Status) -> Status:
    if not STATES[current].can_move_to(target):
        raise InvalidTransition(f"Cannot move payment from {current.value} to {target.value}")
    return target
