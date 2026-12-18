"""Standalone HTTP mock biller services (one container per biller in docker compose).

Each service wraps the contract-following mock from ``mock_servers.py`` behind real HTTP, really
sleeps for the configured latency, and exposes ``/_admin/*`` endpoints so a demo or test can make
it fail on purpose (slow answer, refusal, duplicate callback). The admin endpoints are published
on 127.0.0.1 only in docker-compose.

Run one biller:  MOCK_BILLER=electroco uvicorn app.billers.mock_service:create_app_from_env --factory
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
from decimal import Decimal

import httpx
from fastapi import FastAPI, Request, Response
from pydantic import BaseModel

from .mock_servers import AquaCoMock, ElectroCoMock, TopUpNetMock

log = logging.getLogger("paylink.mock_biller")


class BehaviourIn(BaseModel):
    latency_seconds: float | None = None
    refuse_with: str | None = None
    clear_refusal: bool = False
    auto_callback_seconds: float | None = None


class BillIn(BaseModel):
    account: str
    amount: Decimal


class CallbackIn(BaseModel):
    reference: str
    success: bool = True
    repeat: int = 1


def _text(body: str, media_type: str) -> Response:
    return Response(content=body, media_type=media_type)


def _apply_behaviour(mock, body: BehaviourIn) -> dict:
    if body.latency_seconds is not None:
        mock.latency_seconds = max(0.0, body.latency_seconds)
    if hasattr(mock, "refuse_with"):
        if body.clear_refusal:
            mock.refuse_with = None
        elif body.refuse_with is not None:
            mock.refuse_with = body.refuse_with
    return {"latency_seconds": mock.latency_seconds, "refuse_with": getattr(mock, "refuse_with", None)}


def _electroco_app() -> FastAPI:
    app, mock = FastAPI(title="ElectroCo mock (API v2)"), ElectroCoMock()

    async def handle(request: Request, method: str) -> Response:
        raw = (await request.body()).decode("utf-8")
        headers = {k: v for k, v in request.headers.items()}
        # Header names are case-insensitive over HTTP; the mock looks them up in canonical case.
        canonical = {
            "X-ElectroCo-Key-Id": headers.get("x-electroco-key-id", ""),
            "X-ElectroCo-Signature": headers.get("x-electroco-signature", ""),
        }
        await asyncio.sleep(mock.latency_seconds)
        _, body = getattr(mock, method)(raw, canonical)
        return _text(body, "application/json")

    @app.post("/v2/inquiries")
    async def inquiries(request: Request): return await handle(request, "inquire")

    @app.post("/v2/payments")
    async def payments(request: Request): return await handle(request, "pay")

    @app.post("/v2/payments/status")
    async def payment_status(request: Request): return await handle(request, "status")

    @app.post("/_admin/bills")
    def add_bill(body: BillIn):
        mock.add_bill(body.account, body.amount)
        return {"ok": True}

    @app.post("/_admin/behaviour")
    def behaviour(body: BehaviourIn): return _apply_behaviour(mock, body)

    @app.get("/_admin/state")
    def state(): return {"paid": mock.paid, "latency_seconds": mock.latency_seconds,
                         "refuse_with": mock.refuse_with}

    return _with_health(app)


def _aquaco_app() -> FastAPI:
    app, mock = FastAPI(title="AquaCo mock (SOAP-style XML)"), AquaCoMock()

    @app.post("/soap/inquiry")
    async def inquiry(request: Request):
        raw = (await request.body()).decode("utf-8")
        await asyncio.sleep(mock.latency_seconds)
        return _text(mock.inquire(raw)[1], "text/xml")

    @app.post("/soap/payment")
    async def payment(request: Request):
        raw = (await request.body()).decode("utf-8")
        await asyncio.sleep(mock.latency_seconds)
        return _text(mock.pay(raw)[1], "text/xml")

    @app.get("/soap/status/{reference}")
    async def status(reference: str):
        await asyncio.sleep(mock.latency_seconds)
        return _text(mock.status(reference)[1], "text/xml")

    @app.post("/_admin/bills")
    def add_bill(body: BillIn):
        mock.add_bill(body.account, body.amount)
        return {"ok": True}

    @app.post("/_admin/behaviour")
    def behaviour(body: BehaviourIn): return _apply_behaviour(mock, body)

    @app.get("/_admin/state")
    def state(): return {"paid": mock.paid, "latency_seconds": mock.latency_seconds}

    return _with_health(app)


def _topupnet_app() -> FastAPI:
    app, mock = FastAPI(title="TopUpNet mock (async + callback)"), TopUpNetMock()
    settings = {"auto_callback_seconds": float(os.getenv("TOPUPNET_AUTO_CALLBACK_SECONDS", "5"))}
    background: set[asyncio.Task] = set()

    async def deliver(reference: str, success: bool, delay: float, repeat: int = 1) -> None:
        await asyncio.sleep(delay)
        body = mock.send_callback(reference, success)
        secret = os.getenv("TOPUPNET_CALLBACK_SECRET", "")
        signature = "sha256=" + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        url = os.getenv("PAYLINK_CALLBACK_URL", "http://app:8000/api/v1/callbacks/topupnet")
        for _ in range(max(1, repeat)):
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    answer = await client.post(url, content=body.encode(), headers={
                        "Content-Type": "application/json", "X-TopUpNet-Signature": signature})
                log.info("callback %s -> HTTP %s", reference, answer.status_code)
            except httpx.HTTPError as exc:
                log.warning("callback %s failed: %s", reference, exc)

    def schedule(coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    @app.post("/topups")
    async def topups(request: Request):
        raw = (await request.body()).decode("utf-8")
        await asyncio.sleep(mock.latency_seconds)
        _, body = mock.pay(raw)
        if settings["auto_callback_seconds"] > 0:  # real TopUpNet answers "accepted" first
            schedule(deliver(json.loads(body)["id"], True, settings["auto_callback_seconds"]))
        return _text(body, "application/json")

    @app.get("/topups/{reference}")
    async def topup_status(reference: str):
        await asyncio.sleep(mock.latency_seconds)
        return _text(mock.status(reference)[1], "application/json")

    @app.post("/_admin/behaviour")
    def behaviour(body: BehaviourIn):
        if body.auto_callback_seconds is not None:
            settings["auto_callback_seconds"] = body.auto_callback_seconds
        state = _apply_behaviour(mock, body)
        return {**state, "auto_callback_seconds": settings["auto_callback_seconds"]}

    @app.post("/_admin/callbacks")
    async def send_callback(body: CallbackIn):
        """Send (possibly duplicate) callbacks now, e.g. to demonstrate hard case 6."""
        await deliver(body.reference, body.success, 0, body.repeat)
        return {"sent": max(1, body.repeat)}

    @app.get("/_admin/state")
    def state(): return {"accepted": mock.accepted, **settings}

    return _with_health(app)


def _with_health(app: FastAPI) -> FastAPI:
    @app.get("/health")
    def health(): return {"status": "healthy"}
    return app


FACTORIES = {"electroco": _electroco_app, "aquaco": _aquaco_app, "topupnet": _topupnet_app}


def create_app(name: str) -> FastAPI:
    try:
        return FACTORIES[name.lower()]()
    except KeyError as exc:
        raise ValueError(f"Unknown mock biller {name!r}; choose one of {sorted(FACTORIES)}") from exc


def create_app_from_env() -> FastAPI:
    return create_app(os.environ["MOCK_BILLER"])
