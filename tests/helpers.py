from decimal import Decimal
from uuid import uuid4

from app.composition import build_system
from app.core.clock import FakeClock


def new_system():
    return build_system(clock=FakeClock())


def customer_with_balance(system, amount="1000", verified=False):
    customer_id = uuid4()
    account, wallet = system.wallets.create_account(customer_id, verified=verified)
    system.wallets.top_up(wallet.id, Decimal(amount), "seed")
    return customer_id, account, wallet
