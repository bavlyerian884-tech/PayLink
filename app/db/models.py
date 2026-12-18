"""Relational persistence models derived from the official PayLink ER design.

Money is stored as NUMERIC, never floating point. Wallet balances are deliberately
not stored: they are derived from append-only ledger entries.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

MONEY = Numeric(12, 2, asdecimal=True)
RATE = Numeric(8, 4, asdecimal=True)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('CUSTOMER','AGENT','ADMIN','SUPPORT','SYSTEM')", name="ck_users_role"),)

    id: Mapped[UUID] = mapped_column("user_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    phone: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="CUSTOMER")
    verification_level: Mapped[str] = mapped_column(String(20), nullable=False, default="BASIC")
    account_status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    block_reason: Mapped[str | None] = mapped_column(String(255))

    wallet: Mapped["Wallet | None"] = relationship(back_populates="user", uselist=False, cascade="all, delete-orphan")
    agent: Mapped["Agent | None"] = relationship(back_populates="user", uselist=False, cascade="all, delete-orphan")
    payments: Mapped[list["Payment"]] = relationship(back_populates="user", foreign_keys="Payment.user_id")
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="actor")


class Wallet(Base, TimestampMixin):
    __tablename__ = "wallets"
    id: Mapped[UUID] = mapped_column("wallet_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="RESTRICT"), unique=True, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EGP")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")

    user: Mapped[User] = relationship(back_populates="wallet")
    ledger_entries: Mapped[list["LedgerEntry"]] = relationship(back_populates="wallet", cascade="all, delete-orphan")
    payments: Mapped[list["Payment"]] = relationship(back_populates="wallet")


class Agent(Base):
    __tablename__ = "agents"
    id: Mapped[UUID] = mapped_column("agent_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="RESTRICT"), unique=True, nullable=False)
    agent_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    user: Mapped[User] = relationship(back_populates="agent")
    commissions: Mapped[list["AgentCommission"]] = relationship(back_populates="agent")
    payments: Mapped[list["Payment"]] = relationship(back_populates="agent")


class Biller(Base, TimestampMixin):
    __tablename__ = "billers"
    id: Mapped[UUID] = mapped_column("biller_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    integration_type: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    services: Mapped[list["Service"]] = relationship(back_populates="biller", cascade="all, delete-orphan")
    promotions: Mapped[list["Promotion"]] = relationship(back_populates="biller", cascade="all, delete-orphan")
    callbacks: Mapped[list["BillerCallback"]] = relationship(back_populates="biller")
    reconciliation_runs: Mapped[list["ReconciliationRun"]] = relationship(back_populates="biller")


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (UniqueConstraint("biller_id", "service_code", name="uq_services_biller_code"),
                      CheckConstraint("min_amount > 0 AND max_amount >= min_amount", name="ck_services_amount_range"))
    id: Mapped[UUID] = mapped_column("service_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    biller_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("billers.biller_id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    service_code: Mapped[str] = mapped_column(String(40), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    min_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    max_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    required_fields: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    biller: Mapped[Biller] = relationship(back_populates="services")
    fee_policies: Mapped[list["FeePolicy"]] = relationship(back_populates="service", cascade="all, delete-orphan")
    inquiries: Mapped[list["BillInquiry"]] = relationship(back_populates="service")
    payments: Mapped[list["Payment"]] = relationship(back_populates="service")


class FeePolicy(Base):
    __tablename__ = "fee_policies"
    id: Mapped[UUID] = mapped_column("fee_policy_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    service_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("services.service_id", ondelete="CASCADE"), nullable=False, index=True)
    fee_type: Mapped[str] = mapped_column(String(20), nullable=False)
    rate: Mapped[Decimal | None] = mapped_column(RATE)
    fixed_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    minimum_fee: Mapped[Decimal | None] = mapped_column(MONEY)
    maximum_fee: Mapped[Decimal | None] = mapped_column(MONEY)
    tier_threshold: Mapped[Decimal | None] = mapped_column(MONEY)
    fee_above_threshold: Mapped[Decimal | None] = mapped_column(MONEY)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    service: Mapped[Service] = relationship(back_populates="fee_policies")


class Promotion(Base):
    __tablename__ = "promotions"
    __table_args__ = (CheckConstraint("end_at >= start_at", name="ck_promotions_dates"),)
    id: Mapped[UUID] = mapped_column("promotion_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    biller_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("billers.biller_id", ondelete="CASCADE"), nullable=False, index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    biller: Mapped[Biller] = relationship(back_populates="promotions")


class BillInquiry(Base, TimestampMixin):
    __tablename__ = "bill_inquiries"
    id: Mapped[UUID] = mapped_column("inquiry_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False, index=True)
    service_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("services.service_id", ondelete="RESTRICT"), nullable=False, index=True)
    customer_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    bill_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    fee_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user: Mapped[User] = relationship()
    service: Mapped[Service] = relationship(back_populates="inquiries")
    payment: Mapped["Payment | None"] = relationship(back_populates="inquiry", uselist=False)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (CheckConstraint("amount > 0 AND fee_amount >= 0 AND total_amount = amount + fee_amount", name="ck_payments_amounts"),
                      Index("ix_payments_user_created", "user_id", "created_at"))
    id: Mapped[UUID] = mapped_column("payment_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False)
    wallet_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("wallets.wallet_id", ondelete="RESTRICT"), nullable=False)
    service_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("services.service_id", ondelete="RESTRICT"), nullable=False)
    inquiry_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("bill_inquiries.inquiry_id", ondelete="SET NULL"), unique=True)
    agent_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.agent_id", ondelete="RESTRICT"))
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    fee_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    total_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="INITIATED", index=True)
    customer_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    biller_reference: Mapped[str | None] = mapped_column(String(160), index=True)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    requery_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unknown_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_requery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    requery_last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    user: Mapped[User] = relationship(back_populates="payments", foreign_keys=[user_id])
    wallet: Mapped[Wallet] = relationship(back_populates="payments")
    service: Mapped[Service] = relationship(back_populates="payments")
    inquiry: Mapped[BillInquiry | None] = relationship(back_populates="payment")
    agent: Mapped[Agent | None] = relationship(back_populates="payments")
    attempts: Mapped[list["PaymentAttempt"]] = relationship(back_populates="payment", cascade="all, delete-orphan")
    events: Mapped[list["PaymentEvent"]] = relationship(back_populates="payment", cascade="all, delete-orphan")
    ledger_entries: Mapped[list["LedgerEntry"]] = relationship(back_populates="payment")
    idempotency_records: Mapped[list["IdempotencyRecord"]] = relationship(back_populates="payment")
    notifications: Mapped[list["Notification"]] = relationship(back_populates="payment")


class PaymentAttempt(Base):
    __tablename__ = "payment_attempts"
    __table_args__ = (UniqueConstraint("payment_id", "attempt_number", name="uq_payment_attempt_number"),)
    id: Mapped[UUID] = mapped_column("attempt_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    request_payload: Mapped[str | None] = mapped_column(Text)
    response_payload: Mapped[str | None] = mapped_column(Text)
    response_code: Mapped[str | None] = mapped_column(String(80))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payment: Mapped[Payment] = relationship(back_populates="attempts")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("user_id", "operation", "idempotency_key", name="uq_idempotency_scope_key"),)
    id: Mapped[UUID] = mapped_column("idempotency_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    payment_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="SET NULL"))
    operation: Mapped[str] = mapped_column(String(60), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    response_snapshot: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payment: Mapped[Payment | None] = relationship(back_populates="idempotency_records")


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_ledger_amount_positive"),
                      Index("ix_ledger_wallet_created", "wallet_id", "created_at"))
    id: Mapped[UUID] = mapped_column("ledger_entry_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    wallet_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("wallets.wallet_id", ondelete="RESTRICT"), nullable=False)
    payment_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="RESTRICT"))
    entry_type: Mapped[str] = mapped_column(String(24), nullable=False)
    bucket: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    wallet: Mapped[Wallet] = relationship(back_populates="ledger_entries")
    payment: Mapped[Payment | None] = relationship(back_populates="ledger_entries")


class PaymentEvent(Base):
    __tablename__ = "payment_events"
    id: Mapped[UUID] = mapped_column("event_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="CASCADE"), nullable=False, index=True)
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    payment: Mapped[Payment] = relationship(back_populates="events")


class BillerCallback(Base):
    __tablename__ = "biller_callbacks"
    id: Mapped[UUID] = mapped_column("callback_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    biller_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("billers.biller_id", ondelete="RESTRICT"), nullable=False, index=True)
    payment_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="SET NULL"))
    biller_reference: Mapped[str | None] = mapped_column(String(160), index=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    biller: Mapped[Biller] = relationship(back_populates="callbacks")
    payment: Mapped[Payment | None] = relationship()


class SystemConfig(Base):
    __tablename__ = "system_config"
    config_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    config_value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    updater: Mapped[User | None] = relationship()


class AgentCommission(Base):
    __tablename__ = "agent_commissions"
    __table_args__ = (UniqueConstraint("payment_id", name="uq_commission_payment"),
                      CheckConstraint("fee_amount >= 0 AND commission_amount >= 0", name="ck_commission_amounts"))
    id: Mapped[UUID] = mapped_column("commission_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    agent_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("agents.agent_id", ondelete="RESTRICT"), nullable=False)
    payment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="RESTRICT"), nullable=False)
    wallet_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("wallets.wallet_id", ondelete="RESTRICT"), nullable=False)
    fee_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    commission_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    commission_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    credited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent: Mapped[Agent] = relationship(back_populates="commissions")
    payment: Mapped[Payment] = relationship()
    wallet: Mapped[Wallet] = relationship()


class RefundRequest(Base):
    __tablename__ = "refund_requests"
    id: Mapped[UUID] = mapped_column("refund_request_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="RESTRICT"), nullable=False, index=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False)
    reviewer_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL"))
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    review_note: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payment: Mapped[Payment] = relationship()
    customer: Mapped[User] = relationship(foreign_keys=[customer_id])
    reviewer: Mapped[User | None] = relationship(foreign_keys=[reviewer_id])


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[UUID] = mapped_column("notification_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False, index=True)
    payment_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("payments.payment_id", ondelete="SET NULL"))
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user: Mapped[User] = relationship()
    payment: Mapped[Payment | None] = relationship(back_populates="notifications")
    attempts: Mapped[list["NotificationAttempt"]] = relationship(back_populates="notification", cascade="all, delete-orphan")


class NotificationAttempt(Base):
    __tablename__ = "notification_attempts"
    __table_args__ = (UniqueConstraint("notification_id", "attempt_number", name="uq_notification_attempt_number"),)
    id: Mapped[UUID] = mapped_column("notification_attempt_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    notification_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("notifications.notification_id", ondelete="CASCADE"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    result: Mapped[str] = mapped_column(String(20), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    notification: Mapped[Notification] = relationship(back_populates="attempts")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[UUID] = mapped_column("audit_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.user_id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    reason: Mapped[str | None] = mapped_column(String(255))
    details: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    actor: Mapped[User | None] = relationship(back_populates="audit_logs")


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (UniqueConstraint("biller_id", "file_name", name="uq_reconciliation_biller_file"),)
    id: Mapped[UUID] = mapped_column("run_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    biller_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("billers.biller_id", ondelete="RESTRICT"), nullable=False, index=True)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="RUNNING")
    biller: Mapped[Biller] = relationship(back_populates="reconciliation_runs")
    items: Mapped[list["ReconciliationItem"]] = relationship(back_populates="run", cascade="all, delete-orphan")


class ReconciliationItem(Base):
    __tablename__ = "reconciliation_items"
    id: Mapped[UUID] = mapped_column("item_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("reconciliation_runs.run_id", ondelete="CASCADE"), nullable=False, index=True)
    biller_reference: Mapped[str | None] = mapped_column(String(160))
    paylink_reference: Mapped[str | None] = mapped_column(String(160))
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    biller_status: Mapped[str | None] = mapped_column(String(24))
    paylink_status: Mapped[str | None] = mapped_column(String(24))
    difference_type: Mapped[str | None] = mapped_column(String(40))
    review_status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")
    run: Mapped[ReconciliationRun] = relationship(back_populates="items")


class OutboxEvent(Base):
    """Durable event record committed atomically with its business transaction."""
    __tablename__ = "outbox_events"
    __table_args__ = (UniqueConstraint("event_key", name="uq_outbox_event_key"),
                      Index("ix_outbox_ready", "status", "available_at"))
    id: Mapped[UUID] = mapped_column("outbox_event_id", Uuid(as_uuid=True), primary_key=True, default=uuid4)
    event_key: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    aggregate_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_by: Mapped[str | None] = mapped_column(String(120))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
