def charge(amount: int) -> str:
    pass


def refund(amount: int) -> str:
    ...


def settle(amount: int) -> str:
    raise NotImplementedError


class Invoice:
    def render(self) -> str:
        raise NotImplementedError("render")


def void(amount: int) -> str:
    """Void a charge."""
    pass
