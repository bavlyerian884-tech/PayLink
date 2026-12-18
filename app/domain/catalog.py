"""Biller catalog: billers, services, required fields, amount ranges, enable/disable (FR-6, FR-7)."""

from dataclasses import dataclass
from decimal import Decimal

from app.domain.money import money


class CatalogError(Exception):
    pass


@dataclass
class Biller:
    code: str
    name: str
    active: bool = True


@dataclass
class Service:
    biller_code: str
    service_code: str
    name: str
    min_amount: Decimal
    max_amount: Decimal
    required_fields: tuple[str, ...] = ()
    active: bool = True


class BillerCatalog:
    def __init__(self) -> None:
        self.billers: dict[str, Biller] = {}
        self.services: dict[tuple[str, str], Service] = {}

    def add_biller(self, code: str, name: str) -> Biller:
        code = code.strip().upper()
        if not code:
            raise CatalogError("Biller code cannot be empty")
        if code in self.billers:
            raise CatalogError("Biller already exists")
        self.billers[code] = Biller(code, name)
        return self.billers[code]

    def add_service(self, service: Service) -> Service:
        biller = service.biller_code.strip().upper()
        code = service.service_code.strip().upper()
        if biller not in self.billers:
            raise CatalogError("Biller not found")
        if (biller, code) in self.services:
            raise CatalogError("Service already exists")
        low, high = money(service.min_amount), money(service.max_amount)
        if low <= 0 or high < low:
            raise CatalogError("Invalid amount range")
        service.biller_code, service.service_code = biller, code
        service.min_amount, service.max_amount = low, high
        self.services[(biller, code)] = service
        return service

    def set_biller_active(self, code: str, active: bool) -> None:
        self.billers[code.strip().upper()].active = active

    def set_service_active(self, biller: str, code: str, active: bool) -> None:
        self.services[(biller.upper(), code.upper())].active = active

    def validate(self, biller_code: str, service_code: str, amount: Decimal,
                 customer_data: dict[str, str]) -> Service:
        biller = self.billers.get(biller_code.strip().upper())
        if biller is None:
            raise CatalogError("Biller not found")
        if not biller.active:
            raise CatalogError("Biller is disabled")
        service = self.services.get((biller_code.strip().upper(), service_code.strip().upper()))
        if service is None:
            raise CatalogError("Service not found")
        if not service.active:
            raise CatalogError("Service is disabled")
        if not service.min_amount <= money(amount) <= service.max_amount:
            raise CatalogError(
                f"Amount must be between {service.min_amount} and {service.max_amount} EGP for this service"
            )
        for name in service.required_fields:
            if not (customer_data.get(name) or "").strip():
                raise CatalogError(f"Missing required field: {name}")
        return service
