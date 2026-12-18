"""Idempotent settlement-file reconciliation and persisted difference reports."""
import csv
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.outbox import enqueue_event
from app.db.models import (
    Biller,
    Payment,
    PaymentEvent,
    ReconciliationItem,
    ReconciliationRun,
    SystemConfig,
)
from app.workers.payment_settlement import capture_unknown, refuse_unknown


def __str_env(name: str, default: str) -> str:
    import os
    return os.getenv(name, default)

class ReconciliationWorker:
    def __init__(self, settlement_dir: str | Path): self.directory = Path(settlement_dir)

    def run_file(self, db: Session, path: str | Path) -> dict:
        path = Path(path); biller_code = path.name.split("_")[0].upper()
        biller = db.scalar(select(Biller).where(Biller.code == biller_code))
        if not biller: raise ValueError(f"Unknown biller in settlement filename: {biller_code}")
        existing = db.scalar(select(ReconciliationRun).where(ReconciliationRun.biller_id == biller.id,
                                                               ReconciliationRun.file_name == path.name))
        if existing and existing.status == "COMPLETED":
            self._write_report(db, existing, biller_code, path)
            return {"run_id": str(existing.id), "status": "ALREADY_PROCESSED", "items": len(existing.items)}
        now = datetime.now(UTC)
        run = existing or ReconciliationRun(biller_id=biller.id, file_name=path.name, started_at=now, status="RUNNING")
        if not existing: db.add(run); db.flush()
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            required = {"biller_reference", "amount", "status"}
            if not required.issubset(set(reader.fieldnames or [])):
                raise ValueError("Settlement CSV must contain biller_reference, amount and status columns")
            rows = list(reader)
        seen = set(); items = 0
        for row in rows:
            ref = (row.get("biller_reference") or "").strip()
            paylink_ref = (row.get("paylink_reference") or "").strip()
            amount = Decimal(row["amount"].strip()).quantize(Decimal("0.01"))
            biller_status = row["status"].strip().lower()
            if ref: seen.add(ref)
            if biller_status not in {"paid", "success", "refused", "failed", "rejected"}:
                raise ValueError(f"Unsupported settlement status: {biller_status}")
            payment_query = select(Payment).join(Payment.service).where(
                Payment.service.has(biller_id=biller.id))
            if ref and paylink_ref:
                from uuid import UUID
                try: payment_query = payment_query.where(or_(Payment.biller_reference == ref, Payment.id == UUID(paylink_ref)))
                except ValueError: payment_query = payment_query.where(Payment.biller_reference == ref)
            elif ref:
                payment_query = payment_query.where(Payment.biller_reference == ref)
            elif paylink_ref:
                from uuid import UUID
                try: payment_query = payment_query.where(Payment.id == UUID(paylink_ref))
                except ValueError: payment_query = payment_query.where(Payment.id.is_(None))
            else:
                raise ValueError("Each settlement line needs biller_reference or paylink_reference")
            payment = db.scalar(payment_query.with_for_update())
            difference = None; paylink_status = payment.status if payment else None
            if payment is None: difference = "MISSING_IN_PAYLINK"
            elif payment.status == "UNKNOWN":
                if biller_status in {"paid", "success"} and payment.amount != amount:
                    difference = "AMOUNT_MISMATCH"
                elif biller_status in {"paid", "success"}:
                    capture_unknown(db, payment, "Settlement confirmed unknown payment")
                    db.add(PaymentEvent(payment_id=payment.id, from_status="UNKNOWN", to_status="COMPLETED", reason="Settlement confirmed"))
                    enqueue_event(db,event_key=f"payment:{payment.id}:COMPLETED",event_type="payment.completed",aggregate_id=payment.id,
                        payload={"user_id":str(payment.user_id),"amount":str(payment.amount),"biller_code":biller_code})
                elif biller_status in {"refused", "failed", "rejected"}:
                    reason = "Biller settlement reports refusal"
                    refuse_unknown(db, payment, reason)
                    db.add(PaymentEvent(payment_id=payment.id, from_status="UNKNOWN", to_status="FAILED", reason=reason))
                    db.add(PaymentEvent(payment_id=payment.id, from_status="FAILED", to_status="REFUNDED", reason="Held funds released after settlement refusal"))
                    enqueue_event(db,event_key=f"payment:{payment.id}:FAILED",event_type="payment.failed",aggregate_id=payment.id,
                        payload={"user_id":str(payment.user_id),"reason":payment.failure_reason})
                paylink_status = payment.status
            elif biller_status in {"paid", "success"} and payment.amount != amount: difference = "AMOUNT_MISMATCH"
            elif biller_status in {"paid", "success"} and payment.status != "COMPLETED": difference = "PAID_BUT_NOT_COMPLETED"
            elif biller_status in {"refused", "failed", "rejected"} and payment.status == "COMPLETED": difference = "REFUSED_BUT_COMPLETED"
            db.add(ReconciliationItem(run_id=run.id,biller_reference=ref or None,paylink_reference=paylink_ref or (str(payment.id) if payment else None),
                amount=amount,biller_status=biller_status,paylink_status=paylink_status,difference_type=difference))
            items += 1
        # PayLink completed entries missing from the settlement file are also flagged.
        completed = db.scalars(select(Payment).join(Payment.service).where(Payment.service.has(biller_id=biller.id),Payment.status=="COMPLETED")).all()
        for payment in completed:
            if payment.biller_reference and payment.biller_reference not in seen:
                db.add(ReconciliationItem(run_id=run.id,biller_reference=payment.biller_reference,paylink_reference=str(payment.id),
                    amount=payment.amount,biller_status=None,paylink_status=payment.status,difference_type="MISSING_IN_SETTLEMENT")); items += 1
        unknowns = db.scalars(select(Payment).join(Payment.service).where(
            Payment.service.has(biller_id=biller.id), Payment.status == "UNKNOWN")).all()
        for payment in unknowns:
            if payment.biller_reference and payment.biller_reference not in seen:
                db.add(ReconciliationItem(run_id=run.id,biller_reference=payment.biller_reference,paylink_reference=str(payment.id),
                    amount=payment.amount,biller_status=None,paylink_status=payment.status,difference_type="UNKNOWN_NOT_IN_SETTLEMENT")); items += 1
        run.status="COMPLETED"; run.completed_at=now; db.commit()
        self._write_report(db, run, biller_code, path)
        return {"run_id":str(run.id),"status":run.status,"items":items}

    @staticmethod
    def _write_report(db: Session, run: ReconciliationRun, biller_code: str, path: Path) -> None:
        report_dir = Path(os.getenv("PAYLINK_RECONCILIATION_REPORT_DIR", "./reports/reconciliation"))
        report_dir.mkdir(parents=True, exist_ok=True)
        differences = db.scalars(select(ReconciliationItem).where(
            ReconciliationItem.run_id == run.id, ReconciliationItem.difference_type.is_not(None))).all()
        report = {"run_id":str(run.id),"biller_code":biller_code,"file_name":path.name,
                  "status":"COMPLETED","items":len(run.items),"generated_at":run.completed_at.isoformat(),
                  "differences":[{"reference":i.biller_reference,"type":i.difference_type} for i in differences]}
        (report_dir / f"{path.stem}.report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    def run_pending(self, db: Session) -> int:
        if not self.directory.exists(): return 0
        count=0
        for path in sorted(self.directory.glob("*.csv")):
            try:
                result=self.run_file(db,path)
                if result["status"] == "COMPLETED": count += 1
            except Exception:
                db.rollback(); raise
        return count

    def run_daily_if_due(self, db: Session, now: datetime | None = None) -> int:
        """Run the prior-day settlement batch once per UTC day after the configured hour."""
        now = now or datetime.now(UTC)
        hour = int(os.getenv("PAYLINK_RECONCILIATION_UTC_HOUR", "1"))
        if now.hour < hour:
            return 0
        marker = db.get(SystemConfig, "worker.reconciliation.last_run_date")
        if marker and marker.config_value == now.date().isoformat():
            return 0
        if not self.directory.exists() or not any(self.directory.glob("*.csv")):
            return 0  # do not consume today's schedule before the settlement files arrive
        processed = self.run_pending(db)
        marker = db.get(SystemConfig, "worker.reconciliation.last_run_date")
        if marker:
            marker.config_value = now.date().isoformat()
        else:
            db.add(SystemConfig(config_key="worker.reconciliation.last_run_date", config_value=now.date().isoformat()))
        db.commit()
        return processed
