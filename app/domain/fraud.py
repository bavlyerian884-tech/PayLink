"""Fraud checks as a Chain of Responsibility. Each rule either passes or stops the chain."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class PaymentContext:
    active: bool
    verified: bool
    amount: Decimal
    spent_today: Decimal
    recent_count: int  # payments in the last 60 seconds, before this one
    daily_limit: Decimal


@dataclass(frozen=True)
class Verdict:
    approved: bool
    reason: str = ""


class FraudRule(Protocol):
    def check(self, ctx: PaymentContext) -> Verdict: ...


class AccountActiveRule:
    def check(self, ctx):
        return Verdict(True) if ctx.active else Verdict(False, "Account is blocked")


class DailyLimitRule:
    def check(self, ctx):
        if ctx.spent_today + ctx.amount > ctx.daily_limit:
            return Verdict(False, f"Daily limit of {ctx.daily_limit} EGP exceeded")
        return Verdict(True)


class VelocityRule:
    """More than 5 payments in 60 seconds is blocked. The 10-minute block is applied by the service."""

    def __init__(self, max_recent: int = 5) -> None:
        self.max_recent = max_recent

    def check(self, ctx):
        if ctx.recent_count >= self.max_recent:
            return Verdict(False, "Too many payments in 60 seconds")
        return Verdict(True)


class FraudChain:
    def __init__(self, rules: list[FraudRule] | None = None) -> None:
        self.rules = rules or [AccountActiveRule(), DailyLimitRule(), VelocityRule()]

    def evaluate(self, ctx: PaymentContext) -> Verdict:
        for rule in self.rules:
            verdict = rule.check(ctx)
            if not verdict.approved:
                return verdict
        return Verdict(True)
