"""Fee and commission rules (brief section 2.6). Admins change them without redeploy (FR-24)."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from app.domain.money import money


class FeeRule(Protocol):
    def amount_for(self, amount: Decimal) -> Decimal: ...


@dataclass(frozen=True)
class Fixed:
    fee: Decimal

    def amount_for(self, amount: Decimal) -> Decimal:
        return money(self.fee)


@dataclass(frozen=True)
class PercentWithMinimum:
    percent: Decimal
    minimum: Decimal

    def amount_for(self, amount: Decimal) -> Decimal:
        return money(max(amount * self.percent / 100, self.minimum))


@dataclass(frozen=True)
class Tiered:
    threshold: Decimal
    low: Decimal
    high: Decimal

    def amount_for(self, amount: Decimal) -> Decimal:
        return money(self.low if amount <= self.threshold else self.high)


@dataclass(frozen=True)
class Promotion:
    biller_code: str
    start: datetime
    end: datetime

    def covers(self, biller_code: str, at: datetime) -> bool:
        return biller_code == self.biller_code and self.start <= at <= self.end


class FeeTable:
    def __init__(self, commission_percent: Decimal = Decimal(40)) -> None:
        self.rules: dict[tuple[str, str], FeeRule] = {}
        self.promotions: list[Promotion] = []
        self.commission_percent = commission_percent
        self.set_rule("ELECTROCO", "ELECTRICITY", Fixed(Decimal("2.50")))
        self.set_rule("AQUACO", "WATER", Fixed(Decimal("2.50")))
        self.set_rule("TOPUPNET", "MOBILE", PercentWithMinimum(Decimal("1.5"), Decimal("1.00")))
        self.set_rule("NETCO", "INTERNET", Tiered(Decimal(200), Decimal("2.00"), Decimal("4.00")))

    def set_rule(self, biller: str, service: str, rule: FeeRule) -> None:
        self.rules[(biller.upper(), service.upper())] = rule

    def add_promotion(self, promotion: Promotion) -> None:
        self.promotions.append(promotion)

    def fee_for(self, biller: str, service: str, amount: Decimal, at: datetime) -> Decimal:
        rule = self.rules.get((biller.upper(), service.upper()))
        if rule is None:
            raise KeyError(f"No fee rule for {biller}/{service}")
        if any(p.covers(biller.upper(), at) for p in self.promotions):
            return money(0)
        return rule.amount_for(money(amount))

    def commission_for(self, fee: Decimal) -> Decimal:
        return money(money(fee) * self.commission_percent / 100)
