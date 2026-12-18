"""Composition root: wires the modules together. The only place that knows every module."""

from dataclasses import dataclass

from app.billers.adapters import BillerAdapterFactory, BillerRouter, TopUpNetAdapter
from app.billers.mock_servers import AquaCoMock, ElectroCoMock, TopUpNetMock
from app.billers.transports import (
    HttpAquaCoTransport,
    HttpElectroCoTransport,
    HttpTopUpNetTransport,
)
from app.core.audit import AuditLog
from app.core.clock import Clock, SystemClock
from app.core.config import BillerEndpoints, BusinessRules
from app.core.events import EventBus
from app.domain.catalog import BillerCatalog, Service
from app.domain.fees import FeeTable
from app.domain.payments import PaymentService
from app.domain.wallet import WalletService
from app.notifications.service import NotificationService
from app.reconciliation.service import ReconciliationService
from app.retries.commands import RetryScheduler


@dataclass
class System:
    clock: Clock
    events: EventBus
    audit: AuditLog
    wallets: WalletService
    catalog: BillerCatalog
    fees: FeeTable
    payments: PaymentService
    notifications: NotificationService
    reconciliation: ReconciliationService
    retries: RetryScheduler
    mocks: dict
    topup_adapter: TopUpNetAdapter

    def deliver_topup_callback(self, body: str) -> bool:
        reference, outcome = self.topup_adapter.parse_callback(body)
        return self.payments.callback("TOPUPNET", reference, outcome)


class _Channel:
    """In-memory SMS / push channel. A test can make it fail to simulate an outage."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.outage = False
        self.sent: list[tuple[str, str]] = []

    def send(self, recipient: str, text: str) -> None:
        if self.outage:
            raise ConnectionError(f"{self.name} provider is down")
        self.sent.append((recipient, text))


def build_system(clock: Clock | None = None, rules: BusinessRules | None = None,
                 endpoints: BillerEndpoints | None = None) -> System:
    rules = rules or BusinessRules()
    endpoints = endpoints or BillerEndpoints.from_env()
    clock = clock or SystemClock()
    events = EventBus()
    audit = AuditLog(clock)
    wallets = WalletService(clock)

    catalog = BillerCatalog()
    catalog.add_biller("ELECTROCO", "ElectroCo")
    catalog.add_biller("AQUACO", "AquaCo")
    catalog.add_biller("TOPUPNET", "TopUpNet")
    catalog.add_biller("NETCO", "NetCo")
    catalog.add_service(Service("ELECTROCO", "ELECTRICITY", "Electricity", 5, 10000, ("customer_reference",)))
    catalog.add_service(Service("AQUACO", "WATER", "Water", 5, 10000, ("customer_reference",)))
    catalog.add_service(Service("TOPUPNET", "MOBILE", "Mobile top-up", 5, 10000, ("customer_reference",)))

    fees = FeeTable(rules.agent_commission_percent)

    timeout = rules.biller_timeout_seconds
    if endpoints.mode == "http":  # separate mock biller containers: real network, real latency
        mocks = {}
        transports = {
            "ELECTROCO": HttpElectroCoTransport(endpoints.electroco_url, timeout),
            "AQUACO": HttpAquaCoTransport(endpoints.aquaco_url, timeout),
            "TOPUPNET": HttpTopUpNetTransport(endpoints.topupnet_url, timeout),
        }
    else:  # in-process mocks with simulated latency (fast, deterministic unit tests)
        mocks = {"electroco": ElectroCoMock(), "aquaco": AquaCoMock(), "topupnet": TopUpNetMock()}
        transports = {code: mocks[code.lower()] for code in ("ELECTROCO", "AQUACO", "TOPUPNET")}
    router = BillerRouter()
    router.register(BillerAdapterFactory.create("ELECTROCO", transports["ELECTROCO"], timeout))
    router.register(BillerAdapterFactory.create("AQUACO", transports["AQUACO"], timeout))
    topup_adapter = BillerAdapterFactory.create("TOPUPNET", transports["TOPUPNET"], timeout)
    router.register(topup_adapter)

    payments = PaymentService(wallets, catalog, fees, router, rules=rules,
                              clock=clock, events=events, audit=audit)

    sms, push = _Channel("sms"), _Channel("push")
    notifications = NotificationService(sms, push, rules)
    notifications.subscribe(events)
    notifications.channels_raw = (sms, push)

    return System(
        clock=clock, events=events, audit=audit, wallets=wallets, catalog=catalog, fees=fees,
        payments=payments, notifications=notifications,
        reconciliation=ReconciliationService(payments),
        retries=RetryScheduler(clock, rules.requery_delays_seconds),
        mocks=mocks, topup_adapter=topup_adapter,
    )
