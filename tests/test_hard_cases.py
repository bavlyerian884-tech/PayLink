"""One automated test per hard case in brief section 2.7."""

import threading
from decimal import Decimal

from app.billers.adapters import BillerAdapterFactory
from app.domain.state import Status
from tests.helpers import customer_with_balance, new_system


def test_case1_duplicate_request_charges_once():
    s = new_system()
    cust, _, wallet = customer_with_balance(s)
    first = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "K-1", "M-1")
    second = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "K-1", "M-1")
    assert first is second
    assert first.status == Status.COMPLETED
    assert wallet.held == Decimal("0.00")
    assert wallet.available == Decimal(1000) - Decimal("352.50")


def test_case2_slow_biller_makes_payment_unknown_and_keeps_money_held():
    s = new_system()
    s.mocks["electroco"].latency_seconds = 12  # brief: ElectroCo takes 12 s, timeout is 10 s
    cust, _, wallet = customer_with_balance(s)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "K-2", "M-2")
    assert p.status == Status.UNKNOWN
    assert wallet.held == Decimal("352.50")  # not refunded automatically
    assert any(n.text.startswith("Your payment is being processed") for n in
               [d for d in s.notifications.deliveries])


def test_case3_refusal_fails_releases_hold_and_sends_reason():
    s = new_system()
    s.mocks["aquaco"].add_bill("ACC-9", Decimal(100))
    cust, _, wallet = customer_with_balance(s)
    p = s.payments.pay(cust, "AQUACO", "WATER", Decimal(350), "K-3", "ACC-9")
    assert p.status == Status.REFUNDED
    assert p.failure_reason == "Amount exceeds bill"
    assert wallet.held == Decimal("0.00")
    assert wallet.available == Decimal("1000.00")
    sent = [d for d in s.notifications.deliveries if d.status == "delivered" and "Amount exceeds bill" in d.text]
    assert sent, "customer should get an SMS with the clear reason"


def test_case4_racing_payments_one_succeeds_balance_never_negative():
    s = new_system()
    cust, _, wallet = customer_with_balance(s, amount="400")  # covers one 352.50 payment only
    results = []

    def attempt(key):
        results.append(s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), key, "M-4"))

    threads = [threading.Thread(target=attempt, args=(f"R-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    statuses = sorted(p.status.value for p in results)
    assert statuses == ["completed", "rejected"]
    assert wallet.available >= 0
    assert wallet.available == Decimal("47.50")


def test_case5_sms_outage_does_not_stop_payment_and_message_marked_undelivered():
    s = new_system()
    sms, _ = s.notifications.channels_raw
    sms.outage = True
    cust, _, _ = customer_with_balance(s)
    p = s.payments.pay(cust, "ELECTROCO", "ELECTRICITY", Decimal(350), "K-5", "M-5")
    assert p.status == Status.COMPLETED
    sms_records = [d for d in s.notifications.deliveries if d.channel == "sms"]
    assert sms_records[-1].status == "undelivered"
    assert sms_records[-1].attempts == 4  # first try + 3 retries


def test_case6_duplicate_callback_completes_once_and_is_logged():
    s = new_system()
    cust, _, wallet = customer_with_balance(s)
    p = s.payments.pay(cust, "TOPUPNET", "MOBILE", Decimal(100), "K-6", "01000000000")
    assert p.status == Status.SENT_TO_BILLER  # accepted, waiting for callback
    body = s.mocks["topupnet"].send_callback(p.biller_reference, success=True)
    assert s.deliver_topup_callback(body) is True
    assert s.deliver_topup_callback(body) is False
    assert p.status == Status.COMPLETED
    assert any("already completed" in msg for msg in s.payments.ignored)
    assert wallet.held == Decimal("0.00")


def test_case7_settlement_difference_is_flagged():
    s = new_system()
    s.mocks["aquaco"].add_bill("ACC-7", Decimal(100))
    cust, _, _ = customer_with_balance(s)
    failed = s.payments.pay(cust, "AQUACO", "WATER", Decimal(350), "K-7", "ACC-7")
    assert failed.status == Status.REFUNDED
    failed.biller_reference = "AQ-SETTLED-1"  # biller says it paid this one
    from app.reconciliation.service import SettlementLine
    report = s.reconciliation.reconcile("AQUACO", [SettlementLine("AQ-SETTLED-1", Decimal(350), "paid")])
    assert [d.kind for d in report.differences] == ["PAID_BUT_NOT_COMPLETED"]


def test_case8_new_biller_needs_only_an_adapter_and_configuration():
    from app.billers.adapters import ElectroCoAdapter
    from app.billers.mock_servers import ElectroCoMock
    from app.domain.catalog import Service
    from app.domain.fees import Fixed

    class GasAdapter(ElectroCoAdapter):
        biller_code = "GASCO"

    BillerAdapterFactory.register("GASCO", GasAdapter)
    s = new_system()
    s.catalog.add_biller("GASCO", "GasCo")
    s.catalog.add_service(Service("GASCO", "GAS", "Gas", 5, 5000, ("customer_reference",)))
    s.fees.set_rule("GASCO", "GAS", Fixed(Decimal("3.00")))
    s.payments.gateway.register(GasAdapter(ElectroCoMock(), 10))
    cust, _, _ = customer_with_balance(s)
    p = s.payments.pay(cust, "GASCO", "GAS", Decimal(200), "K-8", "M-8")
    assert p.status == Status.COMPLETED
    assert p.fee == Decimal("3.00")
