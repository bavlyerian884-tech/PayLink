"""Adapters translate each biller's protocol into the canonical PayLink answer.

Canonical answer: {"status": success|refused|timeout|pending, "reference": str|None, "reason": str}
Any answer we cannot interpret, and any transport error, becomes "timeout" (Unknown).
We never release money on a guess.
"""

import hashlib
import hmac
import json
import os
from abc import ABC, abstractmethod
from collections.abc import Callable
from decimal import Decimal
from typing import ClassVar
from xml.etree import ElementTree as ET

from .mock_servers import AquaCoMock, ElectroCoMock, TopUpNetMock

Transport = Callable[[str], tuple[float, str]]


def _timeout(reason: str) -> dict:
    return {"status": "timeout", "reference": None, "reason": reason}


class BillerAdapter(ABC):
    biller_code: str = ""

    def __init__(self, timeout_seconds: float) -> None:
        self.timeout_seconds = timeout_seconds

    @abstractmethod
    def build_pay_request(self, service_code: str, amount: Decimal,
                          customer_reference: str, idempotency_key: str) -> str: ...

    @abstractmethod
    def parse_pay_response(self, body: str) -> dict: ...

    @abstractmethod
    def build_status_request(self, reference: str) -> str: ...

    @abstractmethod
    def parse_status_response(self, body: str) -> dict: ...

    @abstractmethod
    def send_pay(self, raw: str) -> tuple[float, str]: ...

    @abstractmethod
    def send_status(self, raw: str) -> tuple[float, str]: ...

    def inquire(self, service_code: str, customer_reference: str) -> dict:
        return {"status": "unsupported", "amount": None,
                "reason": f"Live inquiry is not supported by {self.biller_code}"}

    def pay(self, service_code: str, amount: Decimal, customer_reference: str,
            idempotency_key: str) -> dict:
        raw = self.build_pay_request(service_code, amount, customer_reference, idempotency_key)
        try:
            latency, body = self.send_pay(raw)
        except Exception as exc:  # noqa: BLE001 - connection errors: outcome unknown
            return _timeout(f"{self.biller_code} transport error: {exc}")
        if latency > self.timeout_seconds:
            return _timeout(f"{self.biller_code} did not answer within {self.timeout_seconds}s")
        try:
            return self.parse_pay_response(body)
        except Exception:  # noqa: BLE001 - unreadable answer: outcome unknown
            return _timeout(f"{self.biller_code} returned an unreadable answer")

    def status(self, reference: str) -> dict:
        try:
            latency, body = self.send_status(self.build_status_request(reference))
            if latency > self.timeout_seconds:
                return _timeout("status query timed out")
            return self.parse_status_response(body)
        except Exception as exc:  # noqa: BLE001 - failed status query: still unknown
            return _timeout(f"status query failed: {exc}")


class ElectroCoAdapter(BillerAdapter):
    """REST + JSON. Amounts in EGP as strings."""

    biller_code = "ELECTROCO"

    def __init__(self, transport: ElectroCoMock, timeout_seconds: float) -> None:
        super().__init__(timeout_seconds)
        self.transport = transport

    def build_pay_request(self, service_code, amount, customer_reference, idempotency_key):
        return json.dumps({
            "meterNo": customer_reference,
            "serviceCode": service_code,
            "amountEGP": f"{amount:.2f}",
            "ref": idempotency_key,
        })

    def parse_pay_response(self, body):
        data = json.loads(body)
        if data["result"] == "PAID":
            return {"status": "success", "reference": data["txnId"], "reason": ""}
        return {"status": "refused", "reference": None, "reason": data.get("message", "Declined")}

    def build_status_request(self, reference):
        return reference

    def parse_status_response(self, body):
        data = json.loads(body)
        if data["result"] == "PAID":
            return {"status": "success", "reference": data["txnId"], "reason": ""}
        return {"status": "pending", "reference": None, "reason": "not paid"}

    def send_pay(self, raw):
        return self.transport.pay(raw)

    def send_status(self, raw):
        return self.transport.status(raw)


class ElectroCoV2Adapter(BillerAdapter):
    """ElectroCo REST/JSON v2 with integer piasters and HMAC-SHA256 signing.

    The legacy ElectroCoAdapter above remains available for v1 compatibility.
    """

    biller_code = "ELECTROCO"
    KEY_ID = "paylink-primary"

    def __init__(self, transport: ElectroCoMock, timeout_seconds: float,
                 signing_secret: str | None = None) -> None:
        super().__init__(timeout_seconds)
        self.transport = transport
        self.signing_secret = signing_secret or os.getenv(
            "ELECTROCO_V2_HMAC_SECRET", "local-electroco-v2-test-secret-change-me"
        )
        if len(self.signing_secret.encode("utf-8")) < 32:
            raise ValueError("ELECTROCO_V2_HMAC_SECRET must be at least 32 bytes")

    @staticmethod
    def _amount_piasters(amount: Decimal) -> int:
        if not amount.is_finite() or amount <= 0:
            raise ValueError("ElectroCo v2 amount must be a positive finite value")
        piasters = amount * 100
        if piasters != piasters.to_integral_value():
            raise ValueError("ElectroCo v2 amount must have at most two decimal places")
        return int(piasters)

    def _sign(self, raw: str) -> dict[str, str]:
        digest = hmac.new(self.signing_secret.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256)
        return {"X-ElectroCo-Key-Id": self.KEY_ID,
                "X-ElectroCo-Signature": "sha256=" + digest.hexdigest()}

    def inquire(self, service_code: str, customer_reference: str) -> dict:
        raw = json.dumps({
            "apiVersion": "2",
            "meterNumber": customer_reference,
            "productCode": service_code,
        }, sort_keys=True, separators=(",", ":"))
        try:
            latency, body = self.transport.inquire(raw, self._sign(raw))
            if latency > self.timeout_seconds:
                return {"status": "timeout", "amount": None, "reason": "ElectroCo inquiry timed out"}
            data = json.loads(body)
            if data.get("inquiryStatus") == "FOUND":
                piasters = data.get("billAmountPiasters")
                if not isinstance(piasters, int) or isinstance(piasters, bool) or piasters <= 0:
                    return {"status": "error", "amount": None, "reason": "ElectroCo returned an invalid bill amount"}
                return {"status": "success", "amount": Decimal(piasters) / Decimal(100), "reason": ""}
            return {"status": "not_found", "amount": None,
                    "reason": data.get("failureMessage", "No bill found")}
        except Exception as exc:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
            return {"status": "timeout", "amount": None, "reason": f"ElectroCo inquiry failed: {exc}"}

    def build_pay_request(self, service_code, amount, customer_reference, idempotency_key):
        return json.dumps({
            "apiVersion": "2",
            "meterNumber": customer_reference,
            "productCode": service_code,
            "amountPiasters": self._amount_piasters(amount),
            "clientReference": idempotency_key,
        }, sort_keys=True, separators=(",", ":"))

    def parse_pay_response(self, body):
        data = json.loads(body)
        if data.get("paymentStatus") == "SUCCESS":
            return {"status": "success", "reference": data["billerTransactionId"], "reason": ""}
        if data.get("paymentStatus") == "FAILED":
            return {"status": "refused", "reference": None,
                    "reason": data.get("failureMessage", "ElectroCo declined payment")}
        return {"status": "pending", "reference": data.get("billerTransactionId"),
                "reason": data.get("message", "Payment is pending")}

    def build_status_request(self, reference):
        return json.dumps({"apiVersion": "2", "billerTransactionId": reference},
                          sort_keys=True, separators=(",", ":"))

    def parse_status_response(self, body):
        return self.parse_pay_response(body)

    def send_pay(self, raw):
        return self.transport.pay(raw, self._sign(raw))

    def send_status(self, raw):
        return self.transport.status(raw, self._sign(raw))


class AquaCoAdapter(BillerAdapter):
    """SOAP-style XML. Different field names and error codes."""

    biller_code = "AQUACO"

    def __init__(self, transport: AquaCoMock, timeout_seconds: float) -> None:
        super().__init__(timeout_seconds)
        self.transport = transport

    def inquire(self, service_code: str, customer_reference: str) -> dict:
        root = ET.Element("InquiryRequest")
        ET.SubElement(root, "Account").text = customer_reference
        ET.SubElement(root, "Service").text = service_code
        raw = ET.tostring(root, encoding="unicode")
        try:
            latency, body = self.transport.inquire(raw)
            if latency > self.timeout_seconds:
                return {"status": "timeout", "amount": None, "reason": "AquaCo inquiry timed out"}
            response = ET.fromstring(body)
            if response.findtext("Code") == "00":
                amount = Decimal(response.findtext("Amount", "0"))
                if amount <= 0:
                    return {"status": "error", "amount": None, "reason": "AquaCo returned an invalid bill amount"}
                return {"status": "success", "amount": amount, "reason": ""}
            return {"status": "not_found", "amount": None,
                    "reason": response.findtext("Message") or f"AquaCo error {response.findtext('Code', '')}"}
        except Exception as exc:  # noqa: BLE001 - biller/provider failure must degrade to Unknown or retry
            return {"status": "timeout", "amount": None, "reason": f"AquaCo inquiry failed: {exc}"}

    def build_pay_request(self, service_code, amount, customer_reference, idempotency_key):
        root = ET.Element("PaymentRequest")
        ET.SubElement(root, "Account").text = customer_reference
        ET.SubElement(root, "Amount").text = f"{amount:.2f}"
        ET.SubElement(root, "Service").text = service_code
        ET.SubElement(root, "RequestId").text = idempotency_key
        return ET.tostring(root, encoding="unicode")

    def parse_pay_response(self, body):
        root = ET.fromstring(body)
        code = root.findtext("Code", "")
        if code == "00":
            return {"status": "success", "reference": root.findtext("TxnId"), "reason": ""}
        message = root.findtext("Message") or f"AquaCo error {code}"
        return {"status": "refused", "reference": None, "reason": message}

    def build_status_request(self, reference):
        return reference

    def parse_status_response(self, body):
        root = ET.fromstring(body)
        if root.findtext("Code") == "00":
            return {"status": "success", "reference": root.findtext("TxnId"), "reason": ""}
        return {"status": "pending", "reference": None, "reason": "not paid"}

    def send_pay(self, raw):
        return self.transport.pay(raw)

    def send_status(self, raw):
        return self.transport.status(raw)


class TopUpNetAdapter(BillerAdapter):
    """Asynchronous: 'accepted' means pending until the callback arrives."""

    biller_code = "TOPUPNET"

    def __init__(self, transport: TopUpNetMock, timeout_seconds: float) -> None:
        super().__init__(timeout_seconds)
        self.transport = transport

    def build_pay_request(self, service_code, amount, customer_reference, idempotency_key):
        return json.dumps({
            "msisdn": customer_reference,
            "product": service_code,
            "amount": f"{amount:.2f}",
            "clientRef": idempotency_key,
        })

    def parse_pay_response(self, body):
        data = json.loads(body)
        if data["state"] == "accepted":
            return {"status": "pending", "reference": data["id"], "reason": ""}
        return {"status": "refused", "reference": None, "reason": data.get("reason", "Rejected")}

    def build_status_request(self, reference):
        return reference

    def parse_status_response(self, body):
        data = json.loads(body)
        if data.get("state") == "success":
            return {"status": "success", "reference": data["id"], "reason": ""}
        if data.get("state") == "failed":
            return {"status": "refused", "reference": data["id"], "reason": "Failed at operator"}
        return {"status": "pending", "reference": data["id"], "reason": ""}

    def parse_callback(self, body: str) -> tuple[str, str]:
        """Return (biller_reference, outcome) where outcome is 'success' or 'refused'."""
        data = json.loads(body)
        outcome = "success" if data["result"] == "success" else "refused"
        return data["id"], outcome

    def send_pay(self, raw):
        return self.transport.pay(raw)

    def send_status(self, raw):
        return self.transport.status(raw)


class BillerAdapterFactory:
    """Creates the right adapter for a biller code. Adding a biller = registering one class."""

    _registry: ClassVar[dict[str, type[BillerAdapter]]] = {
        "ELECTROCO": ElectroCoV2Adapter,
        "AQUACO": AquaCoAdapter,
        "TOPUPNET": TopUpNetAdapter,
    }

    @classmethod
    def register(cls, biller_code: str, adapter_class: type[BillerAdapter]) -> None:
        cls._registry[biller_code.upper()] = adapter_class

    @classmethod
    def create(cls, biller_code: str, transport, timeout_seconds: float) -> BillerAdapter:
        adapter_class = cls._registry.get(biller_code.upper())
        if adapter_class is None:
            raise KeyError(f"No adapter registered for biller {biller_code}")
        return adapter_class(transport, timeout_seconds)


class BillerRouter:
    """The gateway the payment module sees. It knows the billers, not their protocols."""

    def __init__(self) -> None:
        self._adapters: dict[str, BillerAdapter] = {}

    def register(self, adapter: BillerAdapter) -> None:
        self._adapters[adapter.biller_code] = adapter

    def _adapter(self, biller_code: str) -> BillerAdapter:
        adapter = self._adapters.get(biller_code.upper())
        if adapter is None:
            raise KeyError(f"Biller {biller_code} is not integrated")
        return adapter

    def inquire(self, biller_code: str, service_code: str, customer_reference: str) -> dict:
        try:
            adapter = self._adapter(biller_code)
        except KeyError as exc:
            return {"status": "unsupported", "amount": None, "reason": str(exc)}
        return adapter.inquire(service_code, customer_reference)

    def pay(self, biller_code: str, service_code: str, amount: Decimal,
            customer_reference: str, idempotency_key: str) -> dict:
        try:
            adapter = self._adapter(biller_code)
        except KeyError as exc:
            return {"status": "refused", "reference": None, "reason": str(exc)}
        return adapter.pay(service_code, amount, customer_reference, idempotency_key)

    def status(self, biller_code: str, service_code: str, biller_reference: str) -> dict:
        return self._adapter(biller_code).status(biller_reference)
