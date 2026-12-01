class Ledger:
    def __init__(self) -> None:
        self.entries: list[int] = []

    def record(self, amount: int) -> None:
        self.entries.append(amount)

    def balance(self) -> int:
        return sum(self.entries)

    def clear(self) -> None:
        self.entries.clear()
