from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class CheckoutPorts:
    price_lookup: Callable[[str], int]
