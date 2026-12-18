"""Business rules from brief section 2.6. Kept in one place, not scattered in code."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class BusinessRules:
    daily_limit_basic: Decimal = Decimal(5000)
    daily_limit_verified: Decimal = Decimal(30000)
    min_single_payment: Decimal = Decimal(5)
    max_single_payment: Decimal = Decimal(10000)
    velocity_max_payments: int = 5          # more than 5 in 60 s is blocked
    velocity_window_seconds: int = 60
    velocity_block_seconds: int = 600       # blocked for 10 minutes
    biller_timeout_seconds: float = 10.0
    requery_delays_seconds: tuple[int, ...] = (60, 300, 900)  # 1, 5, 15 minutes
    notification_retries: int = 3
    agent_commission_percent: Decimal = Decimal(40)


@dataclass(frozen=True)
class BillerEndpoints:
    """Where the biller services live. ``inprocess`` keeps the simulated mocks (unit tests);
    ``http`` talks to the mock biller containers started by docker compose."""

    mode: str = "inprocess"
    electroco_url: str = "http://mock-electroco:9000"
    aquaco_url: str = "http://mock-aquaco:9000"
    topupnet_url: str = "http://mock-topupnet:9000"

    @classmethod
    def from_env(cls) -> "BillerEndpoints":
        import os
        default = cls()
        return cls(
            mode=os.getenv("PAYLINK_BILLER_MODE", default.mode).lower(),
            electroco_url=os.getenv("ELECTROCO_BASE_URL", default.electroco_url),
            aquaco_url=os.getenv("AQUACO_BASE_URL", default.aquaco_url),
            topupnet_url=os.getenv("TOPUPNET_BASE_URL", default.topupnet_url),
        )
