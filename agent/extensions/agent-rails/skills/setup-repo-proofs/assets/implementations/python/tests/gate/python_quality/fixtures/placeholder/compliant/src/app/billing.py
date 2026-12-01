from abc import ABC, abstractmethod
from typing import Protocol, TypeVar, overload

T = TypeVar("T")


class Gateway(Protocol):
    def charge(self, amount: int) -> str:
        ...

    def refund(self, amount: int) -> str:
        pass


class Store(Protocol[T]):
    def load(self, key: str) -> T:
        ...


class Exporter(ABC):
    @abstractmethod
    def export(self) -> str:
        raise NotImplementedError


@overload
def parse(value: int) -> int:
    ...


@overload
def parse(value: str) -> str:
    ...


def parse(value: int | str) -> int | str:
    return value


def total(amounts: list[int]) -> int:
    return sum(amounts)
