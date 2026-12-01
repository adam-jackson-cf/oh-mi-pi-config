from collections.abc import Callable
from dataclasses import dataclass

PriceLookup = Callable[[str], int]


@dataclass(frozen=True)
class CheckoutPorts:
    price_lookup: PriceLookup
    currency: str
