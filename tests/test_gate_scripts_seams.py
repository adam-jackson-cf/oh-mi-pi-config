import ast
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from guardrails.host.process import run_text, start_logged

pytestmark = pytest.mark.seam

SOURCE = Path(__file__).resolve().parents[1]
PROCESS_TIMEOUT = 60
FAKE = r"""#!/bin/sh
name=${0##*/}

record() {
    case " $* " in
        *" audit "*|*" pip-audit "*|*govulncheck*) audit=true ;;
        *) audit=false ;;
    esac
    for arg do
        if [ -n "${FAKE_AUDIT_FAIL-}" ] && [ "$arg" = "$FAKE_AUDIT_FAIL" ]; then
            audit_failed=true
        fi
    done
    [ -z "${COVERAGE_FILE-}" ] || set -- "$@" "COVERAGE_FILE=$COVERAGE_FILE"
    [ -z "${NODE_V8_COVERAGE-}" ] || set -- "$@" "NODE_V8_COVERAGE=$NODE_V8_COVERAGE"
    [ -z "${UV_PROJECT_ENVIRONMENT-}" ] || set -- "$@" "UV_PROJECT_ENVIRONMENT=$UV_PROJECT_ENVIRONMENT"
    if "$audit"; then
        cwd_marker="cwd=$(pwd -P)"
        set -- "$@" "$cwd_marker"
        [ "${FAKE_AUDIT_FAIL-}" != "$cwd_marker" ] || audit_failed=true
    fi
    printf '%s\000' "$#" "$@" > "$FAKE_LOG.$$"
    cat "$FAKE_LOG.$$" >> "$FAKE_LOG"
}

audit_failed=false
record "$name" "$@"
case "$name:$1:$2:$3:$4" in
    uv:run:--locked:python:scripts/check_paths.py|uv:run:--locked:python:-)
        shift 3
        exec "$FAKE_PYTHON" "$@"
        ;;
esac
for arg do
    if [ "$name" = uv ] && [ "$arg" = --collect-only ]; then
        exit "${FAKE_COLLECT:-5}"
    fi
done
if [ -n "${FAKE_T2-}" ]; then
    case "$name:$1:$2:$3" in
        bun:test:*) framework=bun ;;
        uv:run:--locked:pytest) framework=pytest ;;
        *) framework= ;;
    esac
    if [ -n "$framework" ]; then
        if [ -n "${FAKE_T2_INTERRUPT-}" ]; then
            exec "$FAKE_PYTHON" "$FAKE_T2_INTERRUPT" "${FAKE_LOG%/*}/$framework.pids"
        fi
        if [ "$framework" = pytest ]; then
            printf '%s first\n' "$framework" >&2
        else
            printf '%s first\n' "$framework"
        fi
        while [ ! -e "${FAKE_LOG%/*}/release-$framework" ]; do sleep 0.01; done
        printf '%s last\n' "$framework"
        [ "$FAKE_T2" != "$framework" ] || exit 7
    fi
fi
if "$audit_failed"; then exit 1; fi
case "$name:$*" in
    bun:--version) printf '%s\n' "${FAKE_VERSION_BUN-}" ;;
    go:"env GOVERSION") printf '%s\n' "${FAKE_VERSION_GO-}" ;;
esac
exit 0
"""


@pytest.fixture
def checkout() -> Any:
    with tempfile.TemporaryDirectory(prefix="gate-scripts-") as scratch:
        root = Path(scratch) / "repo"
        for name in (
            "scripts/run-ci-quality-gates.sh",
            "scripts/run-test-tier.sh",
            "scripts/audit-dependencies.sh",
            "scripts/check_paths.py",
            "scripts/install-quality-gates.sh",
            ".githooks/pre-commit",
        ):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(SOURCE / name, root / name)
        for name in ("tests/unit.test.ts", "tests/flow-seams.test.ts", "readme.md"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("x\n")
        binary = Path(scratch) / "bin"
        binary.mkdir()
        for name in ("uv", "bun", "bunx", "go"):
            (binary / name).write_text(FAKE)
            (binary / name).chmod(0o755)
        (binary / "python3").write_text("#!/bin/sh\nexit 97\n")
        (binary / "python3").chmod(0o755)
        (binary / "nproc").write_text('#!/bin/sh\nprintf "%s\\n" "${FAKE_CPUS:-8}"\n')
        (binary / "nproc").chmod(0o755)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GIT_", "COVERAGE"))
        }
        env["PATH"] = f"{binary}{os.pathsep}{env['PATH']}"
        env["FAKE_PYTHON"] = sys.executable
        env["FAKE_LOG"] = str(Path(scratch) / "calls")
        git(root, env, "init", "-q")
        git(root, env, "config", "user.name", "Gate Test")
        git(root, env, "config", "user.email", "gate@example.invalid")
        git(root, env, "config", "core.hooksPath", ".githooks")
        git(root, env, "add", "-A")
        yield root, env


def git(root: Path, env: dict[str, str], *args: str) -> None:
    run_text(
        ["git", "-C", str(root), *args], env=env, timeout=PROCESS_TIMEOUT, check=True
    )


def run(
    root: Path, env: dict[str, str], *argv: str
) -> tuple[int, str, list[list[str]]]:
    Path(env["FAKE_LOG"]).unlink(missing_ok=True)
    result = run_text(["bash", *argv], cwd=root, env=env, timeout=PROCESS_TIMEOUT)
    log = Path(env["FAKE_LOG"])
    calls = []
    if log.exists():
        fields = iter(log.read_bytes().decode().split("\0")[:-1])
        for count in fields:
            calls.append([next(fields) for _ in range(int(count))])
    return result.returncode, result.stdout + result.stderr, calls


def pytest_runs(calls: list[list[str]]) -> list[list[str]]:
    return [
        call
        for call in calls
        if call[:4] == ["uv", "run", "--locked", "pytest"]
        and "--collect-only" not in call
    ]


def bun_runs(calls: list[list[str]]) -> list[list[str]]:
    return [call for call in calls if call[:2] == ["bun", "test"]]


def test_a_pytest_test_without_exactly_one_tier_marker_fails_the_tier(
    checkout: Any,
) -> None:
    root, env = checkout
    code, output, calls = run(
        root,
        {**env, "FAKE_COLLECT": "0"},
        "scripts/run-test-tier.sh",
        "t1",
        "--framework",
        "pytest",
    )
    assert code == 1
    assert "These pytest tests need exactly one tier marker, fast or seam." in output
    assert pytest_runs(calls) == []


def test_t1_runs_fast_pytest_under_the_guards_and_bun_files_outside_the_seams(
    checkout: Any,
) -> None:
    root, env = checkout
    code, output, calls = run(root, env, "scripts/run-test-tier.sh", "t1")
    assert code == 0, output
    assert [call for call in calls if call[0] == "go"] == []
    [bun] = bun_runs(calls)
    assert bun[2] == "--preload"
    assert bun[4:] == ["./tests/unit.test.ts"]
    assert "--timeout" not in bun
    [pytest_call] = pytest_runs(calls)
    assert pytest_call[-5:] == [
        "-p",
        "guardrails.commands.adapters.pytest.plugin",
        "--guardrails-guard=fast-tier,user-data",
        "-m",
        "fast",
    ]


@pytest.mark.parametrize(
    ("cpus", "bun_workers", "pytest_workers"),
    [(1, 1, 1), (2, 1, 1), (8, 3, 5), (16, 6, 10)],
)
def test_t2_runs_only_seams_under_the_user_data_guard_and_writes_both_reports(
    checkout: Any, cpus: int, bun_workers: int, pytest_workers: int
) -> None:
    root, env = checkout
    code, output, calls = run(
        root,
        {**env, "FAKE_CPUS": str(cpus)},
        "scripts/run-test-tier.sh",
        "t2",
        "--coverage",
        "/cov",
    )
    assert code == 0, output
    assert ["go", "env", "GOROOT"] in calls
    [bun] = bun_runs(calls)
    assert bun[2:5] == [
        "--coverage",
        "--coverage-reporter=lcov",
        "--coverage-dir=/cov/bun-t2",
    ]
    assert bun[5:8] == ["--timeout", "60000", f"--parallel={bun_workers}"]
    assert bun[8] == "--preload"
    assert bun[9].endswith("/bun-t2.preload.mjs")
    assert bun[10:] == ["./tests/flow-seams.test.ts", "NODE_V8_COVERAGE=/cov/node"]
    [pytest_call] = pytest_runs(calls)
    assert pytest_call[-12:] == [
        "-p",
        "guardrails.commands.adapters.pytest.plugin",
        "--guardrails-guard=user-data",
        "-m",
        "seam",
        "-n",
        str(pytest_workers),
        "--durations=25",
        "--cov",
        "--cov-append",
        "--cov-report=",
        "COVERAGE_FILE=/cov/python.coverage",
    ]


@pytest.mark.parametrize("framework", ["bun", "pytest"])
def test_t2_gives_a_single_framework_the_full_cpu_budget(
    checkout: Any, framework: str
) -> None:
    root, env = checkout
    code, output, calls = run(
        root, env, "scripts/run-test-tier.sh", "t2", "--framework", framework
    )
    assert code == 0, output
    if framework == "bun":
        [bun] = bun_runs(calls)
        assert "--parallel=8" in bun
        assert pytest_runs(calls) == []
    else:
        [pytest_call] = pytest_runs(calls)
        assert pytest_call[pytest_call.index("-n") + 1] == "8"
        assert bun_runs(calls) == []


@pytest.mark.parametrize(
    ("interrupt", "status"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
)
def test_interrupting_t2_terminates_both_runner_process_trees(
    checkout: Any, interrupt: signal.Signals, status: int
) -> None:
    root, env = checkout
    fixture = Path(env["FAKE_LOG"]).parent
    runner = fixture / "runner.py"
    runner.write_text(
        """import os
import signal
import subprocess
import sys
from pathlib import Path

ready = Path(sys.argv[1])
if len(sys.argv) == 2:
    signal.signal(signal.SIGTERM, lambda *_: None)
    subprocess.run([sys.executable, __file__, str(ready), "worker"], check=False)
else:
    pids = ready.with_suffix(".tmp")
    pids.write_text(f"{os.getppid()} {os.getpid()}")
    pids.rename(ready)
    signal.pause()
"""
    )
    scratch = fixture / "scratch"
    scratch.mkdir()
    ready = [fixture / "bun.pids", fixture / "pytest.pids"]
    log = fixture / "output"
    with log.open("wb") as output:
        child = start_logged(
            ["bash", "scripts/run-test-tier.sh", "t2"],
            output=output,
            cwd=root,
            env={
                **env,
                "FAKE_T2": "none",
                "FAKE_T2_INTERRUPT": str(runner),
                "TMPDIR": str(scratch),
            },
        )
    try:
        deadline = time.monotonic() + PROCESS_TIMEOUT
        while not all(path.exists() for path in ready):
            assert child.poll() is None, log.read_text()
            assert time.monotonic() < deadline, log.read_text()
            time.sleep(0.01)
        child.send_signal(interrupt)
        assert child.wait(timeout=5) == status, log.read_text()
        assert list(scratch.iterdir()) == []
        for path in ready:
            for pid in map(int, path.read_text().split()):
                with pytest.raises(ProcessLookupError):
                    os.kill(pid, 0)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        for path in ready:
            if path.exists():
                for pid in map(int, path.read_text().split()):
                    with suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize(
    ("frameworks", "failing"),
    [
        ("both", "none"),
        ("both", "bun"),
        ("both", "pytest"),
        ("bun", "bun"),
        ("pytest", "pytest"),
    ],
)
def test_t2_frameworks_stream_live_output_and_propagate_failures(
    checkout: Any, frameworks: str, failing: str
) -> None:
    root, env = checkout
    log = Path(env["FAKE_LOG"]).with_name("output")
    selected = ["bun", "pytest"] if frameworks == "both" else [frameworks]
    flags = [] if frameworks == "both" else ["--framework", frameworks]
    with log.open("wb") as output:
        child = start_logged(
            ["bash", "scripts/run-test-tier.sh", "t2", *flags],
            output=output,
            cwd=root,
            env={**env, "FAKE_T2": failing},
        )

    def wait_for(lines: set[str]) -> None:
        deadline = time.monotonic() + PROCESS_TIMEOUT
        while not lines.issubset(log.read_text().splitlines()):
            assert child.poll() is None, log.read_text()
            assert time.monotonic() < deadline, log.read_text()
            time.sleep(0.01)

    try:
        wait_for({f"{framework} first" for framework in selected})
        if frameworks == "both" and failing != "none":
            log.with_name(f"release-{failing}").touch()
            wait_for({f"{failing} last"})
            assert child.poll() is None, "the tier must wait for the other framework"
    finally:
        for framework in ("bun", "pytest"):
            log.with_name(f"release-{framework}").touch()
        code = child.wait(timeout=PROCESS_TIMEOUT)
    output_text = log.read_text()
    assert code == (0 if failing == "none" else 7), output_text
    assert sorted(output_text.splitlines()) == sorted(
        f"{framework} {phase}" for framework in selected for phase in ("first", "last")
    )


@pytest.mark.parametrize(
    "argv",
    [["t3"], ["t1", "--framework", "jest"], ["t1", "--coverage"], ["t1", "--surprise"]],
)
def test_test_tier_usage_errors_exit_two(tmp_path: Path, argv: list[str]) -> None:
    result = run_text(
        ["bash", str(SOURCE / "scripts/run-test-tier.sh"), *argv],
        cwd=tmp_path,
        timeout=PROCESS_TIMEOUT,
    )
    assert result.returncode == 2
    assert "Usage:" in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("staged", "bun_t2", "pytest_t2"),
    [
        ("orca-plugins/chat.css", False, False),
        ("tests/test_extra.py", False, True),
        ("tests/extra.test.ts", True, False),
        ("tools/oxlint/anti-slop/rules/extra.ts", True, False),
        ("agent/extensions/new.ts", True, True),
    ],
)
def test_commit_tier_runs_the_t2_seams_a_staged_path_reaches(
    checkout: Any, staged: str, bun_t2: bool, pytest_t2: bool
) -> None:
    root, env = checkout
    git(root, env, "commit", "-qm", "base", "--no-verify")
    (root / staged).parent.mkdir(parents=True, exist_ok=True)
    (root / staged).write_text("x\n")
    git(root, env, "add", staged)
    code, output, calls = run(
        root, env, "scripts/run-ci-quality-gates.sh", "--tier", "commit"
    )
    assert code == 0, output
    assert (
        "T2 bun seams skipped: no staged path reaches them." not in output
    ) is bun_t2
    assert (
        "T2 pytest seams skipped: no staged path reaches them." not in output
    ) is pytest_t2
    assert (
        any(
            call[-5:] == ["-m", "seam", "-n", "8", "--durations=25"]
            for call in pytest_runs(calls)
        )
        is pytest_t2
    )
    assert (
        any("./tests/flow-seams.test.ts" in call for call in bun_runs(calls)) is bun_t2
    )


def audit_calls(calls: list[list[str]]) -> list[list[str]]:
    return [call for call in calls if call[-1].startswith("cwd=")]


def track(root: Path, env: dict[str, str], *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x\n")
    git(root, env, "add", *paths)


def test_dependency_audit_audits_every_discovered_lock_where_it_lives(
    checkout: Any,
) -> None:
    root, env = checkout
    track(
        root,
        env,
        "bun.lock",
        "uv.lock",
        "engine/uv.lock",
        "engine/requirements-pytest.lock",
        "tools/checks/go.sum",
        "tests/fixtures/frozen/bun.lock",
    )
    code, output, calls = run(root, env, "scripts/audit-dependencies.sh")
    assert code == 0, output
    real = root.resolve()
    assert sorted(audit_calls(calls)) == sorted([
        ["bun", "audit", f"cwd={real}"],
        [
            "uv",
            "audit",
            "--locked",
            "--preview-features",
            "audit-command",
            f"cwd={real}",
        ],
        [
            "uv",
            "audit",
            "--locked",
            "--preview-features",
            "audit-command",
            f"cwd={real / 'engine'}",
        ],
        [
            "uv",
            "run",
            "--locked",
            "pip-audit",
            "--requirement",
            "engine/requirements-pytest.lock",
            "--require-hashes",
            "--disable-pip",
            "--progress-spinner",
            "off",
            f"cwd={real}",
        ],
        [
            "go",
            "run",
            "golang.org/x/vuln/cmd/govulncheck@v1.10.0",
            "./...",
            f"cwd={real / 'tools' / 'checks'}",
        ],
    ])
    assert "Dependency audit passed." in output


def test_one_failing_audit_fails_the_step_after_every_lock_is_audited(
    checkout: Any,
) -> None:
    root, env = checkout
    track(root, env, "bun.lock", "engine/uv.lock", "uv.lock")
    failing = f"cwd={(root / 'engine').resolve()}"
    code, output, calls = run(
        root, {**env, "FAKE_AUDIT_FAIL": failing}, "scripts/audit-dependencies.sh"
    )
    assert code == 1
    assert len(audit_calls(calls)) == 3
    assert "Dependency audit failed for: engine/uv.lock" in output


def test_a_lock_no_auditor_reads_fails_the_audit(checkout: Any) -> None:
    root, env = checkout
    track(root, env, "web/pnpm-lock.yaml")
    code, output, _ = run(root, env, "scripts/audit-dependencies.sh")
    assert code == 1
    assert "No dependency auditor for web/pnpm-lock.yaml." in output


def test_the_commit_tier_blocks_on_the_dependency_audit(checkout: Any) -> None:
    root, env = checkout
    track(root, env, "bun.lock")
    failing = f"cwd={root.resolve()}"
    code, output, calls = run(
        root,
        {**env, "FAKE_AUDIT_FAIL": failing},
        "scripts/run-ci-quality-gates.sh",
        "--tier",
        "commit",
    )
    assert code == 1
    assert ["bun", "audit", failing] in calls
    assert "Dependency audit failed for: bun.lock" in output
    assert bun_runs(calls) == []


def test_the_ci_tier_leaves_the_networked_dependency_audit_to_its_own_step(
    checkout: Any,
) -> None:
    root, env = checkout
    track(root, env, "bun.lock", "uv.lock")
    code, output, calls = run(
        root,
        {**env, "FAKE_AUDIT_FAIL": f"cwd={root.resolve()}"},
        "scripts/run-ci-quality-gates.sh",
        "--tier",
        "ci",
    )
    assert code == 0, output
    offline_lock = ["uv", "lock", "--locked", "--offline", "-q"]
    assert calls[:2] == [
        offline_lock,
        [*offline_lock, "--project", "agent/extensions/agent-rails/engine"],
    ]
    assert audit_calls(calls) == []
    assert len(bun_runs(calls)) == len(pytest_runs(calls)) == 2
    assert "CI timings: t1=" in output
    assert "coverage=" in output
    assert "paths=" in output
    assert "total=" in output
    [coverage] = [call for call in calls if "scripts/check_coverage.py" in call]
    assert coverage[coverage.index("--line-floor") + 1] == "82"
    assert coverage[coverage.index("--branch-floor") + 1] == "83"


@pytest.mark.parametrize("tier", ["commit", "ci"])
def test_whole_repo_static_checks_are_commit_only(checkout: Any, tier: str) -> None:
    root, env = checkout
    track(
        root,
        env,
        "pyproject.toml",
        "engine/pyproject.toml",
        "tests/fixtures/frozen/pyproject.toml",
        ".devcontainer/Containerfile",
        "web/Dockerfile",
        "tests/fixtures/frozen/Containerfile",
        "tool.sh",
        "notes",
        "a.yml",
        "b.json",
        "c.css",
        "a.ts",
        "tests/fixtures/d.json",
        "agent/skills/omp-config-optimise/experiments/x/fixtures/c.ts",
    )
    code, output, calls = run(
        root, env, "scripts/run-ci-quality-gates.sh", "--tier", tier
    )
    assert code == 0, output
    tomls = ["engine/pyproject.toml", "pyproject.toml"]
    tombi = [call for call in calls if call[:4] == ["uv", "run", "--locked", "tombi"]]
    if tier == "ci":
        static = {
            "shellcheck",
            "shfmt",
            "prettier",
            "oxlint",
            "markdownlint-cli2",
            "tombi",
            "hadolint",
            "tsc",
            "ruff",
            "mypy",
        }
        assert not any(static.intersection(call) for call in calls)
        return
    assert ["uv", "run", "--locked", "python", "scripts/check_paths.py"] in calls
    assert any(call[:5] == ["uv", "run", "--locked", "python", "-"] for call in calls)
    [shellcheck] = [
        call for call in calls if call[:4] == ["uv", "run", "--locked", "shellcheck"]
    ]
    assert {"tool.sh", ".githooks/pre-commit", "scripts/run-test-tier.sh"} <= set(
        shellcheck
    )
    assert "notes" not in shellcheck
    [prettier] = [call for call in calls if call[:2] == ["bunx", "prettier"]]
    assert {"a.yml", "b.json", "c.css"} <= set(prettier)
    assert "tests/fixtures/d.json" not in prettier
    [oxlint] = [call for call in calls if call[:2] == ["bunx", "oxlint"]]
    assert "--deny-warnings" in oxlint
    assert "a.ts" in oxlint
    assert not any("/fixtures/" in arg for arg in oxlint)
    assert tombi == [
        [
            "uv",
            "run",
            "--locked",
            "tombi",
            "format",
            "--check",
            "--offline",
            "--",
            *tomls,
        ],
        ["uv", "run", "--locked", "tombi", "lint", "--offline", "--", *tomls],
    ]
    assert [
        call for call in calls if call[:4] == ["uv", "run", "--locked", "hadolint"]
    ] == [
        [
            "uv",
            "run",
            "--locked",
            "hadolint",
            "--disable-ignore-pragma",
            "--failure-threshold",
            "style",
            "--",
            ".devcontainer/Containerfile",
            "web/Dockerfile",
        ]
    ]


def test_fix_mode_formats_owned_toml_in_place(checkout: Any) -> None:
    root, env = checkout
    track(root, env, "pyproject.toml")
    code, output, calls = run(
        root, env, "scripts/run-ci-quality-gates.sh", "--tier", "commit", "--fix"
    )
    assert code == 0, output
    assert [
        "uv",
        "run",
        "--locked",
        "tombi",
        "format",
        "--offline",
        "--",
        "pyproject.toml",
    ] in calls


def test_fix_mode_requires_commit_tier(tmp_path: Path) -> None:
    result = run_text(
        ["bash", str(SOURCE / "scripts/run-ci-quality-gates.sh"), "--fix"],
        cwd=tmp_path,
        timeout=PROCESS_TIMEOUT,
    )
    assert result.returncode == 2
    assert "--fix requires --tier commit." in result.stdout + result.stderr


@pytest.mark.parametrize("change", ["unstaged", "untracked"])
def test_commit_tier_refuses_content_outside_the_index(
    checkout: Any, change: str
) -> None:
    root, env = checkout
    target = root / ("readme.md" if change == "unstaged" else "notes.md")
    target.write_text("not staged\n")
    code, output, calls = run(
        root, env, "scripts/run-ci-quality-gates.sh", "--tier", "commit"
    )
    assert code == 1
    assert "stage or stash these paths first:" in output
    assert target.name in output
    assert pytest_runs(calls) == bun_runs(calls) == []
    code, output, _ = run(root, env, "scripts/run-ci-quality-gates.sh", "--tier", "ci")
    assert code == 0, output


@pytest.mark.parametrize("tier", ["commit", "ci"])
def test_both_gate_tiers_fail_on_an_ignored_test_file(checkout: Any, tier: str) -> None:
    root, env = checkout
    (root / ".gitignore").write_text(
        "tests/*\n!tests/unit.test.ts\n!tests/flow-seams.test.ts\n"
    )
    git(root, env, "add", ".gitignore")
    (root / "tests/ignored.test.ts").write_text("x\n")
    code, output, _ = run(root, env, "scripts/run-ci-quality-gates.sh", "--tier", tier)
    assert code == 1
    assert "tests/ignored.test.ts: ignored by the .gitignore allowlist" in output


def test_a_hook_that_exits_before_running_the_gate_fails_both_tiers(
    checkout: Any,
) -> None:
    root, env = checkout
    hook = root / ".githooks/pre-commit"
    original = hook.read_text()
    hook.write_text(
        original.replace("set -euo pipefail\n", "set -euo pipefail\nexit 0\n")
    )
    git(root, env, "add", ".githooks/pre-commit")
    for tier in ("commit", "ci"):
        code, output, calls = run(
            root, env, "scripts/run-ci-quality-gates.sh", "--tier", tier
        )
        assert code == 1
        assert "Commit hook check failed" in output
        assert calls == []


def pinned_toolchain(root: Path, env: dict[str, str]) -> dict[str, str]:
    (root / "package.json").write_text(
        (SOURCE / "package.json").read_text(encoding="utf-8")
    )
    return {
        **env,
        "FAKE_VERSION_BUN": PACKAGE_MANAGER.removeprefix("bun@"),
        "FAKE_VERSION_GO": "go" + install_pin("go_version"),
    }


def install_pin(name: str) -> str:
    script = (SOURCE / "scripts/install-quality-gates.sh").read_text(encoding="utf-8")
    [line] = [line for line in script.splitlines() if line.startswith(name + "=")]
    return line.removeprefix(name + "=")


PACKAGE_MANAGER: str = json.loads((SOURCE / "package.json").read_text())[
    "packageManager"
]


def test_install_quality_gates_installs_the_locked_dependencies_and_the_hook(
    checkout: Any,
) -> None:
    root, env = checkout
    git(root, env, "config", "--unset", "core.hooksPath")
    code, output, calls = run(
        root, pinned_toolchain(root, env), "scripts/install-quality-gates.sh"
    )
    assert code == 0, output
    *setup, engine = calls
    assert setup == [
        ["bun", "--version"],
        ["go", "env", "GOVERSION"],
        ["bun", "install", "--frozen-lockfile"],
        ["uv", "sync", "--locked"],
    ]
    *sync, environment = engine
    assert sync == [
        "uv",
        "sync",
        "--locked",
        "--project",
        "agent/extensions/agent-rails/engine",
    ]
    name, _, path = environment.partition("=")
    assert name == "UV_PROJECT_ENVIRONMENT"
    assert Path(path).resolve() == root.resolve() / ".venv-engine", (
        "the engine syncs into the checkout root's .venv-engine, outside its source folders"
    )
    hooks = run_text(
        ["git", "-C", str(root), "config", "--get", "core.hooksPath"],
        env=env,
        timeout=PROCESS_TIMEOUT,
    )
    assert hooks.stdout.strip() == ".githooks"


@pytest.mark.parametrize("tool", ["BUN", "GO"])
def test_install_quality_gates_refuses_an_unpinned_toolchain_before_installing(
    checkout: Any, tool: str
) -> None:
    root, env = checkout
    git(root, env, "config", "--unset", "core.hooksPath")
    code, output, calls = run(
        root,
        {**pinned_toolchain(root, env), "FAKE_VERSION_" + tool: "9.9.9"},
        "scripts/install-quality-gates.sh",
    )
    assert code == 1
    assert "is required" in output
    assert "found 9.9.9" in output
    assert not any("install" in call or "sync" in call for call in calls)


def test_devcontainer_gate_configures_hooks_after_a_cache_hit(checkout: Any) -> None:
    devcontainer = json.loads((SOURCE / ".devcontainer/devcontainer.json").read_text())
    assert devcontainer == {
        "build": {"dockerfile": "Containerfile"},
        "postCreateCommand": "bash scripts/install-quality-gates.sh",
    }
    root, env = checkout
    git(root, env, "config", "--unset", "core.hooksPath")
    code, output, calls = run(
        root,
        env,
        "-c",
        "git config --local core.hooksPath .githooks && exec bash scripts/run-ci-quality-gates.sh --tier ci",
    )
    assert code == 0, output
    assert "Commit hook check passed." in output
    assert "CI timings:" in output
    assert ["bun", "install", "--frozen-lockfile"] not in calls


def test_every_local_module_a_test_imports_is_tracked() -> None:
    listed = run_text(
        ["git", "-C", str(SOURCE), "ls-files", "--", "tests/*.py"],
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        timeout=PROCESS_TIMEOUT,
        check=True,
    )
    tracked = set(listed.stdout.splitlines())
    untracked = {
        (test, local)
        for test in tracked
        for local in local_imports(SOURCE / test)
        if (SOURCE / local).exists() and local not in tracked
    }
    assert untracked == set()


def local_imports(test: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(test.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return {f"tests/{name.split('.')[0]}.py" for name in names}
