"""Consumer contracts using real checkouts, fake Podman/systemd and local HTTP."""

import base64
import fcntl
import json
import os
import runpy
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from guardrails.host.process import run_text, start_logged

pytestmark = pytest.mark.seam

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci_gate.py"
PROCESS_TIMEOUT = 60
REPO = "fixture/project"
TOKEN_ENV = "CI_GATE_TEST_TOKEN"
# A context other than the default 'nuc-ci' proves the status context comes from the declared ci-gate section.
CONTEXT = "exact-head-gate"
GATE = {
    "command": ["bash", "gate script.sh", "a'b"],
    "context": CONTEXT,
    "audit": ["bash", "audit script.sh"],
}


def mentions(call: list[str], text: str) -> bool:
    return any(text in arg for arg in call)


def success_description(result: dict[str, Any]) -> str:
    times = result["timings"]
    return (
        f"success: passed (run {result['durationSeconds']:.0f}s "
        f"[boot {times['bootstrapSeconds']:.0f}s, audit {times['auditSeconds']:.0f}s, "
        f"gate {times['gateSeconds']:.0f}s], queued {result['queuedSeconds']:.0f}s)"
    )


FAKE = r"""import json, os, pathlib, subprocess, sys, time
name = pathlib.Path(sys.argv[1]).name
args = sys.argv[2:]
root = pathlib.Path(os.environ['FAKE_ROOT'])
with (root / (name + '.jsonl')).open('a') as out:
    out.write(json.dumps(args) + '\n')
if name == 'git':
    has_header = 'GIT_CONFIG_VALUE_0' in os.environ
    required = os.environ.get('FAKE_REQUIRED_AUTH')
    matches = required == os.environ.get('GIT_CONFIG_VALUE_0')
    with (root / 'git-env.jsonl').open('a') as out:
        out.write(json.dumps({
            'args': args, 'has_header': has_header, 'matches': matches,
            'count': os.environ.get('GIT_CONFIG_COUNT'),
            'key': os.environ.get('GIT_CONFIG_KEY_0'),
        }) + '\n')
    if 'fetch' in args and required and not matches:
        sys.exit(128)
    args = [os.environ['FAKE_REPO'] if a.startswith('https://github.com/') else a for a in args]
    sys.exit(subprocess.call([os.environ['REAL_GIT'], *args]))
if name == 'systemd-run':
    sys.exit(0)
if name == 'infisical':
    if os.environ.get('FAKE_INFISICAL_TOKEN'):
        os.environ['CI_GATE_TEST_TOKEN'] = os.environ['FAKE_INFISICAL_TOKEN']
    # The real ci_gate.py child still belongs in the coverage report.
    for suffix, name in [
        ("START", "COVERAGE_PROCESS_START"),
        ("FILE", "COVERAGE_FILE"),
        ("CONFIG", "COVERAGE_PROCESS_CONFIG"),
    ]:
        value = os.environ.pop("GATE_TEST_COVERAGE_" + suffix, "")
        if value:
            os.environ[name] = value
    os.execv(sys.executable, args[args.index('--') + 1:])
if args[:2] == ['image', 'inspect']:
    sys.exit(0)
if args[:2] == ['image', 'exists']:
    sys.exit(1)
if args[:2] == ['image', 'ls'] or args[0] == 'build':
    sys.exit(0)
if args[0] == 'run':
    src = pathlib.Path(args[args.index('-v') + 1].removesuffix(':/work:rw'))
    marker = root / ('entered-' + src.parent.name)
    marker.touch()
    if os.environ.get('BLOCK_RUN'):
        parent = os.getppid()
        expires = time.monotonic() + 60
        while os.getppid() == parent and time.monotonic() < expires:
            time.sleep(0.05)
    print('container gate output', flush=True)
    # Execute the real shell boundary; only Podman's bind mounts are translated.
    command = args[-1]
    for index, value in enumerate(args):
        if value == '-v':
            host, container, mode = args[index + 1].rsplit(':', 2)
            command = command.replace(container, host)
    sys.exit(subprocess.call(['bash', '-c', command], cwd=src))
sys.exit(0)
"""


class CiGateSeams(unittest.TestCase):
    """A temp source repo, fake git/Podman/systemd/Infisical on the CI_GATE_* paths and a local status API."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="ci-gate-test-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.git_env = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("GIT_", "CI_GATE_", "FAKE_"))
        }
        self.git_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.source = self.root / "repo"
        self.source.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Gate Test")
        self.git("config", "user.email", "gate@example.invalid")
        (self.source / ".devcontainer").mkdir()
        (self.source / ".devcontainer/devcontainer.json").write_text(
            json.dumps({
                "build": {"dockerfile": "Containerfile"},
                "postCreateCommand": ["echo", "setup words"],
                "customizations": {"ci-gate": GATE},
            })
        )
        (self.source / ".devcontainer/Containerfile").write_text("FROM test-image\n")
        (self.source / "gate script.sh").write_text("exit 0\n")
        (self.source / "audit script.sh").write_text("exit 0\n")
        self.sha = self.commit()
        self.requests: list[dict[str, Any]] = []
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                request = {
                    "path": self.path,
                    "headers": dict(self.headers),
                    "body": json.loads(
                        self.rfile.read(int(self.headers["Content-Length"]))
                    ),
                }
                requests.append(request)
                self.send_response(201)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        binary = self.root / "bin"
        binary.mkdir()
        real_git = shutil.which("git")
        assert real_git is not None, "the tests drive a real git"
        recorder = binary / "record.py"
        recorder.write_text(FAKE)
        for name in ("git", "podman", "systemd-run", "infisical"):
            file = binary / name
            file.write_text(
                "#!/bin/sh\n"
                'export GATE_TEST_COVERAGE_START="${COVERAGE_PROCESS_START-}"\n'
                'export GATE_TEST_COVERAGE_FILE="${COVERAGE_FILE-}"\n'
                'export GATE_TEST_COVERAGE_CONFIG="${COVERAGE_PROCESS_CONFIG-}"\n'
                "unset COVERAGE_PROCESS_START COVERAGE_FILE COVERAGE_PROCESS_CONFIG\n"
                f'exec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} "$0" "$@"\n'
            )
            file.chmod(0o755)
        repos = self.root / "repos.json"
        repos.write_text(json.dumps({REPO: {"tokenEnv": TOKEN_ENV}}))
        self.env = {
            **self.git_env,
            "CI_GATE_REPOS": str(repos),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "FAKE_ROOT": str(self.root),
            "FAKE_REPO": str(self.source),
            "REAL_GIT": real_git,
            "CI_GATE_GITHUB_API": f"http://127.0.0.1:{server.server_port}",
            "CI_GATE_INFISICAL_PROJECT": "test-project",
            "CI_GATE_INFISICAL_ENV": "test-env",
            TOKEN_ENV: "test-super-secret-token",
        }
        for name in ("git", "podman", "systemd-run", "infisical"):
            self.env["CI_GATE_" + name.upper().replace("-", "_")] = str(binary / name)
        self.children: list[subprocess.Popen[bytes]] = []
        self.addCleanup(self.stop_children)

    def stop_children(self) -> None:
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=PROCESS_TIMEOUT)

    def git(self, *args: str) -> str:
        return run_text(
            ["git", "-C", str(self.source), *args],
            env=self.git_env,
            timeout=PROCESS_TIMEOUT,
            check=True,
        ).stdout.strip()

    def commit(self) -> str:
        self.git("add", ".")
        self.git("commit", "--allow-empty", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def cli(
        self, *args: object, expected: int = 0, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        result = run_text(
            [sys.executable, str(SCRIPT), *map(str, args)],
            env=env or self.env,
            timeout=PROCESS_TIMEOUT,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        return result

    def job(self, sha: str | None = None) -> Path:
        return self.root / "state/ci-gate/jobs" / REPO / (sha or self.sha)

    def submit(self, sha: str | None = None) -> subprocess.CompletedProcess[str]:
        return self.cli("submit", REPO, sha or self.sha)

    def calls(self, name: str) -> list[Any]:
        file = self.root / (name + ".jsonl")
        return (
            [json.loads(line) for line in file.read_text().splitlines()]
            if file.exists()
            else []
        )

    def start_run(self) -> subprocess.Popen[bytes]:
        with (self.root / "run.log").open("wb") as output:
            child = start_logged(
                [sys.executable, str(SCRIPT), "run", str(self.job())],
                output=output,
                env={**self.env, "BLOCK_RUN": "1"},
            )
        self.children.append(child)
        return child

    def until(self, predicate: Callable[[], bool]) -> None:
        deadline = time.monotonic() + PROCESS_TIMEOUT
        while not predicate():
            assert time.monotonic() < deadline, (
                "Timed out waiting for fake process handshake"
            )
            time.sleep(0.01)

    def _assert_package_caches(self, online: list[str], offline: list[str]) -> None:
        caches = {
            "uv": "UV_CACHE_DIR",
            "bun": "BUN_INSTALL_CACHE_DIR",
            "go-mod": "GOMODCACHE",
            "go-build": "GOCACHE",
        }
        assert [online[i + 1] for i, arg in enumerate(online) if arg == "-e"] == [
            f"{variable}=/ci-gate-cache/{name}" for name, variable in caches.items()
        ]
        for name in caches:
            cache = self.root / "cache/ci-gate/packages" / REPO / name
            assert stat.S_IMODE(cache.stat().st_mode) == 0o700
            assert f"{cache}:/ci-gate-cache/{name}:rw" in online
        assert not mentions(offline, "/ci-gate-cache")
        assert [offline[i + 1] for i, arg in enumerate(offline) if arg == "-e"] == [
            "UV_OFFLINE=1",
            "UV_NO_SYNC=1",
        ]

    def test_submit_run_status_and_credentials_boundary(self) -> None:
        submitted = json.loads(self.submit().stdout)
        assert submitted["job"] == str(self.job())
        assert self.git("rev-parse", "HEAD") == self.sha
        assert (self.job() / "src/.git").is_dir()
        self.cli("run", self.job())
        result = json.loads(self.cli("status", REPO, self.sha).stdout)
        assert result["state"] == "success"
        assert result["sha"] == self.sha
        assert result["exitCode"] == 0
        assert result["context"] == CONTEXT
        assert json.loads((self.job() / "job.json").read_text())["context"] == CONTEXT
        assert not (self.job() / "src").exists()
        assert [r["body"]["state"] for r in self.requests] == [
            "pending",
            "pending",
            "success",
        ]
        assert [r["body"]["description"] for r in self.requests] == [
            "Queued on NUC (0s)",
            "Running on NUC (slot 0)",
            success_description(result),
        ]
        assert result["queuedSeconds"] >= 0
        assert all(
            value > 0 and value == round(value, 3)
            for value in result["timings"].values()
        )
        for request in self.requests:
            assert request["body"]["context"] == CONTEXT
            assert len(request["body"]["description"]) <= 140
            assert (
                request["headers"]["Authorization"] == "Bearer " + self.env[TOKEN_ENV]
            )
            assert {k.lower(): v for k, v in request["headers"].items()}[
                "x-github-api-version"
            ] == "2022-11-28"
            assert self.sha in request["path"]
        args, gate = [argv for argv in self.calls("podman") if argv[0] == "run"]
        assert "--network=none" not in args
        assert "--network=none" in gate
        mounted = args.index("-v") + 2
        assert gate[: mounted + 2] == [
            *args[:mounted],
            "--network=none",
            "--runtime-flag=network=none",
        ]
        assert "--runtime-flag=ignore-cgroups" in args
        assert "--runtime-flag=platform=kvm" in args
        assert args[args.index("--runtime") + 1] == "/usr/local/bin/runsc"
        build = next(argv for argv in self.calls("podman") if argv[0] == "build")
        assert "--runtime" not in build
        assert not any(arg.startswith("--runtime") for arg in build)
        assert "/usr/local/bin/runsc" not in build
        assert "echo 'setup words'" in args[-1]
        assert args[-1].endswith("exec bash 'audit script.sh'")
        assert gate[-1] == "exec bash 'gate script.sh' 'a'\"'\"'b'"
        assert not any(arg.startswith("--userns") for arg in args + gate)
        self._assert_package_caches(args, gate)
        assert "RuntimeMaxSec=2520" in self.calls("systemd-run")[0]
        assert (
            f"--setenv=XDG_CACHE_HOME={self.root / 'cache'}"
            in self.calls("systemd-run")[0]
        )
        assert "--env-host" not in args
        assert (
            self.env[TOKEN_ENV]
            not in json.dumps(self.calls("podman")) + (self.job() / "log").read_text()
        )
        for argv in self.calls("git"):
            assert self.env[TOKEN_ENV] not in json.dumps(argv)
            assert not any("Authorization:" in arg for arg in argv)
        self.cli("logs", REPO, self.sha, "--tail", 1)
        self.cli("wait", REPO, self.sha, "--timeout", 0)
        before = len(self.calls("systemd-run"))
        assert json.loads(self.submit().stdout) == result
        assert len(self.calls("systemd-run")) == before

    def test_infisical_fetch_credentials_are_ephemeral(self) -> None:
        token = self.env[TOKEN_ENV]
        header = (
            "Authorization: Basic "
            + base64.b64encode(("x-access-token:" + token).encode()).decode()
        )
        env = {**self.env, "FAKE_INFISICAL_TOKEN": token, "FAKE_REQUIRED_AUTH": header}
        del env[TOKEN_ENV]
        self.cli("submit", REPO, self.sha, env=env)
        fetch, publish = self.calls("infisical")
        assert fetch == [
            "run",
            "--projectId",
            "test-project",
            "--env",
            "test-env",
            "--",
            sys.executable,
            str(SCRIPT),
            "fetch",
            str(self.job()),
        ]
        assert publish[publish.index("--") + 3] == "publish"
        [call] = [call for call in self.calls("git-env") if "fetch" in call["args"]]
        assert call["count"] == "1"
        assert call["key"] == "http.https://github.com/.extraheader"
        assert call["has_header"]
        assert call["matches"]
        assert not any(
            call["has_header"]
            for call in self.calls("git-env")
            if "fetch" not in call["args"]
        )
        mirror = self.root / "data/ci-gate/mirrors" / (REPO + ".git")
        config = (mirror / "config").read_text()
        assert "extraheader" not in config.lower()
        for material in (
            config,
            json.dumps(self.calls("git")),
            json.dumps(self.calls("systemd-run")),
            (self.job() / "log").read_text(),
        ):
            assert token not in material
            assert header not in material

    def test_sigterm_records_timeout_and_removes_container(self) -> None:
        self.submit()
        child = self.start_run()
        self.until(lambda: (self.root / ("entered-" + self.sha)).exists())
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=PROCESS_TIMEOUT)
        assert child.returncode == 1
        result = json.loads((self.job() / "result.json").read_text())
        assert (result["state"], result["error"]) == ("error", "timeout")
        assert self.requests[-1]["body"]["state"] == "error"
        assert any(a[:2] == ["rm", "--force"] for a in self.calls("podman"))


def test_environment_cache_uses_the_git_index_and_reflink_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = runpy.run_path(str(SCRIPT))
    job = tmp_path / "job"
    src = job / "src"
    src.mkdir(parents=True)
    run_text(["git", "init", "-q", str(src)], check=True, timeout=PROCESS_TIMEOUT)
    (src / "uv.lock").write_text("fixture lock")
    run_text(
        ["git", "-C", str(src), "add", "uv.lock"], check=True, timeout=PROCESS_TIMEOUT
    )
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("CI_GATE_GIT", raising=False)
    if sys.platform == "darwin":
        # The Linux seam passes --reflink unchanged to GNU cp.
        cp = tmp_path / "cp"
        cp.write_text(
            '#!/bin/sh\n[ "$1" = --reflink=auto ] || exit 2\nshift\nexec /bin/cp "$@"\n'
        )
        cp.chmod(0o755)
        monkeypatch.setenv("CI_GATE_CP", str(cp))
    else:
        monkeypatch.delenv("CI_GATE_CP", raising=False)

    environment = src / ".venv"
    environment.mkdir()
    (environment / "installed").write_text("fixture payload")
    attempt = gate["Attempt"](job, {"repo": REPO})
    with (job / "log").open("w") as log:
        cache = gate["env_cache"](attempt, "test:tag", "true", None, log)
        assert cache is not None
        snapshot, dirs = cache
        assert ".venv" in dirs
        gate["save_env"](snapshot, src, dirs, log)
        shutil.rmtree(environment)
        assert gate["restore_env"](snapshot, src, dirs, log)
    assert (environment / "installed").read_text() == "fixture payload"


def test_hold_excludes_other_slot_owners_and_returns_the_command_exit(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    lockfile = state / "ci-gate/locks/slot-0"
    probe = """
import fcntl, sys
with open(sys.argv[1], 'a') as slot:
    try:
        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(7)
"""
    env = {**os.environ, "XDG_STATE_HOME": str(state), "CI_GATE_SLOTS": "1"}
    result = run_text(
        [
            sys.executable,
            str(SCRIPT),
            "hold",
            "--",
            "/bin/sh",
            "-c",
            'unset COVERAGE_PROCESS_START COVERAGE_FILE COVERAGE_PROCESS_CONFIG; exec "$@"',
            "probe",
            sys.executable,
            "-c",
            probe,
            str(lockfile),
        ],
        env=env,
        timeout=PROCESS_TIMEOUT,
    )
    assert result.returncode == 7, result.stderr
    assert "Holding gate slot 0" in result.stderr
    with lockfile.open("a") as released:
        fcntl.flock(released, fcntl.LOCK_EX | fcntl.LOCK_NB)
