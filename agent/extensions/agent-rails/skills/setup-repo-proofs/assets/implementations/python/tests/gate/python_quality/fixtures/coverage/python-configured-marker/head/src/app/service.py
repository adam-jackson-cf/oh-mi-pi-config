from typing import TYPE_CHECKING


def run() -> int:
    if TYPE_CHECKING:
        return 0
    return 1
