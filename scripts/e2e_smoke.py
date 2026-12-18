#!/usr/bin/env python3
"""End-to-end smoke test against a RUNNING PayLink stack (standard library only).

    python scripts/e2e_smoke.py [base_url]        default http://127.0.0.1:8000

Pays an electricity bill through the ElectroCo mock, repeats the request with the same
Idempotency-Key (must not charge twice), makes AquaCo refuse an over-bill payment (hold must be
released), and waits for the asynchronous TopUpNet callback. Exit code 0 = everything passed.
"""

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
API = f"{BASE}/api/v1"


def call(method, path, body=None, token=None, key=None, expect=(200, 201)):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if key:
        headers["Idempotency-Key"] = key
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        status, text = error.code, error.read().decode()
    if status not in expect:
        raise AssertionError(f"{method} {path} -> HTTP {status}: {text}")
    return json.loads(text) if text else {}


def check(condition, message):
    print(("PASS  " if condition else "FAIL  ") + message)
    if not condition:
        raise SystemExit(1)


def balance(token):
    return Decimal(str(call("GET", "/wallet", token=token)["available_balance"]))


def main():
    phone = "010" + str(uuid.uuid4().int)[:8]
    call("POST", "/auth/register", {"full_name": "Smoke Test", "phone": phone,
                                    "password": "smoke-test-password"})
    token = call("POST", "/auth/login", {"phone": phone, "password": "smoke-test-password"})["access_token"]
    call("POST", "/wallet/top-ups", {"amount": "1000.00"}, token, key=f"fund-{phone}")
    check(balance(token) == Decimal("1000.00"), "wallet topped up to 1000.00 EGP")

    inquiry = call("POST", "/inquiries", {"biller_code": "ELECTROCO", "service_code": "ELECTRICITY",
                                          "customer_reference": "METER-123"}, token)
    check(Decimal(str(inquiry["bill_amount"])) == Decimal("350.00")
          and Decimal(str(inquiry["total_amount"])) == Decimal("352.50"),
          "ElectroCo inquiry: bill 350.00 + fee 2.50 = 352.50")

    pay_body = {"biller_code": "ELECTROCO", "service_code": "ELECTRICITY",
                "customer_reference": "METER-123", "amount": "350.00"}
    first = call("POST", "/payments", pay_body, token, key=f"pay-{phone}")
    second = call("POST", "/payments", pay_body, token, key=f"pay-{phone}")
    check(first["status"] == "COMPLETED", "ElectroCo payment COMPLETED through the mock biller service")
    check(first["id"] == second["id"], "repeated Idempotency-Key returns the same payment")
    check(balance(token) == Decimal("647.50"), "charged exactly once (1000.00 - 352.50 = 647.50)")

    before = balance(token)
    refused = call("POST", "/payments", {"biller_code": "AQUACO", "service_code": "WATER",
                                         "customer_reference": "WATER-123", "amount": "200.00"},
                   token, key=f"water-{phone}")
    check(refused["status"] in {"FAILED", "REFUNDED"}, f"AquaCo refused over-bill payment ({refused['status']})")
    check(balance(token) == before, "hold released: balance unchanged after the refused payment")

    topup = call("POST", "/payments", {"biller_code": "TOPUPNET", "service_code": "MOBILE",
                                       "customer_reference": "01012345678", "amount": "50.00"},
                 token, key=f"mobile-{phone}")
    check(topup["status"] in {"SENT_TO_BILLER", "FUNDS_HELD", "COMPLETED"},
          f"TopUpNet accepted asynchronously ({topup['status']})")
    deadline, status = time.time() + 90, topup["status"]
    while status != "COMPLETED" and time.time() < deadline:
        time.sleep(2)
        status = call("GET", f"/payments/{topup['id']}", token=token)["status"]
    check(status == "COMPLETED", "TopUpNet callback completed the payment")
    print("ALL SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
