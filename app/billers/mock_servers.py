"""Mock biller servers. Each follows its contract and can be told to fail on purpose.

Mocks return (simulated_latency_seconds, raw_body). Latency is simulated so that tests
run instantly; the adapter compares it with the configured timeout.
"""

import hashlib
import hmac
import json
import os
import uuid
import xml.etree.ElementTree as ET
from decimal import Decimal


class ElectroCoMock:
    """ElectroCo v2 REST/JSON mock; verifies HMAC before processing requests."""

    KEY_ID = "paylink-primary"

    def __init__(self, signing_secret: str | None = None) -> None:
        self.latency_seconds = 0.2
        self.refuse_with: str | None = None
        self.paid: dict[str, int | str] = {}  # v2 values are piasters; legacy v1 values remain EGP strings
        # Deterministic demo bills; tests and local users can add/replace bills.
        self.bills: dict[str, int] = {"METER-123": 35000}
        self.signing_secret = signing_secret or os.getenv(
            "ELECTROCO_V2_HMAC_SECRET", "local-electroco-v2-test-secret-change-me"
        )

    def _verify(self, raw_body: str, headers: dict[str, str] | None) -> bool:
        if not headers:
            return False
        if headers.get("X-ElectroCo-Key-Id") != self.KEY_ID:
            return False
        supplied = headers.get("X-ElectroCo-Signature", "")
        expected = "sha256=" + hmac.new(
            self.signing_secret.encode("utf-8"), raw_body.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(supplied, expected)

    def add_bill(self, meter_number: str, amount_egp: Decimal) -> None:
        amount = amount_egp * 100
        if amount <= 0 or amount != amount.to_integral_value():
            raise ValueError("Bill amount must be positive with at most two decimal places")
        self.bills[meter_number] = int(amount)

    def inquire(self, raw_body: str, headers: dict[str, str] | None = None) -> tuple[float, str]:
        if not self._verify(raw_body, headers):
            return self.latency_seconds, json.dumps({
                "inquiryStatus": "FAILED", "failureCode": "AUTH_INVALID",
                "failureMessage": "Missing or invalid request signature"
            })
        try:
            request = json.loads(raw_body)
            if request.get("apiVersion") != "2" or not request.get("meterNumber"):
                raise ValueError
            meter = request["meterNumber"]
        except (ValueError, TypeError, json.JSONDecodeError):
            return self.latency_seconds, json.dumps({
                "inquiryStatus": "FAILED", "failureCode": "INVALID_REQUEST",
                "failureMessage": "Invalid inquiry request"
            })
        amount = self.bills.get(meter)
        if amount is None:
            return self.latency_seconds, json.dumps({
                "inquiryStatus": "NOT_FOUND", "failureCode": "METER_NOT_FOUND",
                "failureMessage": "No bill found for this meter number"
            })
        return self.latency_seconds, json.dumps({
            "inquiryStatus": "FOUND", "meterNumber": meter,
            "billAmountPiasters": amount, "currency": "EGP"
        })

    def pay(self, raw_body: str, headers: dict[str, str] | None = None) -> tuple[float, str]:
        # Backward-compatible v1 mock path: the v2 adapter always supplies signed headers.
        if headers is None:
            try:
                legacy = json.loads(raw_body)
                if "amountEGP" in legacy and "meterNo" in legacy:
                    txn = f"EC-{uuid.uuid4().hex[:10].upper()}"
                    self.paid[txn] = legacy["amountEGP"]
                    return self.latency_seconds, json.dumps({"result": "PAID", "txnId": txn})
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                pass
        if not self._verify(raw_body, headers):
            return self.latency_seconds, json.dumps({
                "paymentStatus": "FAILED", "failureCode": "AUTH_INVALID",
                "failureMessage": "Missing or invalid request signature"
            })
        try:
            request = json.loads(raw_body)
            amount = request["amountPiasters"]
            if (request.get("apiVersion") != "2" or not isinstance(amount, int)
                    or isinstance(amount, bool) or amount <= 0):
                raise ValueError("Invalid amount or API version")
            if not request.get("meterNumber") or not request.get("productCode") or not request.get("clientReference"):
                raise ValueError("Missing required field")
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return self.latency_seconds, json.dumps({
                "paymentStatus": "FAILED", "failureCode": "INVALID_REQUEST",
                "failureMessage": "Invalid v2 request or amountPiasters"
            })
        if self.refuse_with:
            return self.latency_seconds, json.dumps({
                "paymentStatus": "FAILED", "failureCode": "BILLER_DECLINED",
                "failureMessage": self.refuse_with
            })
        txn = f"EC2-{uuid.uuid4().hex[:10].upper()}"
        self.paid[txn] = amount
        return self.latency_seconds, json.dumps({
            "paymentStatus": "SUCCESS", "billerTransactionId": txn,
            "acceptedAmountPiasters": amount
        })

    def status(self, raw_body: str, headers: dict[str, str] | None = None) -> tuple[float, str]:
        # Legacy v1 status uses a plain transaction reference; v2 always sends signed JSON.
        if headers is None and not raw_body.lstrip().startswith("{"):
            if raw_body in self.paid:
                return self.latency_seconds, json.dumps({"txnId": raw_body, "result": "PAID"})
            return self.latency_seconds, json.dumps({"txnId": raw_body, "result": "NOT_FOUND"})
        if not self._verify(raw_body, headers):
            return self.latency_seconds, json.dumps({
                "paymentStatus": "FAILED", "failureCode": "AUTH_INVALID",
                "failureMessage": "Missing or invalid request signature"
            })
        try:
            request = json.loads(raw_body)
            reference = request["billerTransactionId"]
            if request.get("apiVersion") != "2" or not reference:
                raise ValueError
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return self.latency_seconds, json.dumps({
                "paymentStatus": "FAILED", "failureCode": "INVALID_REQUEST",
                "failureMessage": "Invalid status request"
            })
        if reference in self.paid:
            return self.latency_seconds, json.dumps({
                "paymentStatus": "SUCCESS", "billerTransactionId": reference,
                "acceptedAmountPiasters": self.paid[reference]
            })
        return self.latency_seconds, json.dumps({
            "paymentStatus": "PENDING", "billerTransactionId": reference,
            "message": "Transaction not found yet"
        })


class AquaCoMock:
    """Water: SOAP-style XML, slower, rejects payments above the bill amount."""

    def __init__(self) -> None:
        self.latency_seconds = 3.0
        self.bills: dict[str, Decimal] = {"WATER-123": Decimal("125.50")}  # account number -> amount due
        self.paid: dict[str, str] = {}

    def inquire(self, raw_body: str) -> tuple[float, str]:
        root = ET.fromstring(raw_body)
        account = root.findtext("Account", "")
        bill = self.bills.get(account)
        if bill is None:
            return self.latency_seconds, self._error("E101", "Unknown account")
        return self.latency_seconds, (
            f"<InquiryResponse><Code>00</Code><Account>{account}</Account>"
            f"<Amount>{bill:.2f}</Amount><Currency>EGP</Currency></InquiryResponse>"
        )

    def add_bill(self, account: str, amount: Decimal) -> None:
        self.bills[account] = amount

    def pay(self, raw_body: str) -> tuple[float, str]:
        root = ET.fromstring(raw_body)
        account = root.findtext("Account", "")
        amount = Decimal(root.findtext("Amount", "0"))
        bill = self.bills.get(account)

        if bill is None:
            return self.latency_seconds, self._error("E101", "Unknown account")
        if amount > bill:
            return self.latency_seconds, self._error("E202", "Amount exceeds bill")

        txn = f"AQ-{uuid.uuid4().hex[:10].upper()}"
        self.paid[txn] = account
        return self.latency_seconds, (
            f"<Response><Code>00</Code><TxnId>{txn}</TxnId></Response>"
        )

    def status(self, reference: str) -> tuple[float, str]:
        code = "00" if reference in self.paid else "404"
        return self.latency_seconds, f"<Response><Code>{code}</Code><TxnId>{reference}</TxnId></Response>"

    @staticmethod
    def _error(code: str, message: str) -> str:
        return f"<Response><Code>{code}</Code><Message>{message}</Message></Response>"


class TopUpNetMock:
    """Mobile top-up: asynchronous. Replies 'accepted' and calls back minutes later."""

    def __init__(self) -> None:
        self.latency_seconds = 0.3
        self.accepted: dict[str, str] = {}
        self.callback_sink = None  # set by the test or the app: callable(raw_json)

    def pay(self, raw_body: str) -> tuple[float, str]:
        request = json.loads(raw_body)
        ref = f"TN-{uuid.uuid4().hex[:10].upper()}"
        self.accepted[ref] = request["msisdn"]
        return self.latency_seconds, json.dumps({"state": "accepted", "id": ref})

    def status(self, reference: str) -> tuple[float, str]:
        return self.latency_seconds, json.dumps({"id": reference, "state": "pending"})

    def send_callback(self, reference: str, success: bool) -> str:
        """Simulate the minutes-later callback. Returns the raw body sent to PayLink."""
        body = json.dumps({"id": reference, "result": "success" if success else "failed"})
        if self.callback_sink is not None:
            self.callback_sink(body)
        return body
