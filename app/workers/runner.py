"""Worker process entry point. Run with: python -m app.workers.runner [--once]."""
import argparse
import logging
import os
import time

from app.db.session import SessionLocal
from app.workers.notifications import NotificationWorker
from app.workers.outbox import OutboxWorker
from app.workers.payment_retries import PaymentRetryWorker
from app.workers.reconciliation import ReconciliationWorker

log = logging.getLogger("paylink.workers")


def run_once() -> dict:
    if SessionLocal is None: raise RuntimeError("Database is not configured; set DATABASE_URL")
    counts = {}
    with SessionLocal() as db:
        counts["outbox"] = OutboxWorker().run_once(db)
    with SessionLocal() as db:
        counts["notifications"] = NotificationWorker().run_once(db)
    with SessionLocal() as db:
        counts["payment_requeries"] = PaymentRetryWorker().run_once(db)
    settlement_dir = os.getenv("PAYLINK_SETTLEMENT_DIR", "./settlements")
    with SessionLocal() as db:
        counts["reconciliation_files"] = ReconciliationWorker(settlement_dir).run_daily_if_due(db)
    return counts


def run_forever(poll_seconds: float = 5.0) -> None:
    """Poll durable tables; DB locks/leases make multiple worker processes safe."""
    while True:
        try:
            counts = run_once()
            if any(counts.values()): log.info("Worker batch: %s", counts)
        except Exception:
            log.exception("Worker cycle failed; durable work remains available for retry")
        time.sleep(poll_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="PayLink durable background workers")
    parser.add_argument("--once", action="store_true", help="process one batch and exit")
    parser.add_argument("--poll-seconds", type=float, default=5.0)
    args = parser.parse_args()
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    if args.once: print(run_once())
    else: run_forever(args.poll_seconds)

if __name__ == "__main__": main()
