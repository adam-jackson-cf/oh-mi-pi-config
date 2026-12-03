"""Run pytest with disposable user data and keep fast tests in-process."""

import fcntl
import os
import sys
from collections.abc import Generator, Iterator
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

PROCESS_EVENTS = {
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.spawn",
    "os.fork",
    "os.forkpty",
}
NETWORK_EVENTS = {
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.gethostbyaddr",
    "socket.getnameinfo",
    "socket.sendto",
    "socket.sendmsg",
}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
WRITE_PATHS = {
    "os.remove": ((0, 1),),
    "os.rmdir": ((0, 1),),
    "os.mkdir": ((0, 2),),
    "os.rename": ((0, 2), (1, 3)),
    "os.link": ((0, 2), (1, 3)),
    "os.symlink": ((1, 2),),
    "os.truncate": ((0, None),),
    "os.chmod": ((0, 2),),
    "os.chown": ((0, 3),),
    "os.chflags": ((0, None),),
    "os.utime": ((0, 3),),
    "os.setxattr": ((0, None),),
    "os.removexattr": ((0, None),),
    "shutil.rmtree": ((0, 1),),
}

_fast = False
_checking_writes = False
_violations: list[str] = []


class IsolationError(RuntimeError):
    """An operation crossed a test isolation boundary."""


def isolation_error(message: str) -> IsolationError:
    _violations.append(message)
    return IsolationError(message)


def descriptor_path(fd: int) -> Path:
    getpath = getattr(fcntl, "F_GETPATH", None)
    if getpath is not None:
        path = fcntl.fcntl(fd, getpath, bytes(1024)).split(b"\0", 1)[0]
        return Path(os.fsdecode(path))
    return Path(os.readlink(f"/proc/self/fd/{fd}"))


def written_paths(event: str, args: tuple[object, ...]) -> Iterator[Path]:
    positions = WRITE_PATHS.get(event, ())
    if event == "open" and isinstance(args[2], int) and args[2] & WRITE_FLAGS:
        positions = ((0, None),)
    for index, directory in positions:
        value = args[index]
        if not isinstance(value, (str, bytes)):
            continue
        path = Path(os.fsdecode(value))
        fd = args[directory] if directory is not None else None
        if not path.is_absolute() and isinstance(fd, int) and fd >= 0:
            path = descriptor_path(fd) / path
        yield path


def pytest_configure(config: pytest.Config) -> None:
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    original_home = Path.home().resolve()
    if hasattr(config, "workerinput"):
        original_home = Path(os.environ["OMP_TEST_ORIGINAL_HOME"])
    env.setenv("OMP_TEST_ORIGINAL_HOME", str(original_home))

    scratch = TemporaryDirectory(
        prefix="omp-pytest-", dir=os.environ.get("OMP_TEST_SCRATCH")
    )
    config.add_cleanup(scratch.cleanup)
    home = Path(scratch.name).resolve()
    env.setenv("HOME", str(home))
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        directory = home / name.lower()
        directory.mkdir()
        env.setenv(f"XDG_{name}_HOME", str(directory))
    # The checkout can live inside the original home.
    env.setattr(sys, "dont_write_bytecode", True)

    install_guards(config, original_home, home)
    guard_directory_relative_opens(env)


def writes_to_original_home(path: Path, original_home: Path, home: Path) -> bool:
    # Check the target and the directory entry in case a symlink is replaced.
    return any(
        target.is_relative_to(original_home) and not target.is_relative_to(home)
        for target in (path.resolve(), path.parent.resolve() / path.name)
    )


def install_guards(config: pytest.Config, original_home: Path, home: Path) -> None:
    active = True

    def stop() -> None:
        nonlocal active
        active = False

    def audit(event: str, args: tuple[object, ...]) -> None:
        if not active:
            return
        if _fast and event in PROCESS_EVENTS:
            raise isolation_error(f"Fast tests cannot start processes ({event})")
        if _fast and event in NETWORK_EVENTS:
            raise isolation_error(f"Fast tests cannot use the network ({event})")
        if not _checking_writes:
            return
        for path in written_paths(event, args):
            if writes_to_original_home(path, original_home, home):
                raise isolation_error(
                    f"Tests cannot write to the original home ({event})"
                )

    sys.addaudithook(audit)
    config.add_cleanup(stop)


def guard_directory_relative_opens(env: pytest.MonkeyPatch) -> None:
    original_open = os.open

    @wraps(original_open)
    def guarded_open(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        # CPython's open audit event does not include dir_fd.
        if (
            _checking_writes
            and flags & WRITE_FLAGS
            and dir_fd is not None
            and dir_fd >= 0
        ):
            target = Path(os.fsdecode(path))
            if not target.is_absolute():
                path = descriptor_path(dir_fd) / target
        return original_open(path, flags, mode, dir_fd=dir_fd)

    env.setattr(os, "open", guarded_open)


@pytest.hookimpl(wrapper=True)
def pytest_collection() -> Generator[None, object, object]:
    global _checking_writes
    _checking_writes = True
    try:
        return (yield)
    finally:
        _checking_writes = False


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item) -> Generator[None, object, object]:
    global _checking_writes, _fast
    _violations.clear()
    _checking_writes = True
    _fast = item.get_closest_marker("fast") is not None
    try:
        return (yield)
    finally:
        _fast = False
        _checking_writes = False
        _violations.clear()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport() -> Generator[
    None, pytest.TestReport, pytest.TestReport
]:
    report = yield
    if _violations and report.passed:
        report.outcome = "failed"
        report.longrepr = "Test isolation violations: " + "; ".join(_violations)
    _violations.clear()
    return report
