import json

import requests

from .pricing import price_for


def checkout(skus: list[str]) -> str:
    total = sum(price_for(sku) for sku in skus)
    requests.post("https://shop.invalid/orders", data=json.dumps({"total": str(total)}))
    return str(total)
