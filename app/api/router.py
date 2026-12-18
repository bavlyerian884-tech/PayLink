import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.api.common import audit, balances, post_ledger
from app.api.deps import current_user, db_session, require_roles
from app.api.schemas import (
    AgentPaymentIn,
    AmountIn,
    BillerIn,
    FeeConfigIn,
    InquiryIn,
    LoginIn,
    PaymentIn,
    PaymentOut,
    RefundIn,
    RegisterIn,
    ReviewIn,
    ServiceIn,
    TokenOut,
    UserOut,
    VerificationIn,
)
from app.api.security import create_token, hash_password, verify_password, verify_webhook_signature
from app.core.outbox import enqueue_event
from app.db.models import (
    Agent,
    AgentCommission,
    AuditLog,
    Biller,
    BillInquiry,
    IdempotencyRecord,
    LedgerEntry,
    Payment,
    PaymentEvent,
    RefundRequest,
    Service,
    SystemConfig,
    User,
    Wallet,
)
from app.domain.fees import FeeTable

api = APIRouter(prefix="/api/v1")
admin = require_roles("ADMIN")
support = require_roles("SUPPORT", "ADMIN")
agent_or_admin = require_roles("AGENT", "ADMIN")


def _user_out(user): return UserOut.model_validate(user)
def _payment_out(p): return PaymentOut(id=p.id, reference=str(p.id), amount=p.amount, fee_amount=p.fee_amount, total_amount=p.total_amount, status=p.status, failure_reason=p.failure_reason)
def _fee(biller, service, amount, db: Session | None = None):
    if db is not None:
        configured = db.get(SystemConfig, f"fee.{biller}.{service}")
        if configured:
            try: return Decimal(configured.config_value).quantize(Decimal("0.01"))
            except Exception: raise HTTPException(500, "Configured fee is invalid")  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
    return FeeTable().fee_for(biller, service, amount, datetime.now(UTC))

@api.post("/auth/register", response_model=UserOut, status_code=201)
def register(body: RegisterIn, db: Session = Depends(db_session)):
    if db.scalar(select(User).where((User.phone == body.phone) | (User.email == body.email if body.email else False))):
        raise HTTPException(409, "Phone or email is already registered")
    user = User(full_name=body.full_name.strip(), phone=body.phone.strip(), email=body.email, password_hash=hash_password(body.password), role="CUSTOMER", verification_level="BASIC")
    wallet = Wallet(user=user, currency="EGP")
    db.add_all([user, wallet]); db.flush(); audit(db, user, "user.registered", "user", user.id)
    db.commit(); db.refresh(user); return _user_out(user)

@api.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, db: Session = Depends(db_session)):
    user = db.scalar(select(User).where(User.phone == body.phone))
    if not user or not verify_password(body.password, user.password_hash): raise HTTPException(401, "Invalid phone or password")
    if user.account_status != "ACTIVE": raise HTTPException(403, "Account is blocked")
    return TokenOut(access_token=create_token(str(user.id)), user=_user_out(user))

@api.get("/users/me", response_model=UserOut)
def profile(user: User = Depends(current_user)): return _user_out(user)

@api.patch("/users/me")
def update_profile(full_name: str | None = Query(default=None, min_length=2, max_length=160), email: str | None = None, user: User = Depends(current_user), db: Session = Depends(db_session)):
    if full_name: user.full_name = full_name
    if email: user.email = email
    audit(db, user, "user.profile_updated", "user", user.id); db.commit(); return _user_out(user)

@api.get("/wallet")
def wallet_summary(user: User = Depends(current_user), db: Session = Depends(db_session)):
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id))
    if not wallet: raise HTTPException(404, "Wallet not found")
    available, held = balances(db, wallet.id)
    return {"wallet_id": wallet.id, "currency": wallet.currency, "status": wallet.status, "available_balance": available, "held_balance": held}

@api.get("/wallet/transactions")
def wallet_transactions(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), user: User = Depends(current_user), db: Session = Depends(db_session)):
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id))
    if not wallet: raise HTTPException(404, "Wallet not found")
    rows = db.scalars(select(LedgerEntry).where(LedgerEntry.wallet_id == wallet.id).order_by(desc(LedgerEntry.created_at)).limit(limit).offset(offset)).all()
    return [{"id": r.id, "type": r.entry_type, "amount": r.amount, "reference": r.reference, "created_at": r.created_at} for r in rows]

@api.post("/wallet/top-ups", status_code=201)
def top_up(body: AmountIn, user: User = Depends(current_user), db: Session = Depends(db_session), idempotency_key: str = Header(..., alias="Idempotency-Key")):
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id).with_for_update())
    if not wallet or wallet.status != "ACTIVE": raise HTTPException(409, "Wallet is unavailable")
    key_hash = sha256(str(body.amount).encode()).hexdigest()
    existing = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.user_id == user.id, IdempotencyRecord.operation == "TOP_UP", IdempotencyRecord.idempotency_key == idempotency_key))
    if existing:
        if existing.request_hash != key_hash: raise HTTPException(409, "Idempotency key reused with different request")
        return json.loads(existing.response_snapshot)
    post_ledger(db, wallet, "TOP_UP", body.amount, idempotency_key, description="Simulated wallet top-up")
    result = {"status": "completed", "amount": str(body.amount), "reference": idempotency_key}
    db.add(IdempotencyRecord(user_id=user.id, operation="TOP_UP", idempotency_key=idempotency_key, request_hash=key_hash, response_snapshot=json.dumps(result)))
    audit(db, user, "wallet.top_up", "wallet", wallet.id, details={"amount": str(body.amount)})
    db.commit(); return result

@api.get("/billers")
def list_billers(db: Session = Depends(db_session), user: User = Depends(current_user)):
    rows = db.scalars(select(Biller).options(joinedload(Biller.services)).where(Biller.status == "ACTIVE")).unique().all()
    return [{"id": b.id, "code": b.code, "name": b.name, "services": [{"id": s.id, "code": s.service_code, "name": s.name, "category": s.category, "min_amount": s.min_amount, "max_amount": s.max_amount, "required_fields": s.required_fields} for s in b.services if s.status == "ACTIVE"]} for b in rows]

@api.post("/inquiries", status_code=201)
def create_inquiry(body: InquiryIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    biller_code = body.biller_code.upper()
    service_code = body.service_code.upper()
    svc = db.scalar(select(Service).join(Biller).where(
        Biller.code == biller_code, Service.service_code == service_code,
        Biller.status == "ACTIVE", Service.status == "ACTIVE"))
    if not svc:
        raise HTTPException(404, "Biller service not found or disabled")

    # The meter/account-based billers must provide the amount themselves.
    # TopUpNet is prepaid, so the customer chooses the top-up amount.
    if biller_code in {"ELECTROCO", "AQUACO"}:
        try:
            from app.composition import build_system
            gateway = build_system().payments.gateway
            result = gateway.inquire(biller_code, service_code, body.customer_reference)
        except Exception:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
            result = {"status": "timeout", "reason": "Biller inquiry is temporarily unavailable"}
        if result.get("status") == "not_found":
            raise HTTPException(404, result.get("reason") or "No bill found for this customer reference")
        if result.get("status") != "success" or result.get("amount") is None:
            raise HTTPException(503, result.get("reason") or "Biller inquiry is temporarily unavailable")
        bill_amount = Decimal(result["amount"]).quantize(Decimal("0.01"))
    elif biller_code == "TOPUPNET":
        if body.amount is None:
            raise HTTPException(422, "Amount is required for prepaid mobile top-up")
        bill_amount = body.amount.quantize(Decimal("0.01"))
    else:
        raise HTTPException(422, "Live inquiry is not configured for this biller")

    if not svc.min_amount <= bill_amount <= svc.max_amount:
        raise HTTPException(422, "Bill amount is outside the service limits")
    if not Decimal(5) <= bill_amount <= Decimal(10000):
        raise HTTPException(422, "Bill amount must be between 5 and 10,000 EGP")

    fee = _fee(biller_code, service_code, bill_amount, db)
    total = bill_amount + fee
    inquiry = BillInquiry(
        user_id=user.id, service_id=svc.id,
        customer_reference=body.customer_reference,
        bill_amount=bill_amount, fee_amount=fee, total_amount=total,
        status="QUOTED",
        expires_at=datetime.now(UTC) + timedelta(minutes=10))
    db.add(inquiry); db.flush()
    audit(db, user, "bill.inquiry", "bill_inquiry", inquiry.id,
          details={"biller_code": biller_code, "service_code": service_code,
                   "bill_amount": str(bill_amount)})
    db.commit()
    return {"inquiry_id": inquiry.id, "bill_amount": inquiry.bill_amount,
            "fee_amount": inquiry.fee_amount, "total_amount": inquiry.total_amount,
            "expires_at": inquiry.expires_at}

def _idempotent_replay(db: Session, user: User, idempotency_key: str, payload_hash: str):
    """Return the stored result of an earlier payment request with the same key, if any."""
    idem = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.user_id == user.id, IdempotencyRecord.operation == "PAYMENT", IdempotencyRecord.idempotency_key == idempotency_key))
    if not idem: return None
    if idem.request_hash != payload_hash: raise HTTPException(409, "Idempotency key reused with different request")
    existing = db.get(Payment, idem.payment_id)
    return _payment_out(existing) if existing else None

@api.post("/payments", response_model=PaymentOut, status_code=201)
def make_payment(body: PaymentIn, user: User = Depends(current_user), db: Session = Depends(db_session), idempotency_key: str = Header(..., alias="Idempotency-Key")):
    svc = db.scalar(select(Service).join(Biller).where(Biller.code == body.biller_code.upper(), Service.service_code == body.service_code.upper(), Biller.status == "ACTIVE", Service.status == "ACTIVE"))
    if not svc: raise HTTPException(404, "Biller service not found or disabled")
    if not svc.min_amount <= body.amount <= svc.max_amount: raise HTTPException(422, "Amount is outside the service limits")
    payload_hash = sha256(json.dumps({"biller":body.biller_code.upper(),"service":body.service_code.upper(),"amount":str(body.amount),"reference":body.customer_reference}, sort_keys=True).encode()).hexdigest()
    replay = _idempotent_replay(db, user, idempotency_key, payload_hash)
    if replay: return replay
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id).with_for_update())
    if not wallet or wallet.status != "ACTIVE" or user.account_status != "ACTIVE": raise HTTPException(403, "Account or wallet is blocked")
    if body.amount < Decimal(5) or body.amount > Decimal(10000): raise HTTPException(422, "Payment must be between 5 and 10,000 EGP")
    now = datetime.now(UTC)
    blocked_until = user.blocked_until
    if blocked_until and blocked_until > now: raise HTTPException(403, "Account is temporarily blocked by velocity checks")
    recent_count = db.scalar(select(func.count(Payment.id)).where(Payment.user_id == user.id, Payment.created_at >= now-timedelta(seconds=60), Payment.status.notin_(["REJECTED", "FAILED", "REFUNDED"]))) or 0
    if recent_count >= 5:
        user.blocked_until = now + timedelta(minutes=10); user.block_reason = "More than 5 payments in 60 seconds"
        audit(db, user, "account.velocity_blocked", "user", user.id, user.block_reason); db.commit()
        raise HTTPException(429, "Too many payments; account blocked for 10 minutes")
    daily_limit_key = "daily_limit_verified" if user.verification_level == "VERIFIED" else "daily_limit_basic"
    limit_row = db.get(SystemConfig, daily_limit_key)
    daily_limit = Decimal(limit_row.config_value) if limit_row else (Decimal(30000) if user.verification_level == "VERIFIED" else Decimal(5000))
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    spent_today = db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.user_id == user.id, Payment.created_at >= day_start, Payment.status.in_(["FUNDS_HELD", "SENT_TO_BILLER", "COMPLETED", "UNKNOWN"]))) or Decimal(0)
    if spent_today + body.amount > daily_limit: raise HTTPException(422, f"Daily payment limit of {daily_limit} EGP exceeded")
    fee = _fee(body.biller_code.upper(), body.service_code.upper(), body.amount, db); total = body.amount + fee
    available, _ = balances(db, wallet.id)
    if available < total: raise HTTPException(409, "Insufficient available balance")
    agent = db.scalar(select(Agent).where(Agent.agent_code == body.agent_code, Agent.status == "ACTIVE")) if body.agent_code else None
    if body.agent_code and not agent: raise HTTPException(403, "Agent code is invalid or inactive")
    agent_wallet = db.scalar(select(Wallet).where(Wallet.user_id == agent.user_id, Wallet.status == "ACTIVE").with_for_update()) if agent else None
    if agent and not agent_wallet: raise HTTPException(409, "Agent wallet is not provisioned or active")
    payment = Payment(user_id=user.id, wallet_id=wallet.id, service_id=svc.id, agent_id=agent.id if agent else None, amount=body.amount, fee_amount=fee, total_amount=total, status="INITIATED", customer_reference=body.customer_reference)
    db.add(payment); db.flush(); post_ledger(db, wallet, "HOLD", total, str(payment.id), payment.id, "Funds held for payment")
    payment.status = "FUNDS_HELD"; db.add(PaymentEvent(payment_id=payment.id, from_status="INITIATED", to_status="FUNDS_HELD", reason="Funds reserved")); payment.status = "SENT_TO_BILLER"
    db.add(PaymentEvent(payment_id=payment.id, from_status="FUNDS_HELD", to_status="SENT_TO_BILLER", reason="Payment dispatched"))
    db.add(IdempotencyRecord(user_id=user.id, payment_id=payment.id, operation="PAYMENT", idempotency_key=idempotency_key, request_hash=payload_hash))
    audit(db, user, "payment.funds_held", "payment", payment.id)
    try:
        db.commit()
    except IntegrityError:
        # A concurrent request with the same Idempotency-Key won the unique constraint: our hold is
        # rolled back (nothing was sent to the biller) and we return that first request's result.
        db.rollback()
        replay = _idempotent_replay(db, user, idempotency_key, payload_hash)
        if replay: return replay
        raise HTTPException(409, "A request with this Idempotency-Key is already being processed")
    db.refresh(payment)
    # Reuse the existing adapter implementation; persistence remains in this request's SQL transaction boundaries.
    try:
        from app.composition import build_system
        system = build_system()
        response = system.payments.gateway.pay(body.biller_code.upper(), body.service_code.upper(), body.amount, body.customer_reference, idempotency_key)
    except Exception:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
        response = {"status":"timeout", "reason":"Biller did not return a definitive response"}
    payment = db.get(Payment, payment.id); previous = payment.status
    if response.get("reference"): payment.biller_reference = response["reference"]
    outcome = response.get("status")
    if outcome == "success":
        post_ledger(db, wallet, "CAPTURE", total, str(payment.id), payment.id, "Payment captured")
        payment.status = "COMPLETED"
        if agent:
            commission_row = db.get(SystemConfig, "agent_commission_percent")
            commission_percent = Decimal(commission_row.config_value) if commission_row else Decimal(40)
            if commission_percent < 0 or commission_percent > 100:
                raise HTTPException(500, "Configured agent commission percent must be between 0 and 100")
            commission = (fee * commission_percent / Decimal(100)).quantize(Decimal("0.01"))
            if commission > 0:
                post_ledger(db, agent_wallet, "COMMISSION", commission, str(payment.id), payment.id, "Agent commission")
                db.add(AgentCommission(agent_id=agent.id, payment_id=payment.id, wallet_id=agent_wallet.id, fee_amount=fee, commission_rate=Decimal("40.0000"), commission_amount=commission, credited_at=datetime.now(UTC)))
    elif outcome == "refused":
        post_ledger(db, wallet, "RELEASE", total, str(payment.id), payment.id, "Failed payment hold released")
        payment.failure_reason = response.get("reason") or "Biller refused payment"
        db.add(PaymentEvent(payment_id=payment.id, from_status="SENT_TO_BILLER", to_status="FAILED", reason=payment.failure_reason))
        db.add(PaymentEvent(payment_id=payment.id, from_status="FAILED", to_status="REFUNDED", reason="Held funds released")); payment.status = "REFUNDED"
    elif outcome == "pending": payment.status = "SENT_TO_BILLER"
    else:
        payment.status = "UNKNOWN"; payment.failure_reason = response.get("reason") or "Biller response timed out"
        payment.unknown_since = datetime.now(UTC)
        payment.requery_attempts = 0
        payment.next_requery_at = payment.unknown_since + timedelta(minutes=1)
    if outcome != "refused":
        db.add(PaymentEvent(payment_id=payment.id, from_status=previous, to_status=payment.status, reason=payment.failure_reason))
    audit(db, user, "payment."+payment.status.lower(), "payment", payment.id, payment.failure_reason)
    if payment.status == "COMPLETED":
        enqueue_event(db, event_key=f"payment:{payment.id}:COMPLETED", event_type="payment.completed",
            aggregate_id=payment.id, payload={"user_id":str(payment.user_id),"amount":str(payment.amount),"biller_code":body.biller_code.upper()})
    elif payment.status in {"FAILED", "REFUNDED"}:
        enqueue_event(db, event_key=f"payment:{payment.id}:FAILED", event_type="payment.failed",
            aggregate_id=payment.id, payload={"user_id":str(payment.user_id),"reason":payment.failure_reason or "Payment failed"})
    elif payment.status == "UNKNOWN":
        enqueue_event(db, event_key=f"payment:{payment.id}:UNKNOWN", event_type="payment.unknown",
            aggregate_id=payment.id, payload={"user_id":str(payment.user_id)})
    db.commit(); db.refresh(payment); return _payment_out(payment)

@api.get("/payments")
def my_payments(limit: int = Query(50, ge=1, le=200), user: User = Depends(current_user), db: Session = Depends(db_session)):
    rows = db.scalars(select(Payment).where(Payment.user_id == user.id).order_by(desc(Payment.created_at)).limit(limit)).all()
    return [_payment_out(p) for p in rows]

@api.get("/payments/{payment_id}")
def payment_detail(payment_id: UUID, user: User = Depends(current_user), db: Session = Depends(db_session)):
    p = db.get(Payment, payment_id)
    if not p or (p.user_id != user.id and user.role not in {"SUPPORT", "ADMIN"}): raise HTTPException(404, "Payment not found")
    events = db.scalars(select(PaymentEvent).where(PaymentEvent.payment_id == p.id).order_by(PaymentEvent.created_at)).all()
    return {**_payment_out(p).model_dump(), "events": [{"from":e.from_status,"to":e.to_status,"reason":e.reason,"at":e.created_at} for e in events]}

@api.get("/payments/reference/{reference}")
def payment_by_reference(reference: str, user: User = Depends(support), db: Session = Depends(db_session)):
    p = db.scalar(select(Payment).where((Payment.biller_reference == reference) | (Payment.id == _uuid_or_none(reference))))
    if not p: raise HTTPException(404, "Payment not found")
    return payment_detail(p.id, user, db)

def _uuid_or_none(value):
    try: return UUID(value)
    except ValueError: return UUID(int=0)

@api.post("/callbacks/topupnet")
async def topup_callback(
    request: Request,
    signature: str | None = Header(default=None, alias="X-TopUpNet-Signature"),
    db: Session = Depends(db_session),
):
    raw_body = await request.body()
    if not verify_webhook_signature(raw_body, signature):
        raise HTTPException(401, "Invalid TopUpNet callback signature")
    try:
        payload = json.loads(raw_body)
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid callback JSON")
    if not isinstance(payload, dict):
        raise HTTPException(422, "Callback body must be a JSON object")
    reference = str(payload.get("reference") or payload.get("id") or ""); outcome = payload.get("outcome") or payload.get("status") or payload.get("result")
    payment = db.scalar(select(Payment).where(Payment.biller_reference == reference).with_for_update())
    biller = db.scalar(select(Biller).where(Biller.code == "TOPUPNET"))
    if not biller: raise HTTPException(404, "Biller not configured")
    duplicate = not payment or payment.status not in {"SENT_TO_BILLER", "UNKNOWN"}
    from app.db.models import BillerCallback
    db.add(BillerCallback(biller_id=biller.id, payment_id=payment.id if payment else None, biller_reference=reference, payload=json.dumps(payload), is_duplicate=duplicate))
    if duplicate: db.commit(); return {"accepted": True, "duplicate": True}
    wallet = db.get(Wallet, payment.wallet_id)
    previous_status = payment.status
    if outcome == "success":
        post_ledger(db, wallet, "CAPTURE", payment.total_amount, str(payment.id), payment.id)
        payment.status = "COMPLETED"
        db.add(PaymentEvent(payment_id=payment.id, from_status=previous_status,
                            to_status="COMPLETED", reason="TopUpNet callback confirmed payment"))
    elif outcome == "failed":
        post_ledger(db, wallet, "RELEASE", payment.total_amount, str(payment.id), payment.id)
        payment.status = "FAILED"
        db.add(PaymentEvent(payment_id=payment.id, from_status=previous_status,
                            to_status="FAILED", reason="TopUpNet callback reported failure"))
        db.add(PaymentEvent(payment_id=payment.id, from_status="FAILED", to_status="REFUNDED",
                            reason="Hold released after callback failure"))
        payment.status = "REFUNDED"
    else: raise HTTPException(422, "Callback outcome must be success or failed")
    if payment.status == "COMPLETED":
        enqueue_event(db,event_key=f"payment:{payment.id}:COMPLETED",event_type="payment.completed",aggregate_id=payment.id,
            payload={"user_id":str(payment.user_id),"amount":str(payment.amount),"biller_code":"TOPUPNET"})
    else:
        enqueue_event(db,event_key=f"payment:{payment.id}:FAILED",event_type="payment.failed",aggregate_id=payment.id,
            payload={"user_id":str(payment.user_id),"reason":"TopUpNet callback reported failure"})
    audit(db, None, "payment.topupnet_callback", "payment", payment.id,
          f"TopUpNet callback outcome: {outcome}")
    db.commit(); return {"accepted": True, "duplicate": False}

@api.post("/agent/payments", response_model=PaymentOut, status_code=201)
def agent_payment(body: AgentPaymentIn, agent_user: User = Depends(agent_or_admin), db: Session = Depends(db_session), idempotency_key: str = Header(..., alias="Idempotency-Key")):
    agent = db.scalar(select(Agent).where(Agent.user_id == agent_user.id, Agent.status == "ACTIVE")) if agent_user.role == "AGENT" else db.scalar(select(Agent).where(Agent.agent_code == body.agent_code, Agent.status == "ACTIVE"))
    if not agent: raise HTTPException(403, "Agent account is not active")
    customer = db.scalar(select(User).where(User.phone == body.customer_phone, User.role == "CUSTOMER"))
    if not customer: raise HTTPException(404, "Customer account not found")
    delegated = PaymentIn(biller_code=body.biller_code, service_code=body.service_code, customer_reference=body.customer_reference, amount=body.amount, agent_code=agent.agent_code)
    return make_payment(delegated, customer, db, idempotency_key)

@api.post("/accounts/{user_id}/block")
def block_account(user_id: UUID, reason: str = Query(..., min_length=3, max_length=255), actor: User = Depends(support), db: Session = Depends(db_session)):
    target = db.get(User, user_id)
    if not target: raise HTTPException(404, "Account not found")
    target.account_status = "BLOCKED"; target.block_reason = reason; audit(db, actor, "account.blocked", "user", target.id, reason); db.commit(); return {"user_id":target.id,"status":target.account_status}

@api.post("/accounts/{user_id}/unblock")
def unblock_account(user_id: UUID, actor: User = Depends(support), db: Session = Depends(db_session)):
    target = db.get(User, user_id)
    if not target: raise HTTPException(404, "Account not found")
    target.account_status = "ACTIVE"; target.block_reason = None; target.blocked_until = None; audit(db, actor, "account.unblocked", "user", target.id); db.commit(); return {"user_id":target.id,"status":target.account_status}

@api.post("/admin/users/{user_id}/verification")
def set_verification_level(user_id: UUID, body: VerificationIn, actor: User = Depends(admin), db: Session = Depends(db_session)):
    """FR-2: an authorised admin approves (or reverts) a customer's verification level.
    The daily payment limit is read from the level on the next payment (30,000 vs 5,000 EGP)."""
    target = db.get(User, user_id)
    if not target or target.role != "CUSTOMER": raise HTTPException(404, "Customer account not found")
    previous = target.verification_level
    target.verification_level = body.level
    audit(db, actor, "user.verification_changed", "user", target.id, body.reason, {"from": previous, "to": body.level})
    db.commit()
    return {"user_id": target.id, "previous_level": previous, "verification_level": target.verification_level}

@api.post("/support/wallets/{wallet_id}/block")
def block_wallet(wallet_id: UUID, reason: str = Query(..., min_length=3, max_length=255), actor: User = Depends(support), db: Session = Depends(db_session)):
    wallet = db.get(Wallet, wallet_id)
    if not wallet: raise HTTPException(404, "Wallet not found")
    wallet.status = "BLOCKED"; audit(db, actor, "wallet.blocked", "wallet", wallet.id, reason); db.commit()
    return {"wallet_id": wallet.id, "status": wallet.status}

@api.post("/support/wallets/{wallet_id}/unblock")
def unblock_wallet(wallet_id: UUID, actor: User = Depends(support), db: Session = Depends(db_session)):
    wallet = db.get(Wallet, wallet_id)
    if not wallet: raise HTTPException(404, "Wallet not found")
    wallet.status = "ACTIVE"; audit(db, actor, "wallet.unblocked", "wallet", wallet.id); db.commit()
    return {"wallet_id": wallet.id, "status": wallet.status}

@api.get("/agent/profile")
def agent_profile(actor: User = Depends(agent_or_admin), db: Session = Depends(db_session)):
    agent = db.scalar(select(Agent).where(Agent.user_id == actor.id))
    if not agent: raise HTTPException(404, "Agent profile not found")
    return {"agent_id": agent.id, "agent_code": agent.agent_code, "status": agent.status}

@api.get("/agent/commissions")
def agent_commissions(actor: User = Depends(agent_or_admin), db: Session = Depends(db_session)):
    agent = db.scalar(select(Agent).where(Agent.user_id == actor.id))
    if not agent: raise HTTPException(404, "Agent profile not found")
    rows = db.scalars(select(AgentCommission).where(AgentCommission.agent_id == agent.id).order_by(desc(AgentCommission.credited_at))).all()
    return [{"payment_id": r.payment_id, "fee_amount": r.fee_amount, "commission_amount": r.commission_amount, "credited_at": r.credited_at} for r in rows]

@api.post("/admin/billers", status_code=201)
def add_biller(body: BillerIn, actor: User = Depends(admin), db: Session = Depends(db_session)):
    if db.scalar(select(Biller).where(Biller.code == body.code.upper())): raise HTTPException(409, "Biller code already exists")
    b = Biller(name=body.name, code=body.code.upper(), integration_type=body.integration_type, status="ACTIVE"); db.add(b); db.flush(); audit(db, actor, "biller.created", "biller", b.id); db.commit(); return {"id":b.id,"code":b.code,"name":b.name}

@api.post("/admin/billers/{biller_id}/services", status_code=201)
def add_service(biller_id: UUID, body: ServiceIn, actor: User = Depends(admin), db: Session = Depends(db_session)):
    b = db.get(Biller, biller_id)
    if not b: raise HTTPException(404, "Biller not found")
    s = Service(biller_id=b.id, name=body.name, service_code=body.service_code.upper(), category=body.category.upper(), min_amount=body.min_amount, max_amount=body.max_amount, required_fields=body.required_fields)
    db.add(s); db.flush(); audit(db, actor, "service.created", "service", s.id); db.commit(); return {"id":s.id,"service_code":s.service_code}

@api.patch("/admin/billers/{biller_id}")
def update_biller(biller_id: UUID, status: str = Query(..., pattern="^(ACTIVE|DISABLED)$"), actor: User = Depends(admin), db: Session = Depends(db_session)):
    b = db.get(Biller, biller_id)
    if not b: raise HTTPException(404, "Biller not found")
    b.status=status; audit(db, actor, "biller.updated", "biller", b.id, status); db.commit(); return {"id":b.id,"status":b.status}

@api.patch("/admin/services/{service_id}")
def update_service(service_id: UUID, status: str = Query(..., pattern="^(ACTIVE|DISABLED)$"), actor: User = Depends(admin), db: Session = Depends(db_session)):
    s=db.get(Service,service_id)
    if not s: raise HTTPException(404,"Service not found")
    s.status=status; audit(db,actor,"service.updated","service",s.id,status); db.commit(); return {"id":s.id,"status":s.status}

@api.put("/admin/config/{key}")
def set_config(key: str, body: FeeConfigIn, actor: User = Depends(admin), db: Session = Depends(db_session)):
    if key not in {"daily_limit_basic","daily_limit_verified","min_single_payment","max_single_payment","agent_commission_percent"} and not key.startswith("fee."): raise HTTPException(400,"Unsupported configuration key")
    row=db.get(SystemConfig,key)
    if row: row.config_value=body.config_value; row.updated_by=actor.id
    else: db.add(SystemConfig(config_key=key,config_value=body.config_value,updated_by=actor.id))
    audit(db,actor,"config.updated","system_config",actor.id,key,{"value":body.config_value}); db.commit(); return {"key":key,"value":body.config_value}

@api.get("/admin/config")
def get_config(actor: User = Depends(admin), db: Session = Depends(db_session)):
    rows=db.scalars(select(SystemConfig)).all(); return {r.config_key:r.config_value for r in rows}

@api.post("/payments/{payment_id}/refund-requests", status_code=201)
def request_refund(payment_id: UUID, body: RefundIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    p=db.get(Payment,payment_id)
    if not p or p.user_id != user.id: raise HTTPException(404,"Payment not found")
    if p.status != "COMPLETED": raise HTTPException(409,"Only completed payments can be submitted for refund")
    if db.scalar(select(RefundRequest).where(RefundRequest.payment_id==p.id,RefundRequest.status=="PENDING")): raise HTTPException(409,"A refund request is already pending")
    r=RefundRequest(payment_id=p.id,customer_id=user.id,amount=p.total_amount,reason=body.reason); db.add(r); db.flush(); audit(db,user,"refund.requested","refund_request",r.id); db.commit(); return {"refund_request_id":r.id,"status":r.status}

@api.post("/support/refunds/{refund_id}/review")
def review_refund(refund_id: UUID, body: ReviewIn, actor: User = Depends(support), db: Session = Depends(db_session)):
    r=db.scalar(select(RefundRequest).where(RefundRequest.id == refund_id).with_for_update())
    if not r or r.status != "PENDING": raise HTTPException(404,"Pending refund request not found")
    p=db.scalar(select(Payment).where(Payment.id == r.payment_id).with_for_update())
    if not p or p.status != "COMPLETED": raise HTTPException(409, "Payment is no longer eligible for refund")
    wallet=db.scalar(select(Wallet).where(Wallet.id == p.wallet_id).with_for_update())
    if body.approved:
        post_ledger(db,wallet,"REFUND",r.amount,str(p.id),p.id,"Approved refund"); p.status="REFUNDED"; r.status="APPROVED"
    else: r.status="REJECTED"
    r.reviewer_id=actor.id; r.review_note=body.review_note; r.reviewed_at=datetime.now(UTC); audit(db,actor,"refund.reviewed","refund_request",r.id,body.review_note,{"approved":body.approved}); db.commit(); return {"refund_request_id":r.id,"status":r.status}

@api.get("/admin/reports/daily")
def daily_report(day: datetime | None = None, actor: User = Depends(admin), db: Session = Depends(db_session)):
    target=(day or datetime.now(UTC)).date(); start=datetime.combine(target,datetime.min.time(),tzinfo=UTC); end=start+timedelta(days=1)
    rows=db.execute(select(Payment.status,func.count(Payment.id),func.coalesce(func.sum(Payment.fee_amount),0)).where(Payment.created_at>=start,Payment.created_at<end).group_by(Payment.status)).all()
    biller_rows=db.execute(
        select(Biller.code, Payment.status, func.count(Payment.id),
               func.coalesce(func.sum(Payment.amount), 0),
               func.coalesce(func.sum(Payment.fee_amount), 0))
        .join(Service, Payment.service_id == Service.id)
        .join(Biller, Service.biller_id == Biller.id)
        .where(Payment.created_at>=start, Payment.created_at<end)
        .group_by(Biller.code, Payment.status)
        .order_by(Biller.code, Payment.status)
    ).all()
    commissions=db.scalar(select(func.coalesce(func.sum(AgentCommission.commission_amount),0)).where(AgentCommission.credited_at>=start,AgentCommission.credited_at<end)) or Decimal("0.00")
    return {
        "date":str(target),
        "by_status":[{"status":s,"count":c,"fees":f} for s,c,f in rows],
        "by_biller":[{"biller_code":code,"status":status,"count":count,
                      "payment_amount":amount,"fees":fees}
                     for code,status,count,amount,fees in biller_rows],
        "commissions_paid":commissions
    }

@api.get("/support/audit-logs")
def audit_logs(limit:int=Query(100,ge=1,le=500),actor:User=Depends(support),db:Session=Depends(db_session)):
    rows=db.scalars(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(limit)).all()
    return [{"id":r.id,"actor_user_id":r.actor_user_id,"action":r.action,"entity_type":r.entity_type,"entity_id":r.entity_id,"reason":r.reason,"details":r.details,"created_at":r.created_at} for r in rows]
