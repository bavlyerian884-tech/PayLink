from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AuditLog, LedgerEntry, Wallet

EFFECTS = {"TOP_UP": (1,0), "HOLD":(-1,1), "RELEASE":(1,-1), "CAPTURE":(0,-1), "REFUND":(1,0), "COMMISSION":(1,0)}

def balances(db: Session, wallet_id: UUID) -> tuple:
    rows = db.execute(select(LedgerEntry.entry_type, LedgerEntry.amount).where(LedgerEntry.wallet_id == wallet_id)).all()
    available = held = 0
    from decimal import Decimal
    available = held = Decimal("0.00")
    for kind, amount in rows:
        a,h = EFFECTS.get(kind, (0,0)); available += amount*a; held += amount*h
    return available, held

def post_ledger(db: Session, wallet: Wallet, kind: str, amount, reference: str, payment_id=None, description=None):
    from app.db.models import LedgerEntry
    if amount <= 0: raise HTTPException(422, "Amount must be positive")
    available, held = balances(db, wallet.id)
    if kind == "HOLD" and available < amount: raise HTTPException(409, "Insufficient available balance")
    if kind in {"RELEASE", "CAPTURE"} and held < amount: raise HTTPException(409, "Insufficient held balance")
    entry = LedgerEntry(wallet_id=wallet.id, payment_id=payment_id, entry_type=kind, bucket="AVAILABLE" if kind != "HOLD" else "HELD", amount=amount, reference=reference, description=description)
    db.add(entry); db.flush(); return entry

def audit(db: Session, actor, action: str, entity_type: str, entity_id, reason=None, details=None):
    db.add(AuditLog(actor_user_id=actor.id if actor else None, action=action, entity_type=entity_type, entity_id=entity_id, reason=reason, details=details))
