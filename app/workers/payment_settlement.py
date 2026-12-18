"""Shared, idempotent ledger effects for resolving an Unknown payment."""
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import post_ledger
from app.core.config import BusinessRules
from app.db.models import AgentCommission, Wallet


def capture_unknown(db: Session, payment, reason: str) -> None:
    wallet = db.get(Wallet, payment.wallet_id)
    post_ledger(db, wallet, "CAPTURE", payment.total_amount, str(payment.id), payment.id, reason)
    payment.status = "COMPLETED"; payment.failure_reason = None; payment.next_requery_at = None
    if payment.agent_id:
        existing = db.scalar(select(AgentCommission).where(AgentCommission.payment_id == payment.id))
        if not existing:
            agent = payment.agent
            agent_wallet = db.scalar(select(Wallet).where(Wallet.user_id == agent.user_id).with_for_update())
            if agent_wallet:
                commission = (payment.fee_amount * BusinessRules().agent_commission_percent / Decimal(100)).quantize(Decimal("0.01"))
                if commission > 0:
                    post_ledger(db, agent_wallet, "COMMISSION", commission, str(payment.id), payment.id,
                                "Agent commission for confirmed payment")
                    db.add(AgentCommission(agent_id=agent.id, payment_id=payment.id, wallet_id=agent_wallet.id,
                        fee_amount=payment.fee_amount, commission_rate=BusinessRules().agent_commission_percent,
                        commission_amount=commission, credited_at=datetime.now(UTC)))


def refuse_unknown(db: Session, payment, reason: str) -> None:
    wallet = db.get(Wallet, payment.wallet_id)
    post_ledger(db, wallet, "RELEASE", payment.total_amount, str(payment.id), payment.id, reason)
    payment.status = "REFUNDED"; payment.failure_reason = reason; payment.next_requery_at = None
