"""HTTP transports: let the biller adapters talk to mock biller *services* over the network.

An adapter only needs ``pay / status / inquire`` returning ``(latency_seconds, raw_body)``. The
in-process mocks in ``mock_servers.py`` return a simulated latency; these classes return the real
measured latency instead. Any connection error or timeout is raised, and the adapter turns it
into the canonical ``timeout`` answer (payment becomes Unknown, money stays held).
"""

import time

import httpx

_clients: dict[tuple[str, float], httpx.Client] = {}


def _shared_client(base_url: str, timeout_seconds: float) -> httpx.Client:
    """One pooled client per biller, so building the system per request does not leak sockets."""
    key = (base_url, timeout_seconds)
    if key not in _clients:
        _clients[key] = httpx.Client(base_url=base_url, timeout=timeout_seconds)
    return _clients[key]


class _HttpTransport:
    def __init__(self, base_url: str, timeout_seconds: float,
                 client: httpx.Client | None = None) -> None:
        self.timeout_seconds = timeout_seconds
        self._client = client or _shared_client(base_url, timeout_seconds)

    def _call(self, method: str, path: str, **kwargs) -> tuple[float, str]:
        started = time.monotonic()
        response = self._client.request(method, path, timeout=self.timeout_seconds, **kwargs)
        latency = time.monotonic() - started
        if response.status_code >= 500:
            raise httpx.HTTPStatusError(
                f"biller answered HTTP {response.status_code}", request=response.request,
                response=response)
        return latency, response.text


class HttpElectroCoTransport(_HttpTransport):
    """ElectroCo v2: signed REST/JSON. The adapter supplies the signature headers."""

    def _json(self, path: str, raw: str, headers: dict[str, str] | None):
        merged = {**(headers or {}), "Content-Type": "application/json"}
        return self._call("POST", path, content=raw.encode("utf-8"), headers=merged)

    def inquire(self, raw: str, headers: dict[str, str] | None = None):
        return self._json("/v2/inquiries", raw, headers)

    def pay(self, raw: str, headers: dict[str, str] | None = None):
        return self._json("/v2/payments", raw, headers)

    def status(self, raw: str, headers: dict[str, str] | None = None):
        return self._json("/v2/payments/status", raw, headers)


class HttpAquaCoTransport(_HttpTransport):
    """AquaCo: SOAP-style XML over HTTP."""

    def _xml(self, path: str, raw: str):
        return self._call("POST", path, content=raw.encode("utf-8"),
                          headers={"Content-Type": "text/xml"})

    def inquire(self, raw: str):
        return self._xml("/soap/inquiry", raw)

    def pay(self, raw: str):
        return self._xml("/soap/payment", raw)

    def status(self, reference: str):
        return self._call("GET", f"/soap/status/{reference}")


class HttpTopUpNetTransport(_HttpTransport):
    """TopUpNet: asynchronous REST/JSON. The result arrives later on PayLink's callback URL."""

    def pay(self, raw: str):
        return self._call("POST", "/topups", content=raw.encode("utf-8"),
                          headers={"Content-Type": "application/json"})

    def status(self, reference: str):
        return self._call("GET", f"/topups/{reference}")
