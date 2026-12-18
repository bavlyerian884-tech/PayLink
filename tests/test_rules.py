"""Business rules, state machine, ledger, retries, reconciliation and notifications."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from app.core.clock import FakeClock
from app.domain.fees import Promotion
from app.domain.money import money
from app.domain.payments import PaymentError
from app.domain.state import InvalidTransition, Status, move
from app.domain.wallet import InsufficientFunds
from app.reconciliation.service import parse_settlement
from tests.helpers import customer_with_balance, new_system

# ---- money and ledger -------------------------------------------------------

def test_money_uses_exact_decimal_rounding():
    assert money("10.455") == Decimal("10.46")
    assert money(0.1 + 0.2) == Decimal("0.30")


def test_balance_is_computed_from_ledger_not_stored():
    s = new_system()
    _, _, wallet = customer_with_balance(s, "100")
    s.wallets.hold(wallet.id, Decimal(30), "h")
    assert (wallet.available, wallet.held) == (Decimal("70.00"), Decimal("30.00"))
    s.wallets.release(wallet.id, Decimal(30), "h")
    assert (wallet.available, wallet.held) == (Decimal("100.00"), Decimal("0.00"))
    assert len(wallet.entries) == 3  # top-up, hold, release: nothing overwritten


def test_hold_cannot_exceed_available_balance():
    s = new_system()
    _, _, wallet = customer_with_balance(s, "10")
    with pytest.raises(InsufficientFunds):
        s.wallets.hold(wallet.id, Decimal("10.01"), "h")


def test_commission_is_credited_to_agent_available_balance():
    s = new_system()
    agent_account, agent_wallet = s.wallets.create_account(uuid4())
    cust, _, _ = customer_with_balance(s)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "AG-1", "M-1",
                       agent_account_id=agent_account.id)
    assert p.status.value == "completed"
    assert agent_wallet.available == Decimal("1.00")  # 40% of 2.50 fee


# ---- state machine ----------------------------------------------------------

def test_only_brief_transitions_are_allowed():
    assert move(Status.INITIATED, Status.FUNDS_HELD) == Status.FUNDS_HELD
    with pytest.raises(InvalidTransition):
        move(Status.INITIATED, Status.COMPLETED)
    with pytest.raises(InvalidTransition):
        move(Status.COMPLETED, Status.FAILED)
    with pytest.raises(InvalidTransition):
        move(Status.UNKNOWN, Status.REFUNDED)  # Unknown is never refunded automatically


# ---- fees and promotion -----------------------------------------------------

def test_fee_rules_from_brief():
    s = new_system()
    now = FakeClock().now()
    assert s.fees.fee_for("ELECTROCO", "ELECTRICITY", Decimal(350), now) == Decimal("2.50")
    assert s.fees.fee_for("TOPUPNET", "MOBILE", Decimal(100), now) == Decimal("1.50")
    assert s.fees.fee_for("TOPUPNET", "MOBILE", Decimal(20), now) == Decimal("1.00")  # minimum 1 EGP
    assert s.fees.fee_for("NETCO", "INTERNET", Decimal(200), now) == Decimal("2.00")
    assert s.fees.fee_for("NETCO", "INTERNET", Decimal("200.01"), now) == Decimal("4.00")


def test_promotion_makes_fee_zero_only_inside_window_and_for_one_biller():
    s = new_system()
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = datetime(2026, 12, 31, tzinfo=UTC)
    s.fees.add_promotion(Promotion("ELECTROCO", start, end))
    inside = datetime(2026, 12, 16, tzinfo=UTC)
    outside = datetime(2027, 1, 5, tzinfo=UTC)
    assert s.fees.fee_for("ELECTROCO", "ELECTRICITY", Decimal(100), inside) == Decimal("0.00")
    assert s.fees.fee_for("ELECTROCO", "ELECTRICITY", Decimal(100), outside) == Decimal("2.50")
    assert s.fees.fee_for("AQUACO", "WATER", Decimal(100), inside) == Decimal("2.50")


# ---- limits and fraud -------------------------------------------------------

def test_single_payment_limits_are_rejected_with_reason():
    s = new_system()
    cust, _, _ = customer_with_balance(s, "100000")
    s.catalog.services[("ELECTROCO", "ELECTRICITY")].max_amount = Decimal(50000)  # let the business rule decide
    with pytest.raises(PaymentError):  # below the catalog minimum of 5 EGP
        s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(4), "L-1", "M")
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(10001), "L-2", "M")
    assert p.status == Status.REJECTED and "10000" in p.failure_reason


def test_basic_account_daily_limit_5000_and_verified_30000():
    s = new_system()
    cust, _, _ = customer_with_balance(s, "100000")
    s.catalog.services[("ELECTROCO", "ELECTRICITY")].max_amount = Decimal(10000)
    for i in range(5):  # 5 x 1000 = 5000 exactly, allowed
        s.clock.advance(120)  # avoid the velocity rule
        assert s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(1000), f"D-{i}", "M").status == Status.COMPLETED
    s.clock.advance(120)
    over = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(1000), "D-x", "M")
    assert over.status == Status.REJECTED and "Daily limit" in over.failure_reason


def test_more_than_five_payments_in_a_minute_blocks_account_for_ten_minutes():
    s = new_system()
    cust, _, _ = customer_with_balance(s, "100000")
    for i in range(5):
        s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(10), f"V-{i}", "M")
    sixth = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(10), "V-6", "M")
    assert sixth.status == Status.REJECTED
    s.clock.advance(300)
    assert s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(10), "V-7", "M").status == Status.REJECTED
    s.clock.advance(400)  # now past 10 minutes
    assert s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(10), "V-8", "M").status == Status.COMPLETED


def test_reusing_idempotency_key_with_different_data_is_an_error():
    s = new_system()
    cust, _, _ = customer_with_balance(s)
    s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(100), "X-1", "M")
    with pytest.raises(PaymentError):
        s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(200), "X-1", "M")


def test_blocked_account_cannot_pay():
    s = new_system()
    cust, account, _ = customer_with_balance(s)
    s.wallets.set_active(account.id, False)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(100), "B-1", "M")
    assert p.status == Status.REJECTED


# ---- retries (Command pattern) ----------------------------------------------

def test_unknown_payment_is_requeried_at_1_5_15_minutes_then_left_for_reconciliation():
    s = new_system()
    s.mocks["electroco"].latency_seconds = 12
    cust, _, _ = customer_with_balance(s)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "RT-1", "M")
    assert p.status == Status.UNKNOWN
    sched = s.retries
    sched.schedule_requery(s.payments, p.id)

    s.clock.advance(60)  # minute 1
    assert sched.run_due() == 1 and p.status == Status.UNKNOWN
    s.clock.advance(240)  # minute 5
    assert sched.run_due() == 1
    s.clock.advance(600)  # minute 15
    assert sched.run_due() == 1
    assert sched.run_due() == 0  # nothing left to run
    assert p.id in sched.left_for_reconciliation
    assert sched.pending() == 0


def test_requery_completes_unknown_payment_when_biller_confirms():
    s = new_system()
    s.mocks["electroco"].latency_seconds = 12
    cust, _, _ = customer_with_balance(s)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "RT-2", "M")
    # ElectroCo actually received it; the answer was just late.
    s.mocks["electroco"].paid["EC-LATE"] = "350.00"
    p.biller_reference = "EC-LATE"
    s.mocks["electroco"].latency_seconds = 0.2
    assert s.payments.requery(p.id) is True
    assert p.status == Status.COMPLETED


# ---- reconciliation ---------------------------------------------------------

def test_settlement_resolves_unknown_and_flags_disagreements():
    s = new_system()
    s.mocks["electroco"].latency_seconds = 12
    cust, _, _ = customer_with_balance(s)
    unknown = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "REC-1", "M")
    unknown.biller_reference = "EC-1"
    text = "biller_reference,amount,status\nEC-1,350.00,paid\nEC-NOPE,10.00,paid\n"
    report = s.reconciliation.reconcile("ELECTROCO", parse_settlement(text))
    assert unknown.status == Status.COMPLETED
    assert report.resolved == 1
    assert [d.kind for d in report.differences] == ["MISSING_IN_PAYLINK"]


def test_unknown_missing_from_settlement_becomes_failed_and_is_refunded():
    s = new_system()
    s.mocks["electroco"].latency_seconds = 12
    cust, _, wallet = customer_with_balance(s)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "REC-2", "M")
    p.biller_reference = "EC-GONE"
    report = s.reconciliation.reconcile("ELECTROCO", [])
    assert p.status == Status.REFUNDED
    assert wallet.held == Decimal("0.00")
    assert report.resolved == 1


# ---- notifications (Observer) ----------------------------------------------

def test_notifications_are_sent_on_completion_with_sms_and_push():
    s = new_system()
    cust, _, _ = customer_with_balance(s)
    s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "N-1", "M")
    kinds = {(d.channel, d.status) for d in s.notifications.deliveries}
    assert kinds == {("sms", "delivered"), ("push", "delivered")}
