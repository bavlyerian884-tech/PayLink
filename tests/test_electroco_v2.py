import hashlib
import hmac
import json
from decimal import Decimal

from app.billers.adapters import BillerAdapterFactory, ElectroCoV2Adapter
from app.billers.mock_servers import ElectroCoMock

SECRET = "unit-test-electroco-v2-secret-at-least-32-bytes"


def make_adapter():
    mock = ElectroCoMock(signing_secret=SECRET)
    return ElectroCoV2Adapter(mock, 10, signing_secret=SECRET), mock


def signed_headers(body, secret=SECRET):
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return {"X-ElectroCo-Key-Id": "paylink-primary", "X-ElectroCo-Signature": f"sha256={digest}"}


def test_factory_uses_electroco_v2_and_amount_is_integer_piasters():
    mock = ElectroCoMock(signing_secret=SECRET)
    adapter = BillerAdapterFactory.create("ELECTROCO", mock, 10)
    assert isinstance(adapter, ElectroCoV2Adapter)
    request = json.loads(adapter.build_pay_request("ELECTRICITY", Decimal("12.34"), "M-1", "ID-1"))
    assert request["amountPiasters"] == 1234
    assert request["apiVersion"] == "2"


def test_valid_signature_succeeds_and_records_piasters():
    adapter, mock = make_adapter()
    result = adapter.pay("ELECTRICITY", Decimal("35.50"), "M-2", "ID-2")
    assert result["status"] == "success"
    assert mock.paid[result["reference"]] == 3550


def test_invalid_signature_is_rejected_by_mock():
    mock = ElectroCoMock(signing_secret=SECRET)
    body = json.dumps({"apiVersion": "2", "meterNumber": "M", "productCode": "ELECTRICITY",
                       "amountPiasters": 100, "clientReference": "R"}, separators=(",", ":"))
    headers = signed_headers(body, "different-secret-at-least-32-bytes-long")
    _, response = mock.pay(body, headers)
    assert json.loads(response)["failureCode"] == "AUTH_INVALID"


def test_missing_signature_is_rejected_by_mock():
    mock = ElectroCoMock(signing_secret=SECRET)
    body = json.dumps({"apiVersion": "2", "amountPiasters": 100})
    _, response = mock.pay(body)
    assert json.loads(response)["failureCode"] == "AUTH_INVALID"


def test_incorrect_amounts_are_rejected_even_with_valid_signature():
    mock = ElectroCoMock(signing_secret=SECRET)
    for amount in (0, -1, 1.5, True, "100"):
        body = json.dumps({"apiVersion": "2", "meterNumber": "M", "productCode": "ELECTRICITY",
                           "amountPiasters": amount, "clientReference": "R"}, separators=(",", ":"))
        _, response = mock.pay(body, signed_headers(body))
        assert json.loads(response)["failureCode"] == "INVALID_REQUEST"


def test_adapter_rejects_fractional_piaster_amount_before_transport():
    adapter, _ = make_adapter()
    try:
        adapter.build_pay_request("ELECTRICITY", Decimal("1.001"), "M", "R")
    except ValueError as exc:
        assert "two decimal places" in str(exc)
    else:
        raise AssertionError("fractional piasters must be rejected")


def test_failed_transaction_maps_to_refused():
    adapter, mock = make_adapter()
    mock.refuse_with = "Meter is inactive"
    result = adapter.pay("ELECTRICITY", Decimal("10.00"), "M-3", "ID-3")
    assert result["status"] == "refused"
    assert result["reason"] == "Meter is inactive"


def test_status_requests_are_signed_and_return_success():
    adapter, _ = make_adapter()
    payment = adapter.pay("ELECTRICITY", Decimal("1.25"), "M-4", "ID-4")
    status = adapter.status(payment["reference"])
    assert status["status"] == "success"


def test_missing_or_invalid_status_signature_is_rejected():
    mock = ElectroCoMock(signing_secret=SECRET)
    body = json.dumps({"apiVersion": "2", "billerTransactionId": "EC2-UNKNOWN"},
                      separators=(",", ":"))
    _, missing = mock.status(body)
    assert json.loads(missing)["failureCode"] == "AUTH_INVALID"
    _, invalid = mock.status(body, signed_headers(body, "wrong-secret-at-least-32-bytes-long"))
    assert json.loads(invalid)["failureCode"] == "AUTH_INVALID"
