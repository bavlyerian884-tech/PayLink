from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RegisterIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    phone: str = Field(min_length=7, max_length=32)
    email: str | None = Field(default=None, max_length=254)
    password: str = Field(min_length=10, max_length=128)

class LoginIn(BaseModel):
    phone: str
    password: str

class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    full_name: str
    phone: str
    email: str | None
    role: str
    verification_level: str
    account_status: str

class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 3600
    user: UserOut

class AmountIn(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)

class BillerIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    code: str = Field(min_length=2, max_length=40)
    integration_type: str = Field(min_length=2, max_length=40)

class ServiceIn(BaseModel):
    name: str
    service_code: str
    category: str
    min_amount: Decimal = Field(gt=0)
    max_amount: Decimal = Field(gt=0)
    required_fields: list[str] = Field(default_factory=list)

class InquiryIn(BaseModel):
    biller_code: str
    service_code: str
    customer_reference: str = Field(min_length=1, max_length=160)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)

class PaymentIn(InquiryIn):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    agent_code: str | None = None

class AgentPaymentIn(PaymentIn):
    customer_phone: str = Field(min_length=7, max_length=32)

class PaymentOut(BaseModel):
    id: UUID
    reference: str
    amount: Decimal
    fee_amount: Decimal
    total_amount: Decimal
    status: str
    failure_reason: str | None = None

class FeeConfigIn(BaseModel):
    config_value: str = Field(min_length=1, max_length=500)

class RefundIn(BaseModel):
    reason: str = Field(min_length=3, max_length=255)

class ReviewIn(BaseModel):
    approved: bool
    review_note: str | None = Field(default=None, max_length=500)


class VerificationIn(BaseModel):
    level: str = Field(pattern="^(BASIC|VERIFIED)$")
    reason: str = Field(min_length=3, max_length=255)
