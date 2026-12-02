"""Exact-head gate decisions with a deterministic clock and no external commands."""

import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import ExitStack, nullcontext
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest

pytestmark = pytest.mark.fast

MODULE = Path(__file__).resolve().parents[1] / "scripts/ci_gate.py"
spec = importlib.util.spec_from_file_location("ci_gate", MODULE)
assert spec is not None
assert spec.loader is not None
gate = importlib.util.module_from_spec(spec)
sys.modules["ci_gate"] = gate
spec.loader.exec_module(gate)

REPO = "fixture/project"
SHA = "a" * 40
TOKEN_ENV = "CI_GATE_TEST_TOKEN"
CONTEXT = "fixture-ci"
DECLARATION = {
    "command": ["bash", "gate script.sh"],
    "audit": ["audit"],
    "context": CONTEXT,
}


class Harness:
    def __init__(self, root: Path, patch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.job = root / "state/ci-gate/jobs" / REPO / SHA
        self.src = self.job / "src"
        self.commands: list[list[str]] = []
        self.statuses: list[dict[str, Any]] = []
        self.clock = 0.0
        self.final_http_error = False
        self.bootstrap_code = 0
        self.audit_code = 0
        self.gate_code = 0
        self.image_exists = 1
        self.build_code = 0
        self.image_user = ""
        self.images = ""
        self.index = b""
        self.fail_copy = ""
        self.shell_token = "fixture-credential"
        allowlist = root / "repos.json"
        allowlist.write_text(json.dumps({REPO: {"tokenEnv": TOKEN_ENV}}))
        for kind in ("STATE", "CACHE", "DATA"):
            patch.setenv(f"XDG_{kind}_HOME", str(root / kind.lower()))
        for key in (
            "RUNTIME_FLAGS",
            "BUILD_RUNTIME_FLAGS",
            "GITHUB_API",
            "GIT",
            "PODMAN",
            "CP",
            "SYSTEMD_RUN",
            "INFISICAL",
        ):
            patch.delenv(f"CI_GATE_{key}", raising=False)
        for key, value in {
            "REPOS": str(allowlist),
            "INFISICAL_PROJECT": "fixture-project",
            "INFISICAL_ENV": "fixture-env",
            "TIMEOUT": "9",
            "QUEUE_TIMEOUT": "5",
            "SLOTS": "1",
        }.items():
            patch.setenv(f"CI_GATE_{key}", value)
        patch.setenv(TOKEN_ENV, self.shell_token)
        patch.setattr(
            gate,
            "time",
            SimpleNamespace(
                monotonic=lambda: self.clock,
                sleep=self.advance,
                time=lambda: 0,
                time_ns=lambda: 123,
            ),
        )
        patch.setattr(gate, "deadline_alarm", lambda limit: nullcontext())
        patch.setattr(gate, "slot_resources", lambda slot: nullcontext())
        patch.setattr(gate, "run_logged", self.run_logged)
        patch.setattr(gate, "container_command", self.container_command)
        patch.setattr(
            gate,
            "urllib",
            SimpleNamespace(
                request=SimpleNamespace(Request=Request, urlopen=self.urlopen),
            ),
        )

    def advance(self, seconds: float) -> None:
        self.clock += seconds

    def config(
        self, declaration: object = DECLARATION, **fields: object
    ) -> dict[str, Any]:
        return {
            "customizations": {"ci-gate": declaration},
            "image": "test:tag",
            **fields,
        }

    def source(self, config: object) -> None:
        path = self.src / gate.DEVCONTAINER
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config))

    def metadata(self, context: str = CONTEXT) -> dict[str, str]:
        self.job.mkdir(parents=True, exist_ok=True)
        metadata = {"repo": REPO, "sha": SHA, "context": context}
        gate.save(self.job / "job.json", metadata)
        return metadata

    def result(self) -> dict[str, Any]:
        result: dict[str, Any] = gate.load(self.job / "result.json")
        return result

    def urlopen(self, request: Request, *, timeout: int) -> io.BytesIO:
        assert request.full_url.endswith(f"/repos/{REPO}/statuses/{SHA}")
        assert isinstance(request.data, bytes)
        body = json.loads(request.data)
        self.statuses.append(body)
        if self.final_http_error and body["state"] != "pending":
            raise HTTPError(request.full_url, 503, "fixture failure", Message(), None)
        return io.BytesIO(b"{}")

    def run_logged(
        self, argv: list[str], log: Any, *, check: bool, **options: Any
    ) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(argv)
        match argv:
            case ["git", "init", "--bare", path]:
                Path(path).mkdir()
            case ["git", "clone", *_, destination]:
                Path(destination).mkdir(exist_ok=True)
            case ["git", "-C", _, "ls-files", "--stage", *_]:
                log[0].write(self.index)
            case ["podman", "image", "inspect", *_]:
                log[0].write(self.image_user.encode())
                log[1].write("inspect warning text\n")
            case ["podman", "image", "ls", *_]:
                log[0].write(self.images.encode())
            case ["cp", "--reflink=auto", "-a", "--", source, target]:
                if self.fail_copy and self.fail_copy in target:
                    raise subprocess.CalledProcessError(1, argv)
                shutil.copytree(source, target)
        return subprocess.CompletedProcess(argv, 0)

    def container_command(self, argv: list[str], log: Any) -> int:
        self.commands.append(argv)
        match argv:
            case ["podman", "image", "exists", _]:
                return self.image_exists
            case ["podman", "build", *_]:
                return self.build_code
            case ["podman", "image", "rm", _]:
                return 0
            case ["podman", "run", *_] if "--network=none" in argv:
                self.advance(3)
                return self.gate_code
            case ["podman", "run", *_]:
                mount = next(arg for arg in argv if arg.endswith(":/ci-gate-state:rw"))
                phase = Path(mount.removesuffix(":/ci-gate-state:rw"))
                if not self.bootstrap_code:
                    (phase / "bootstrapped").touch()
                    if "/auditing" in argv[-1]:
                        marker = phase / "auditing"
                        marker.touch()
                        os.utime(marker, (1, 1))
                self.advance(2)
                return self.bootstrap_code or self.audit_code
            case _:
                raise AssertionError(argv)


@pytest.fixture
def gate_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(tmp_path, monkeypatch)


def test_validate_rejects_unlisted_repositories_and_malformed_shas(
    gate_test: Harness,
) -> None:
    for repo, sha in (
        ("other/repo", SHA),
        ("../repo", SHA),
        (REPO, "A" * 40),
        (REPO, "a" * 39),
    ):
        with pytest.raises(RuntimeError, match="allowlisted|40 lowercase hex"):
            gate.validate(repo, sha)
    gate.validate(REPO, SHA)
    forged = gate_test.root / "forged"
    forged.mkdir()
    gate.save(forged / "job.json", {"repo": REPO, "sha": SHA, "context": CONTEXT})
    with pytest.raises(RuntimeError, match="does not match configured state directory"):
        gate.publish(forged, "success", "ok")
    assert gate_test.commands == []
    assert gate_test.statuses == []


def test_declared_context_survives_invalid_gate_settings(gate_test: Harness) -> None:
    for declaration, context, error in (
        (None, "nuc-ci", "declares no"),
        (["true"], "nuc-ci", "declares no"),
        ({"context": "custom"}, "custom", "command is missing"),
        ({"command": "make ci"}, "nuc-ci", "must be a non-empty list"),
        ({"command": []}, "nuc-ci", "must be a non-empty list"),
        ({"command": ["make", ""]}, "nuc-ci", "must be a non-empty list"),
        ({"command": ["true"], "audit": "audit"}, "nuc-ci", "ci-gate.audit"),
        ({"command": ["true"], "context": 7}, "nuc-ci", "context.*must be"),
        ({**DECLARATION, "budgetSeconds": True}, CONTEXT, "budgetSeconds"),
        ({**DECLARATION, "budgetSeconds": float("inf")}, CONTEXT, "budgetSeconds"),
        ({**DECLARATION, "envCacheDirs": ".venv"}, CONTEXT, "envCacheDirs"),
        (
            {**DECLARATION, "envCacheDirs": [".venv", ".venv/nested"]},
            CONTEXT,
            "envCacheDirs",
        ),
    ):
        config = gate_test.config(declaration)
        gate_test.source(config)
        assert gate.declared_context(gate_test.src) == context
        with pytest.raises(RuntimeError, match=error):
            gate.gate_spec(config)


def test_unreadable_devcontainer_is_an_error_on_the_default_context(
    gate_test: Harness,
) -> None:
    gate_test.source({})
    (gate_test.src / gate.DEVCONTAINER).write_text("{")
    assert gate.declared_context(gate_test.src) == "nuc-ci"
    assert gate.execute(gate_test.job, gate_test.metadata("nuc-ci")) == 1
    assert gate_test.result()["error"] == "Infrastructure failure (JSONDecodeError)"
    assert gate_test.statuses[-1]["context"] == "nuc-ci"


def test_running_resubmit_and_wait_timeout_do_not_relaunch(
    gate_test: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    gate_test.source(gate_test.config())
    assert gate.submit(REPO, SHA) == 0
    assert gate.await_result(gate_test.job, "wait", 0.2) == 2
    assert gate_test.clock == 0.2
    assert "Timed out" in capsys.readouterr().err
    assert gate.submit(REPO, SHA) == 0
    assert gate.await_result(gate_test.job, "status", 0) == 0
    assert all(
        json.loads(line)["state"] == "running"
        for line in capsys.readouterr().out.splitlines()
    )
    [launch] = [argv for argv in gate_test.commands if argv[0] == "systemd-run"]
    assert "RuntimeMaxSec=134" in launch
    assert not any(TOKEN_ENV in arg for arg in launch)


def test_submit_requires_infisical_before_creating_job_state(
    gate_test: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CI_GATE_INFISICAL_PROJECT", "CI_GATE_INFISICAL_ENV"):
        with monkeypatch.context() as patch:
            patch.delenv(name)
            with pytest.raises(
                RuntimeError, match=f"{name} not set.*device_rollout.py"
            ):
                gate.submit(REPO, SHA)
    assert not gate_test.job.exists()
    assert gate_test.commands == []
    assert gate_test.statuses == []


def test_nonzero_gate_is_a_cached_failure(gate_test: Harness) -> None:
    gate_test.source(gate_test.config())
    assert gate.submit(REPO, SHA) == 0
    gate_test.gate_code = 7
    assert gate.run(gate_test.job) == 1
    final = gate_test.result()
    assert (final["state"], final["exitCode"]) == ("failure", 7)
    assert gate_test.statuses[-1]["description"].startswith("failure: exit 7")
    commands = gate_test.commands.copy()
    assert gate.submit(REPO, SHA) == 0
    assert gate_test.commands == commands
    assert gate.await_result(gate_test.job, "wait", 0) == 1


def test_failed_audit_skips_the_offline_gate(gate_test: Harness) -> None:
    gate_test.source(gate_test.config())
    gate_test.audit_code = 3
    assert gate.execute(gate_test.job, gate_test.metadata()) == 1
    result = gate_test.result()
    assert (result["state"], result["exitCode"], result["error"]) == (
        "failure",
        3,
        "dependency audit failed",
    )
    assert result["timings"]["auditSeconds"] == 1
    assert result["timings"]["gateSeconds"] == 0
    [online] = [argv for argv in gate_test.commands if argv[:2] == ["podman", "run"]]
    assert "--network=none" not in online


def test_numeric_image_users_map_both_containers_and_log_diagnostics(
    gate_test: Harness,
) -> None:
    log = io.StringIO()
    for user, mapping in (
        ("", []),
        ("root", []),
        ("0:0", []),
        ("1000:1002", ["--userns=keep-id:uid=1000,gid=1002"]),
        ("1001", ["--userns=keep-id:uid=1001,gid=1001"]),
    ):
        gate_test.image_user = user
        assert gate.user_mapping("podman", "test:tag", log) == mapping
    assert "inspect warning text" in log.getvalue()
    gate_test.source(gate_test.config())
    attempt = gate.Attempt(gate_test.job, gate_test.metadata())
    gate.run_gate(attempt, "podman", "fixture", log)
    online, offline = [
        argv for argv in gate_test.commands if argv[:2] == ["podman", "run"]
    ]
    for argv in (online, offline):
        assert argv[argv.index("--userns=keep-id:uid=1001,gid=1001") + 1] == "-v"


def test_uv_offline_no_sync_applies_only_to_the_offline_gate(
    gate_test: Harness,
) -> None:
    gate_test.source(gate_test.config())
    assert gate.execute(gate_test.job, gate_test.metadata()) == 0
    online, offline = [
        argv for argv in gate_test.commands if argv[:2] == ["podman", "run"]
    ]
    assert "--network=none" not in online
    assert "--network=none" in offline
    for setting in ("UV_OFFLINE=1", "UV_NO_SYNC=1"):
        assert setting not in online
        assert offline[offline.index(setting) - 1] == "-e"


def test_infrastructure_failures_are_errors(gate_test: Harness) -> None:
    for attribute, value, message in (
        ("build_code", 1, "Image build failed"),
        ("gate_code", 125, "Podman execution failed"),
        ("bootstrap_code", 7, "Container bootstrap failed (exit 7)"),
        ("image_user", "bun", "Container image user bun must be numeric"),
    ):
        gate_test.source(gate_test.config(build={"dockerfile": "Containerfile"}))
        (gate_test.src / ".devcontainer/Containerfile").write_text("FROM scratch")
        previous = getattr(gate_test, attribute)
        setattr(gate_test, attribute, value)
        assert gate.execute(gate_test.job, gate_test.metadata()) == 1
        assert gate_test.result()["error"] == message
        assert gate_test.statuses[-1]["state"] == "error"
        assert not gate_test.src.exists()
        assert not list(gate_test.job.glob("execute-*"))
        setattr(gate_test, attribute, previous)


def test_resubmitting_infrastructure_error_recreates_checkout(
    gate_test: Harness,
) -> None:
    gate_test.source(gate_test.config())
    assert gate.submit(REPO, SHA) == 0
    gate_test.bootstrap_code = 9
    assert gate.run(gate_test.job) == 1
    assert gate_test.result()["state"] == "error"
    assert gate.submit(REPO, SHA) == 0
    assert gate_test.src.is_dir()
    assert not (gate_test.job / "result.json").exists()
    units = [
        argv[argv.index("--unit") + 1]
        for argv in gate_test.commands
        if "--unit" in argv
    ]
    assert len(units) == 2
    assert units[1].startswith(units[0] + "-retry-")
    gate_test.source(gate_test.config())
    gate_test.bootstrap_code = 0
    assert gate.run(gate_test.job) == 0


def test_publication_error_preserves_the_result_but_wait_fails(
    gate_test: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    metadata = gate_test.metadata()
    result = {**metadata, "state": "success"}
    for message in ("Missing GitHub token", "GitHub status publication failed"):
        with monkeypatch.context() as patch:
            if message.startswith("Missing"):
                patch.delenv(TOKEN_ENV)
            else:
                gate_test.final_http_error = True
            assert gate.finish(gate_test.job, result.copy(), "passed") == 1
            assert gate.await_result(gate_test.job, "wait", 0) == 1
            assert gate.await_result(gate_test.job, "status", 0) == 1
            assert gate.run(gate_test.job) == 1
            assert message in capsys.readouterr().err
            assert gate_test.result()["state"] == "success"
            assert message in gate_test.result()["publicationError"]


def test_resubmit_republishes_cached_status_with_shell_or_infisical(
    gate_test: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        **gate_test.metadata(),
        "state": "success",
        "exitCode": 0,
        "durationSeconds": 3,
        "queuedSeconds": 1,
    }
    gate_test.final_http_error = True
    assert gate.finish(gate_test.job, result.copy(), "passed") == 1
    assert gate.submit(REPO, SHA) == 1
    assert "publicationError" in gate_test.result()
    gate_test.final_http_error = False
    assert gate.submit(REPO, SHA) == 0
    assert gate_test.result() == result
    assert gate_test.statuses[-1]["description"] == gate.status_description(result)

    gate.save(gate_test.job / "result.json", {**result, "publicationError": "offline"})
    monkeypatch.delenv(TOKEN_ENV)
    assert gate.submit(REPO, SHA) == 0
    assert gate_test.result() == result
    [publish] = gate_test.commands
    assert publish[:7] == [
        "infisical",
        "run",
        "--projectId",
        "fixture-project",
        "--env",
        "fixture-env",
        "--",
    ]
    assert publish[7:] == [
        sys.executable,
        str(gate.SELF),
        "publish",
        str(gate_test.job),
        "success",
        gate.status_description(result),
    ]


def test_finish_publishes_before_exposing_the_result(
    gate_test: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def publish(job: Path, state: str, description: str) -> None:
        assert gate.await_result(job, "wait", 0) == 2

    monkeypatch.setattr(gate, "publish", publish)
    for state, code in (("success", 0), ("failure", 1), ("error", 1)):
        gate_test.metadata()
        assert gate.finish(gate_test.job, {"state": state}, state) == code
        assert gate.await_result(gate_test.job, "wait", 0) == code
        (gate_test.job / "result.json").unlink()


def test_image_configuration_reuses_builds_and_removes_older_repository_images(
    gate_test: Harness,
) -> None:
    image, path = gate.configured_image(gate_test.src, gate_test.config(), REPO)
    assert path is None
    assert gate.prepare_image("podman", image, path, io.StringIO()) == "test:tag"
    assert gate_test.commands == []
    with pytest.raises(RuntimeError, match="Invalid container image"):
        gate.prepare_image("podman", "-argument", None, io.StringIO())

    config = gate_test.config(build={"dockerfile": "Containerfile"})
    gate_test.source(config)
    dockerfile = gate_test.src / ".devcontainer/Containerfile"
    dockerfile.write_text("FROM scratch")
    image, path = gate.configured_image(gate_test.src, config, REPO)
    assert path == dockerfile
    assert isinstance(image, str)
    repository = image.rsplit(":", 1)[0]
    old = repository + ":old"
    gate_test.images = f"{image}\nlocalhost/ci-gate/other:kept\n{old}\n"
    log = io.StringIO()
    assert gate.prepare_image("podman", image, path, log) == image
    assert [
        argv for argv in gate_test.commands if argv[:3] == ["podman", "image", "rm"]
    ] == [["podman", "image", "rm", old]]
    gate_test.image_exists = 0
    assert gate.configured_image(gate_test.src, config, REPO) == (image, path)
    assert gate.prepare_image("podman", image, path, log) == image
    assert sum(argv[:2] == ["podman", "build"] for argv in gate_test.commands) == 1
    dockerfile.write_text("FROM scratch\nRUN true")
    assert gate.configured_image(gate_test.src, config, REPO)[0] != image


def test_setup_only_uses_default_context_and_skips_audit(gate_test: Harness) -> None:
    config = gate_test.config(
        {"command": ["true"]}, postCreateCommand=["echo", "setup words"]
    )
    gate_test.source(config)
    assert gate.gate_spec(config).context == "nuc-ci"
    bootstrap = gate.bootstrap_command(gate.post_create(config), None)
    assert bootstrap.startswith("echo 'setup words'\n")
    assert bootstrap.endswith(": > /ci-gate-state/bootstrapped")
    assert gate.execute(gate_test.job, gate_test.metadata("nuc-ci")) == 0
    assert gate_test.result()["timings"]["auditSeconds"] == 0


def test_gate_budget_failure_retains_the_actual_exit_code(gate_test: Harness) -> None:
    gate_test.source(gate_test.config({**DECLARATION, "budgetSeconds": 2}))
    assert gate.execute(gate_test.job, gate_test.metadata()) == 1
    result = gate_test.result()
    assert (result["state"], result["exitCode"], result["timings"]["gateSeconds"]) == (
        "failure",
        0,
        3,
    )
    assert result["error"] == "CI budget exceeded (3.0s > 2s)"
    assert result["error"] in gate_test.statuses[-1]["description"]


def test_package_cache_mounts_are_private_and_isolated_by_repository(
    gate_test: Harness,
) -> None:
    for repo in ("an-org/project", "an/org-project"):
        flags = gate.package_cache_flags(repo)
        for name, variable in gate.PACKAGE_CACHES.items():
            host = gate_test.root / "cache/ci-gate/packages" / repo / name
            assert stat.S_IMODE(host.stat().st_mode) == 0o700
            assert f"{host}:/ci-gate-cache/{name}:rw" in flags
            assert f"{variable}=/ci-gate-cache/{name}" in flags


def test_cache_keys_include_tracked_dependencies_image_and_setup_inputs(
    gate_test: Harness,
) -> None:
    gate_test.src.mkdir(parents=True)
    setup = gate_test.src / "setup env.sh"
    setup.write_text("echo original")
    post = "true&&bash './setup env.sh'"
    attempt = gate.Attempt(gate_test.job, gate_test.metadata())
    log = io.StringIO()
    assert gate.env_cache(attempt, "test:tag", post, None, log) is None
    assert set(gate.setup_inputs(gate_test.src, post)) == {"./setup env.sh"}
    gate_test.index = b"100644 hash 0\tuv.lock\0"
    original = gate.env_cache(attempt, "test:tag", post, None, log)
    assert original is not None
    assert original[1] == [".venv", ".venv-engine", "node_modules"]
    (gate_test.src / "unrelated").touch()
    assert gate.env_cache(attempt, "test:tag", post, None, log) == original
    assert gate.env_cache(attempt, "test:changed", post, None, log) != original
    assert gate.env_cache(attempt, "test:tag", post, ["custom"], log) != original
    gate_test.index = b"100644 updated 0\tuv.lock\0"
    updated = gate.env_cache(attempt, "test:tag", post, None, log)
    assert updated != original
    setup.write_text("echo updated")
    assert gate.env_cache(attempt, "test:tag", post, None, log) != updated


def test_explicit_env_caches_skip_existing_paths_and_recover_from_copy_errors(
    gate_test: Harness,
) -> None:
    dirs = ["deps/one", "deps/two", "existing"]
    spec = gate.gate_spec(gate_test.config({**DECLARATION, "envCacheDirs": dirs}))
    attempt = gate.Attempt(gate_test.job, gate_test.metadata())
    (gate_test.src / "existing").mkdir(parents=True)
    log = io.StringIO()
    post = "true"
    setup, cache = gate.prepare_env_cache(attempt, "test:tag", post, spec, log)
    assert setup == post
    assert cache is not None
    snapshot, pending = cache
    assert pending == dirs[:2]
    for relative in pending:
        directory = gate_test.src / relative
        directory.mkdir(parents=True)
        (directory / "installed").write_text("payload")
    gate_test.fail_copy = "snapshot/deps/two"
    with pytest.raises(subprocess.CalledProcessError):
        gate.save_env(snapshot, gate_test.src, pending, log)
    assert not snapshot.exists()

    gate_test.fail_copy = ""
    gate.save_env(snapshot, gate_test.src, pending, log)
    assert not (snapshot / "existing").exists()
    shutil.rmtree(gate_test.src / "deps")
    gate_test.fail_copy = "deps/two"
    assert gate.prepare_env_cache(attempt, "test:tag", post, spec, log) == (post, None)
    assert "Environment cache unavailable" in log.getvalue()
    assert not (gate_test.src / "deps").exists()
    gate_test.fail_copy = ""
    assert gate.prepare_env_cache(attempt, "test:tag", post, spec, log) == ("", None)
    assert (gate_test.src / "deps/two/installed").read_text() == "payload"


def test_two_slots_admit_a_waiter_after_one_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("CI_GATE_SLOTS", "2")
    monkeypatch.setenv("CI_GATE_QUEUE_TIMEOUT", "5")
    waits: list[float] = []

    with gate.slot() as first, ExitStack() as second_slot:
        second = second_slot.enter_context(gate.slot())
        assert {first, second} == {0, 1}

        def release_on_wait(delay: float) -> None:
            assert not waits, "the released slot should be acquired on the next poll"
            waits.append(delay)
            second_slot.close()

        monkeypatch.setattr(
            gate, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=release_on_wait)
        )
        with gate.slot() as third:
            assert third == second
            assert len(waits) == 1


def test_queue_timeout_does_not_count_as_gate_execution(
    gate_test: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*args: object) -> None:
        raise BlockingIOError

    # Simulate only the occupied slot. The controlled clock advances through polling.
    with monkeypatch.context() as patch:
        patch.setattr(gate, "fcntl", SimpleNamespace(flock=busy, LOCK_EX=1, LOCK_NB=2))
        metadata = gate_test.metadata()
        assert gate.execute(gate_test.job, metadata) == 1
    result = gate_test.result()
    assert result["error"] == "queue timeout"
    assert result["durationSeconds"] == 0
    assert result["queuedSeconds"] >= 5
    assert gate_test.commands == []
    assert gate.slot_cpus({0, 1, 2, 3}, 1, 2) == {2, 3}
    assert gate.slot_cpus({0}, 1, 2) == {0}
