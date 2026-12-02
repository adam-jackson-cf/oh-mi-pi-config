"""Typed subprocess capture for seam tests."""

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict, Unpack


class RunOptions(TypedDict, total=False):
    cwd: Path
    env: Mapping[str, str]
    timeout: float
    check: bool


def run_text(
    argv: Sequence[str], **options: Unpack[RunOptions]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, **options)


def run_bytes(
    argv: Sequence[str], *, data: bytes | None = None, **options: Unpack[RunOptions]
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(argv, capture_output=True, input=data, **options)
