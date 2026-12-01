import decimal


def price_for(sku: str) -> decimal.Decimal:
    return decimal.Decimal(len(sku))
