"""Wallets with an append-only ledger. Balances are computed, never overwritten."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from threading import RLock
from uuid import UUID, uuid4

from app.core.clock import Clock, SystemClock
from app.domain.money import money


class WalletError(Exception):
    pass


class InsufficientFunds(WalletError):
    pass


class LedgerType(str, Enum):
    TOP_UP = "top_up"
    HOLD = "hold"
    RELEASE = "release"
    CAPTURE = "capture"
    REFUND = "refund"
    COMMISSION = "commission"


# (effect on available, effect on held) per entry type. Sign +1 or -1 times amount.
EFFECTS = {
    LedgerType.TOP_UP: (1, 0),
    LedgerType.HOLD: (-1, 1),
    LedgerType.RELEASE: (1, -1),
    LedgerType.CAPTURE: (0, -1),
    LedgerType.REFUND: (1, 0),
    LedgerType.COMMISSION: (1, 0),
}


@dataclass(frozen=True)
class LedgerEntry:
    wallet_id: UUID
    entry_type: LedgerType
    amount: Decimal
    reference: str
    created_at: datetime
    id: UUID = field(default_factory=uuid4)


@dataclass
class Account:
    customer_id: UUID
    verified: bool = False
    active: bool = True
    id: UUID = field(default_factory=uuid4)


@dataclass
class Wallet:
    account_id: UUID
    id: UUID = field(default_factory=uuid4)
    entries: list[LedgerEntry] = field(default_factory=list)

    def _sum(self, index: int) -> Decimal:
        total = Decimal("0.00")
        for entry in self.entries:
            sign = EFFECTS[entry.entry_type][index]
            total += sign * entry.amount
        return money(total)

    @property
    def available(self) -> Decimal:
        return self._sum(0)

    @property
    def held(self) -> Decimal:
        return self._sum(1)


class WalletService:
    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or SystemClock()
        self.accounts: dict[UUID, Account] = {}
        self.wallets: dict[UUID, Wallet] = {}
        self._wallet_of_account: dict[UUID, UUID] = {}
        self._lock = RLock()

    def create_account(self, customer_id: UUID, verified: bool = False) -> tuple[Account, Wallet]:
        with self._lock:
            account = Account(customer_id=customer_id, verified=verified)
            wallet = Wallet(account_id=account.id)
            self.accounts[account.id] = account
            self.wallets[wallet.id] = wallet
            self._wallet_of_account[account.id] = wallet.id
            return account, wallet

    def wallet_for(self, account_id: UUID) -> Wallet:
        if account_id not in self._wallet_of_account:
            raise WalletError("Account not found")
        return self.wallets[self._wallet_of_account[account_id]]

    def _post(self, wallet: Wallet, kind: LedgerType, amount: Decimal, reference: str) -> LedgerEntry:
        entry = LedgerEntry(wallet.id, kind, money(amount), reference, self.clock.now())
        wallet.entries.append(entry)
        return entry

    def _require_positive(self, amount: Decimal) -> Decimal:
        amount = money(amount)
        if amount <= 0:
            raise WalletError("Amount must be positive")
        return amount

    def top_up(self, wallet_id: UUID, amount: Decimal, reference: str) -> LedgerEntry:
        amount = self._require_positive(amount)
        with self._lock:
            return self._post(self.wallets[wallet_id], LedgerType.TOP_UP, amount, reference)

    def hold(self, wallet_id: UUID, amount: Decimal, reference: str) -> LedgerEntry:
        amount = self._require_positive(amount)
        with self._lock:
            wallet = self.wallets[wallet_id]
            if not self.accounts[wallet.account_id].active:
                raise WalletError("Account is not active")
            if wallet.available < amount:
                raise InsufficientFunds("Insufficient available balance")
            return self._post(wallet, LedgerType.HOLD, amount, reference)

    def capture(self, wallet_id: UUID, amount: Decimal, reference: str) -> LedgerEntry:
        amount = self._require_positive(amount)
        with self._lock:
            wallet = self.wallets[wallet_id]
            if wallet.held < amount:
                raise WalletError("Insufficient held balance")
            return self._post(wallet, LedgerType.CAPTURE, amount, reference)

    def release(self, wallet_id: UUID, amount: Decimal, reference: str) -> LedgerEntry:
        amount = self._require_positive(amount)
        with self._lock:
            wallet = self.wallets[wallet_id]
            if wallet.held < amount:
                raise WalletError("Insufficient held balance")
            return self._post(wallet, LedgerType.RELEASE, amount, reference)

    def credit_commission(self, wallet_id: UUID, amount: Decimal, reference: str) -> LedgerEntry:
        amount = self._require_positive(amount)
        with self._lock:
            return self._post(self.wallets[wallet_id], LedgerType.COMMISSION, amount, reference)

    def set_active(self, account_id: UUID, active: bool) -> None:
        with self._lock:
            self.accounts[account_id].active = active
