"""Nightly reconciliation. Settlement CSV columns: biller_reference,amount,status (paid|refused)."""

import csv
import io
from dataclasses import dataclass
from decimal import Decimal

from app.domain.money import money
from app.domain.payments import PaymentService
from app.domain.state import Status


@dataclass(frozen=True)
class SettlementLine:
    biller_reference: str
    amount: Decimal
    status: str


@dataclass(frozen=True)
class Difference:
    kind: str
    biller_reference: str
    detail: str


@dataclass
class ReconciliationReport:
    biller_code: str
    matched: int = 0
    resolved: int = 0
    differences: list[Difference] | None = None

    def __post_init__(self) -> None:
        if self.differences is None:
            self.differences = []


def parse_settlement(text: str) -> list[SettlementLine]:
    reader = csv.DictReader(io.StringIO(text))
    lines = []
    for row in reader:
        lines.append(SettlementLine(row["biller_reference"].strip(),
                                    money(row["amount"].strip()),
                                    row["status"].strip().lower()))
    return lines


class ReconciliationService:
    def __init__(self, payments: PaymentService) -> None:
        self.payments = payments

    def reconcile(self, biller_code: str, lines: list[SettlementLine]) -> ReconciliationReport:
        report = ReconciliationReport(biller_code)
        by_ref = {p.biller_reference: p for p in self.payments.payments.values()
                  if p.biller_code == biller_code and p.biller_reference}
        seen: set[str] = set()

        for line in lines:
            seen.add(line.biller_reference)
            payment = by_ref.get(line.biller_reference)
            paid = line.status == "paid"

            if payment is None:
                report.differences.append(Difference("MISSING_IN_PAYLINK", line.biller_reference,
                                                     "Biller has it, PayLink does not"))
                continue

            if payment.status == Status.UNKNOWN:
                self.payments.apply_final(payment.id, "success" if paid else "refused",
                                          source="reconciliation",
                                          reason="Settlement file result")
                report.resolved += 1
                continue

            if paid and payment.status == Status.COMPLETED and payment.amount == line.amount:
                report.matched += 1
            elif paid and payment.status != Status.COMPLETED:
                report.differences.append(Difference(
                    "PAID_BUT_NOT_COMPLETED", line.biller_reference,
                    f"Biller paid it, PayLink status is {payment.status.value}"))
            elif not paid and payment.status == Status.COMPLETED:
                report.differences.append(Difference(
                    "REFUSED_BUT_COMPLETED", line.biller_reference,
                    "Biller refused it, PayLink completed it"))
            elif paid and payment.amount != line.amount:
                report.differences.append(Difference(
                    "AMOUNT_MISMATCH", line.biller_reference,
                    f"PayLink {payment.amount}, biller {line.amount}"))
            else:
                report.matched += 1

        for ref, payment in by_ref.items():
            if ref in seen:
                continue
            if payment.status == Status.UNKNOWN:
                self.payments.mark_unknown_not_found(payment.id)
                report.resolved += 1
            elif payment.status == Status.COMPLETED:
                report.differences.append(Difference(
                    "MISSING_IN_SETTLEMENT", ref, "PayLink completed it, biller does not list it"))

        return report
