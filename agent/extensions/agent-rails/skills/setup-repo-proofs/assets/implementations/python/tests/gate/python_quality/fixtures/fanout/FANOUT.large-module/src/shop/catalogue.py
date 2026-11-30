import httpx
import pydantic
import requests

from .pricing import price_for


def listing(skus: list[str]) -> list[int]:
    prices = []
    for sku in skus:
        prices.append(price_for(sku))
    return prices


CLIENTS = (httpx, pydantic, requests)
