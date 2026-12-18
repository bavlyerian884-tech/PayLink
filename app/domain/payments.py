"""Payment processing: the steps in brief section 2.2.

- The lock covers local state only (idempotency, hold, final state).
  The biller call runs outside the lock, so one slow biller never blocks other customers.
- Any uncertain biller answer (timeout, error) makes the payment UNKNOWN and keeps the hold.
- Only a definite refusal releases the hold.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from threading import RLock
from uuid import UUID, uuid4

from app.core.audit import AuditLog
from app.core.clock import Clock, SystemClock
from app.core.config import BusinessRules
from app.core.events import EventBus, PaymentCompleted, PaymentFailed, PaymentUnknown
from app.domain.catalog import CatalogError
from app.domain.fees import FeeTable
from app.domain.fraud import FraudChain, PaymentContext
from app.domain.money import money
from app.domain.state import Status, move
from app.domain.wallet import InsufficientFunds, WalletService

logger = logging.getLogger(__name__)

SPENDING_STATUSES = {Status.FUNDS_HELD, Status.SENT_TO_BILLER, Status.COMPLETED, Status.UNKNOWN}


class PaymentError(Exception):
    """The request is invalid. No payment record is created."""


class DuplicateKeyError(PaymentError):
    pass


@dataclass
class Payment:
    customer_id: UUID
    wallet_id: UUID
    biller_code: str
    service_code: str
    amount: Decimal
    fee: Decimal
    idempotency_key: str
    customer_reference: str
    created_at: datetime
    agent_account_id: UUID | None = None
    status: Status = Status.INITIATED
    biller_reference: str | None = None
    failure_reason: str | None = None
    id: UUID = field(default_factory=uuid4)

    @property
    def total(self) -> Decimal:
        return money(self.amount + self.fee)


class PaymentService:
    def __init__(
        self,
        wallets: WalletService,
        catalog,
        fees: FeeTable,
        gateway,
        rules: BusinessRules | None = None,
        fraud: FraudChain | None = None,
        clock: Clock | None = None,
        events: EventBus | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self.wallets = wallets
        self.catalog = catalog
        self.fees = fees
        self.gateway = gateway
        self.rules = rules or BusinessRules()
        self.fraud = fraud or FraudChain()
        self.clock = clock or SystemClock()
        self.events = events or EventBus()
        self.audit = audit or AuditLog(self.clock)
        self.payments: dict[UUID, Payment] = {}
        self._by_key: dict[tuple[UUID, str], Payment] = {}
        self.blocked_until: dict[UUID, datetime] = {}
        self.ignored: list[str] = []
        self._lock = RLock()

    # ---------------------------------------------------------------- helpers

    def _move(self, payment: Payment, target: Status) -> None:
        payment.status = move(payment.status, target)

    def _reject(self, payment: Payment, reason: str) -> None:
        payment.failure_reason = reason
        self._move(payment, Status.REJECTED)
        self.audit.record("system", "payment.rejected", str(payment.id), reason)

    def _pre_checks(self, account_id: UUID, customer_id: UUID, amount: Decimal, now: datetime) -> str | None:
        account = self.wallets.accounts[account_id]
        blocked = self.blocked_until.get(account_id)
        if blocked and now < blocked:
            return "Account is temporarily blocked after too many payments"

        window_start = now - timedelta(seconds=self.rules.velocity_window_seconds)
        recent = [p for p in self.payments.values()
                  if p.customer_id == customer_id and p.created_at > window_start]
        if len(recent) >= self.rules.velocity_max_payments:
            self.blocked_until[account_id] = now + timedelta(seconds=self.rules.velocity_block_seconds)
            self.audit.record("system", "account.velocity_block", str(account_id),
                              "more than 5 payments in 60 seconds")
            return "More than 5 payments in 60 seconds: account blocked for 10 minutes"

        if not self.rules.min_single_payment <= amount <= self.rules.max_single_payment:
            return (f"Single payment must be between {self.rules.min_single_payment} "
                    f"and {self.rules.max_single_payment} EGP")

        spent = sum((p.amount for p in self.payments.values()
                     if p.customer_id == customer_id and p.created_at.date() == now.date()
                     and p.status in SPENDING_STATUSES), Decimal("0.00"))
        limit = self.rules.daily_limit_verified if account.verified else self.rules.daily_limit_basic
        verdict = self.fraud.evaluate(PaymentContext(
            active=account.active, verified=account.verified, amount=amount,
            spent_today=spent, recent_count=len(recent), daily_limit=limit))
        return None if verdict.approved else f"Rejected by fraud checks: {verdict.reason}"

    def _apply_response(self, payment: Payment, response: dict) -> None:
        if response.get("reference"):
            payment.biller_reference = response["reference"]
        status = response.get("status")
        if status == "success":
            self._complete(payment)
        elif status == "pending":
            return  # asynchronous biller: wait for the callback, money stays held
        elif status == "refused":
            self._fail(payment, response.get("reason") or "Biller refused the payment")
        else:  # timeout or anything we cannot interpret: outcome unknown
            payment.failure_reason = response.get("reason") or "No answer from biller"
            self._move(payment, Status.UNKNOWN)
            self.audit.record("system", "payment.unknown", str(payment.id), payment.failure_reason)
            self.events.publish(PaymentUnknown(payment.id, payment.customer_id))

    def _complete(self, payment: Payment) -> None:
        wallet = self.wallets.wallets[payment.wallet_id]
        self.wallets.capture(wallet.id, payment.total, str(payment.id))
        self._move(payment, Status.COMPLETED)
        self.audit.record("system", "payment.completed", str(payment.id),
                          f"captured {payment.total} EGP incl. fee {payment.fee} EGP")
        if payment.agent_account_id is not None:
            commission = self.fees.commission_for(payment.fee)
            if commission > 0:
                agent_wallet = self.wallets.wallet_for(payment.agent_account_id)
                self.wallets.credit_commission(agent_wallet.id, commission, str(payment.id))
                self.audit.record("system", "commission.credited", str(payment.id),
                                  f"{commission} EGP to agent")
        self.events.publish(PaymentCompleted(payment.id, payment.customer_id,
                                             payment.amount, payment.biller_code))

    def _fail(self, payment: Payment, reason: str) -> None:
        self.wallets.release(payment.wallet_id, payment.total, str(payment.id))
        payment.failure_reason = reason
        self._move(payment, Status.FAILED)
        self.audit.record("system", "payment.failed", str(payment.id), reason)
        self._move(payment, Status.REFUNDED)
        self.audit.record("system", "payment.refunded", str(payment.id),
                          f"hold of {payment.total} EGP released")
        self.events.publish(PaymentFailed(payment.id, payment.customer_id, reason))

    def _call_biller(self, payment: Payment) -> dict:
        try:
            return self.gateway.pay(payment.biller_code, payment.service_code, payment.amount,
                                    payment.customer_reference, payment.idempotency_key)
        except Exception as exc:  # the request may have reached the biller
            logger.exception("Biller call failed for %s", payment.id)
            return {"status": "timeout", "reason": f"Biller gateway error: {exc}"}

    # ----------------------------------------------------------- public API

    def pay(
        self,
        customer_id: UUID,
        biller_code: str,
        service_code: str,
        amount: Decimal,
        idempotency_key: str,
        customer_reference: str,
        agent_account_id: UUID | None = None,
        customer_data: dict[str, str] | None = None,
    ) -> Payment:
        amount = money(amount)
        key = (idempotency_key or "").strip()
        reference = (customer_reference or "").strip()
        biller_code = (biller_code or "").strip().upper()
        service_code = (service_code or "").strip().upper()
        if amount <= 0:
            raise PaymentError("Payment amount must be positive")
        if not key:
            raise PaymentError("Idempotency key is required")
        if not reference:
            raise PaymentError("Customer reference is required")

        now = self.clock.now()
        with self._lock:
            existing = self._by_key.get((customer_id, key))
            if existing is not None:  # hard case 1: same request again, same result, no second charge
                if (existing.biller_code, existing.service_code, existing.amount,
                        existing.customer_reference) != (biller_code, service_code, amount, reference):
                    raise DuplicateKeyError("Idempotency key was already used with other data")
                return existing

            account = next((a for a in self.wallets.accounts.values()
                            if a.customer_id == customer_id), None)
            if account is None:
                raise PaymentError("Customer account not found")
            wallet = self.wallets.wallet_for(account.id)

            try:
                self.catalog.validate(biller_code, service_code, amount,
                                      customer_data or {"customer_reference": reference})
                fee = self.fees.fee_for(biller_code, service_code, amount, now)
            except (CatalogError, KeyError) as exc:
                raise PaymentError(str(exc)) from exc

            payment = Payment(customer_id, wallet.id, biller_code, service_code, amount, fee,
                              key, reference, created_at=now, agent_account_id=agent_account_id)
            self.payments[payment.id] = payment
            self._by_key[(customer_id, key)] = payment

            reason = self._pre_checks(account.id, customer_id, amount, now)
            if reason is None:
                try:
                    self.wallets.hold(wallet.id, payment.total, str(payment.id))
                except InsufficientFunds as exc:  # hard case 4: the second racing payment
                    reason = str(exc)
            if reason is not None:
                self._reject(payment, reason)
                return payment

            self.audit.record("customer", "payment.hold", str(payment.id),
                              f"held {payment.total} EGP for {biller_code}/{service_code}")
            self._move(payment, Status.FUNDS_HELD)
            self._move(payment, Status.SENT_TO_BILLER)

        response = self._call_biller(payment)  # outside the lock
        with self._lock:
            self._apply_response(payment, response)
        return payment

    def callback(self, biller_code: str, biller_reference: str, outcome: str) -> bool:
        """Asynchronous answer from a biller. Duplicates are ignored and logged (hard case 6)."""
        payment = next((p for p in self.payments.values() if p.biller_code == biller_code
                        and p.biller_reference == biller_reference), None)
        if payment is None:
            self.ignored.append(f"Callback for unknown reference {biller_reference}")
            return False
        return self.apply_final(payment.id, outcome, source="callback")

    def apply_final(self, payment_id: UUID, outcome: str, source: str, reason: str | None = None) -> bool:
        """Final answer from a callback, a re-query or a settlement file."""
        with self._lock:
            payment = self.payments[payment_id]
            if payment.status not in {Status.SENT_TO_BILLER, Status.UNKNOWN}:
                self.ignored.append(f"Ignored '{outcome}' from {source}: payment already {payment.status.value}")
                logger.info(self.ignored[-1])
                return False
            if outcome == "success":
                self._complete(payment)
            else:
                self._fail(payment, reason or "Biller reported failure")
            return True

    def requery(self, payment_id: UUID) -> bool:
        """Ask the biller about an Unknown payment. True means the payment is now final."""
        with self._lock:
            payment = self.payments[payment_id]
            if payment.status != Status.UNKNOWN:
                return True
            if payment.biller_reference is None:
                return False
            args = (payment.biller_code, payment.service_code, payment.biller_reference)
        try:
            response = self.gateway.status(*args)
        except Exception:  # still unknown, try again later
            logger.exception("Status query failed for %s", payment_id)
            return False
        if response.get("status") == "success":
            return self.apply_final(payment_id, "success", source="requery")
        if response.get("status") == "refused":
            return self.apply_final(payment_id, "refused", source="requery",
                                    reason=response.get("reason"))
        return False

    def mark_unknown_not_found(self, payment_id: UUID) -> bool:
        """Reconciliation found no such payment at the biller: Unknown becomes Failed."""
        return self.apply_final(payment_id, "refused", source="reconciliation",
                                reason="Not found in biller settlement")
