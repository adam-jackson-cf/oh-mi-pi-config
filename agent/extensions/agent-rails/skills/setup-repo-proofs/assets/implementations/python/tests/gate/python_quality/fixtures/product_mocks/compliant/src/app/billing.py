import json


def receipt(amount: int) -> str:
    return json.dumps({"amount": amount})
