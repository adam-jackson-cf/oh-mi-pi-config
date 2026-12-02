#!/usr/bin/env python3
"""Run allowlisted exact-revision CI gates in rootless Podman on the NUC.

A repository in ci-gate-repos.json declares its gate in the checked-out commit's
.devcontainer/devcontainer.json, beside the image and postCreateCommand the gate already uses:

    "customizations": {"ci-gate": {"command": [...], "context": "nuc-ci", "audit": [...]}}

`command` runs offline in the second container; `context` names the commit status (default
"nuc-ci"); the optional `audit` runs online after postCreateCommand. Nothing else is required.

Jobs share CI_GATE_SLOTS slots (default 1), each pinned to an even share of the CPUs. A job waits
at most CI_GATE_QUEUE_TIMEOUT seconds for a slot, then runs for at most CI_GATE_TIMEOUT seconds.
`ci_gate.py hold -- <command>` runs other container work (a trial gate, a benchmark) in a slot.
"""

import argparse
import base64
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import IO, Any, NoReturn, TextIO

SELF = Path(__file__).resolve()
DEFAULT_SLOTS = 1
PACKAGE_CACHES = {
    "uv": "UV_CACHE_DIR",
    "bun": "BUN_INSTALL_CACHE_DIR",
    "go-mod": "GOMODCACHE",
    "go-build": "GOCACHE",
}
DEPENDENCY_INPUTS = (
    "*.lock",
    ":(glob)**/pyproject.toml",
    ":(glob)**/package.json",
    ":(glob)**/go.mod",
    ":(glob)**/bunfig.toml",
    ":(glob)**/.python-version",
    ":(glob)**/package-lock.json",
    ":(glob)**/pnpm-lock.yaml",
    ":(glob)**/go.sum",
)


def executable(name: str) -> str:
    return os.environ.get("CI_GATE_" + name.upper().replace("-", "_"), name)


def root(kind: str) -> Path:
    default = {"STATE": "~/.local/state", "DATA": "~/.local/share", "CACHE": "~/.cache"}
    return (
        Path(os.environ.get("XDG_" + kind + "_HOME") or default[kind]).expanduser()
        / "ci-gate"
    )


def repositories() -> dict[str, dict[str, str]]:
    allowlist: dict[str, dict[str, str]] = json.loads(
        Path(
            os.environ.get("CI_GATE_REPOS", SELF.with_name("ci-gate-repos.json"))
        ).read_text()
    )
    return allowlist


def validate(repo: str, sha: str) -> None:
    if (
        not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
        or any(p in (".", "..") for p in repo.split("/"))
        or repo not in repositories()
    ):
        raise RuntimeError("Repository is not allowlisted")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError("SHA must be 40 lowercase hex characters")


def job_path(repo: str, sha: str) -> Path:
    validate(repo, sha)
    return root("STATE") / "jobs" / repo / sha


def save(path: Path, value: object) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def load(path: Path) -> Any:
    return json.loads(path.read_text())


DEFAULT_CONTEXT = "nuc-ci"
DEVCONTAINER = ".devcontainer/devcontainer.json"


@dataclass
class GateSpec:
    """The gate a repository declares under customizations.ci-gate in its devcontainer.json."""

    command: list[str]
    context: str
    audit: list[str] | None
    budget_seconds: int | float | None
    env_cache_dirs: list[str] | None


def argv_field(section: dict[str, Any], key: str) -> list[str] | None:
    value = section.get(key)
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(arg, str) and arg for arg in value)
    ):
        raise RuntimeError(
            f"customizations.ci-gate.{key} in {DEVCONTAINER} must be a non-empty list of strings"
        )
    return value


def gate_section(config: object) -> dict[str, Any]:
    customizations = config.get("customizations") if isinstance(config, dict) else None
    section = (
        customizations.get("ci-gate") if isinstance(customizations, dict) else None
    )
    if not isinstance(section, dict):
        raise RuntimeError(
            f"{DEVCONTAINER} declares no customizations.ci-gate section with a command"
        )
    return section


def gate_spec(config: object) -> GateSpec:
    """The declared gate, or RuntimeError naming what is missing or malformed."""
    section = gate_section(config)
    context = section.get("context", DEFAULT_CONTEXT)
    if not isinstance(context, str) or not context:
        raise RuntimeError(
            f"customizations.ci-gate.context in {DEVCONTAINER} must be a non-empty string"
        )
    command = argv_field(section, "command")
    if command is None:
        raise RuntimeError(
            f"customizations.ci-gate.command is missing in {DEVCONTAINER}"
        )
    budget = section.get("budgetSeconds")
    if budget is not None and (
        type(budget) not in (int, float)
        or budget <= 0
        or isinstance(budget, float)
        and not math.isfinite(budget)
    ):
        raise RuntimeError(
            "customizations.ci-gate.budgetSeconds must be a positive number"
        )
    env_dirs = section.get("envCacheDirs")
    if env_dirs is not None:
        if not isinstance(env_dirs, list) or not all(
            isinstance(relative, str) and relative for relative in env_dirs
        ):
            raise RuntimeError(
                "customizations.ci-gate.envCacheDirs must be a list of directory paths"
            )
        paths = [Path(relative) for relative in env_dirs]
        if any(
            path.is_absolute()
            or not path.parts
            or any(part in {"..", ".git"} or "\x00" in part for part in path.parts)
            or any(
                other.is_relative_to(path)
                for other in paths[:index] + paths[index + 1 :]
            )
            for index, path in enumerate(paths)
        ):
            raise RuntimeError(
                "customizations.ci-gate.envCacheDirs must be disjoint checkout-relative directories"
            )
        env_dirs = [path.as_posix() for path in paths]
    return GateSpec(command, context, argv_field(section, "audit"), budget, env_dirs)


def declared_context(src: Path) -> str:
    """The status context to report on, even when the rest of the declaration is broken."""
    try:
        context = gate_section(load(checkout_file(src, DEVCONTAINER))).get("context")
    except (OSError, ValueError, RuntimeError):
        return DEFAULT_CONTEXT
    return context if isinstance(context, str) and context else DEFAULT_CONTEXT


@contextmanager
def lock(path: Path) -> Generator[None, None, None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def seconds(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value < 1:
        raise RuntimeError(name + " must be positive")
    return value


def run_timeout() -> int:
    """CI_GATE_TIMEOUT: the gate's own limit, counted from when it takes a slot."""
    return seconds("CI_GATE_TIMEOUT", 600)


def queue_timeout() -> int:
    """CI_GATE_QUEUE_TIMEOUT: how long a job may wait for a free slot."""
    return seconds("CI_GATE_QUEUE_TIMEOUT", 1800)


def slot_cpus(cpus: set[int], index: int, count: int) -> set[int]:
    """Slot index's even share of cpus (all of them when there are fewer CPUs than slots)."""
    ordered = sorted(cpus)
    share = len(ordered) // count
    return set(ordered[index * share : (index + 1) * share]) or cpus


@contextmanager
def slot() -> Generator[int, None, None]:
    """Hold one of CI_GATE_SLOTS slot locks, waiting at most CI_GATE_QUEUE_TIMEOUT; yields its index."""
    count = seconds("CI_GATE_SLOTS", DEFAULT_SLOTS)
    deadline = time.monotonic() + queue_timeout()
    streams: list[TextIO] = []
    try:
        directory = root("STATE") / "locks"
        directory.mkdir(parents=True, exist_ok=True)
        streams = [(directory / f"slot-{i}").open("a") for i in range(count)]
        while True:
            for index, stream in enumerate(streams):
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    yield index
                    return
                except BlockingIOError:
                    continue
            if time.monotonic() >= deadline:
                raise RuntimeError("queue timeout")
            time.sleep(0.05)
    finally:
        for stream in streams:
            stream.close()


@contextmanager
def slot_resources(index: int) -> Generator[None, None, None]:
    """Pin this run (and the Podman, conmon and runsc processes it starts) to the slot's CPUs.

    gVisor reports the inherited affinity as the container's CPU count, so `-n auto` style
    parallelism inside the gate sizes itself to the slot. Linux only: the gate runs on the NUC.
    """
    if sys.platform != "linux":
        yield
        return
    previous = os.sched_getaffinity(0)
    os.sched_setaffinity(
        0, slot_cpus(previous, index, seconds("CI_GATE_SLOTS", DEFAULT_SLOTS))
    )
    try:
        yield
    finally:
        os.sched_setaffinity(0, previous)


@contextmanager
def deadline_alarm(limit: int) -> Generator[None, None, None]:
    """Raise the timeout error when `limit` seconds pass; the unit's RuntimeMaxSec is only a backstop."""
    previous = signal.signal(signal.SIGALRM, terminated)
    signal.alarm(limit)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def repo_lock(repo: str) -> Path:
    return root("STATE") / "locks" / (repo.replace("/", "-") + ".lock")


def infisical() -> list[str]:
    """Return the Infisical prefix; device_rollout.py writes both settings into ci-runners.json."""
    settings = {
        name: os.environ.get(name, "").strip()
        for name in ("CI_GATE_INFISICAL_PROJECT", "CI_GATE_INFISICAL_ENV")
    }
    missing = [name for name, value in settings.items() if not value]
    if missing:
        raise RuntimeError(
            " and ".join(missing) + " not set; run scripts/device_rollout.py to write "
            "ci-runners.json from the device-rollout-hosts.json infisical setting"
        )
    return [
        executable("infisical"),
        "run",
        "--projectId",
        settings["CI_GATE_INFISICAL_PROJECT"],
        "--env",
        settings["CI_GATE_INFISICAL_ENV"],
        "--",
    ]


def publish(job: Path, state: str, description: str) -> None:
    metadata = load(job / "job.json")
    if job.resolve() != job_path(metadata["repo"], metadata["sha"]).resolve():
        raise RuntimeError("Job directory does not match configured state directory")
    name = repositories()[metadata["repo"]]["tokenEnv"]
    token = os.environ.get(name)
    if not token:
        raise RuntimeError(f"Missing GitHub token environment variable: {name}")
    body = json.dumps({
        "context": metadata["context"],
        "state": state,
        "description": description[:140],
    }).encode()
    url = os.environ.get("CI_GATE_GITHUB_API", "https://api.github.com").rstrip("/")
    url += f"/repos/{metadata['repo']}/statuses/{metadata['sha']}"
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ci-gate",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()


def pending(job: Path, log: TextIO) -> None:
    metadata = load(job / "job.json")
    if os.environ.get(repositories()[metadata["repo"]]["tokenEnv"]):
        publish(job, "pending", "Queued on NUC (0s)")
    else:
        result = run_logged(
            infisical()
            + [
                sys.executable,
                str(SELF),
                "publish",
                str(job),
                "pending",
                "Queued on NUC (0s)",
            ],
            log,
            check=False,
        )
        if result.returncode:
            log.write(
                "Pending status publication failed; run will retain a local result.\n"
            )


def fetch(job: Path) -> None:
    metadata = load(job / "job.json")
    repo, sha = metadata["repo"], metadata["sha"]
    if job.resolve() != job_path(repo, sha).resolve():
        raise RuntimeError("Job directory does not match configured state directory")
    mirror = root("DATA") / "mirrors" / (repo + ".git")
    mirror.parent.mkdir(parents=True, exist_ok=True)
    git = [executable("git")]
    with (job / "log").open("a") as log:
        if not mirror.exists():
            run_logged(git + ["init", "--bare", str(mirror)], log, check=True)
        environment = os.environ.copy()
        token = environment.get(repositories()[repo]["tokenEnv"])
        if token:
            credential = base64.b64encode(("x-access-token:" + token).encode()).decode()
            # Scope credentials to this GitHub fetch, never argv or saved config.
            environment.update(
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                GIT_CONFIG_VALUE_0="Authorization: Basic " + credential,
            )
        run_logged(
            git
            + [
                "--git-dir",
                str(mirror),
                "fetch",
                "--no-tags",
                f"https://github.com/{repo}.git",
                sha,
            ],
            log,
            env=environment,
            check=True,
        )


def status_description(result: dict[str, Any]) -> str:
    """The final status text: the outcome, then the gate's own run time and its queue wait."""
    reason = result.get("error") or (
        "passed" if result["state"] == "success" else f"exit {result['exitCode']}"
    )
    timings = result.get("timings")
    phases = ""
    if timings:
        phases = f" [boot {timings['bootstrapSeconds']:.0f}s, audit {timings['auditSeconds']:.0f}s, gate {timings['gateSeconds']:.0f}s]"
    prefix = f"{result['state']}: "
    suffix = f" (run {result['durationSeconds']:.0f}s{phases}, queued {result['queuedSeconds']:.0f}s)"
    limit = 140 - len(prefix) - len(suffix)
    if len(reason) > limit:
        reason = reason[: limit - 1] + "…"
    return prefix + reason + suffix


def republish(job: Path, repo: str, result: dict[str, Any]) -> bool:
    """Retry the final status publication a cached result failed; True once it is published."""
    state = result["state"]
    description = status_description(result)
    try:
        if os.environ.get(repositories()[repo]["tokenEnv"]):
            publish(job, state, description)
        else:
            with (job / "log").open("a") as log:
                run_logged(
                    infisical()
                    + [
                        sys.executable,
                        str(SELF),
                        "publish",
                        str(job),
                        state,
                        description,
                    ],
                    log,
                    check=True,
                )
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        message = (
            str(error)
            if isinstance(error, RuntimeError)
            else "GitHub status publication failed"
        )
        print(message, file=sys.stderr)
        return False
    del result["publicationError"]
    save(job / "result.json", result)
    return True


def checkout(job: Path, repo: str, sha: str, log: TextIO) -> None:
    """Fetch the exact revision into the mirror, check it out and record the job's context."""
    mirror = root("DATA") / "mirrors" / (repo + ".git")
    if os.environ.get(repositories()[repo]["tokenEnv"]):
        fetch(job)
    else:
        run_logged(
            infisical() + [sys.executable, str(SELF), "fetch", str(job)],
            log,
            check=True,
        )
    git = [executable("git")]
    run_logged(
        git
        + ["clone", "--no-checkout", "--no-hardlinks", str(mirror), str(job / "src")],
        log,
        check=True,
    )
    run_logged(
        git + ["-C", str(job / "src"), "checkout", "--detach", sha], log, check=True
    )
    save(
        job / "job.json",
        {"repo": repo, "sha": sha, "context": declared_context(job / "src")},
    )


def start_unit(job: Path, repo: str, sha: str, log: TextIO, *, retry: bool) -> None:
    """Publish the pending status and start the job's transient systemd unit."""
    try:
        pending(job, log)
    except (RuntimeError, OSError) as error:
        log.write(
            str(error)
            if isinstance(error, RuntimeError)
            else "Pending status publication failed"
        )
    unit = "ci-gate-" + repo.replace("/", "-") + "-" + sha[:12]
    if retry:
        # The previous transient unit may still be collecting.
        unit += "-retry-" + str(time.time_ns())
    command = [
        executable("systemd-run"),
        "--user",
        "--unit",
        unit,
        "--collect",
        "-p",
        # A backstop only: the run enforces its queue and gate limits itself, and needs time to publish.
        "RuntimeMaxSec=" + str(queue_timeout() + run_timeout() + 120),
        "-p",
        "TimeoutStopSec=45",
        "-p",
        "KillMode=mixed",
    ]
    # Transient units do not inherit SSH's environment. Forward service settings,
    # never credentials; Infisical owns the unit's secret injection.
    for key, value in os.environ.items():
        if (
            key.startswith("CI_GATE_")
            and key not in {entry["tokenEnv"] for entry in repositories().values()}
            or key in {"XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"}
        ):
            command.append("--setenv=" + key + "=" + value)
    run_logged(
        command + infisical() + [sys.executable, str(SELF), "run", str(job)],
        log,
        check=True,
    )


def submit(repo: str, sha: str) -> int:
    job = job_path(repo, sha)
    # Every submission launches its unit through Infisical: fail before any job state exists.
    infisical()
    job.mkdir(parents=True, exist_ok=True)
    with lock(job / "submit.lock"):
        retry = False
        if (job / "result.json").exists():
            result = load(job / "result.json")
            if result["state"] != "error":
                if result.get("publicationError") and not republish(job, repo, result):
                    return 1
                print(json.dumps(result))
                return 0
            # Wait for the previous run to release its lock before replacing its result.
            with lock(job / "run.lock"):
                shutil.rmtree(job / "src", ignore_errors=True)
                (job / "result.json").unlink()
                (job / "job.json").unlink(missing_ok=True)
            retry = True
        if (job / "job.json").exists():
            print(json.dumps({"state": "running", "job": str(job), "sha": sha}))
            return 0
        save(job / "job.json", {"repo": repo, "sha": sha})
        try:
            with (job / "log").open("a") as log, lock(repo_lock(repo)):
                checkout(job, repo, sha, log)
            with (job / "log").open("a") as log:
                start_unit(job, repo, sha, log, retry=retry)
        except (OSError, subprocess.SubprocessError):
            failed = {
                "repo": repo,
                "sha": sha,
                "image": None,
                "exitCode": 1,
                "state": "error",
                "startedAt": now(),
                "finishedAt": now(),
                "durationSeconds": 0,
                "queuedSeconds": 0,
                "timings": PhaseTimings().record(),
                "error": "submission failed",
            }
            save(job / "result.json", failed)
            shutil.rmtree(job / "src", ignore_errors=True)
            raise RuntimeError(
                "Submission failed; inspect job log: " + str(job)
            ) from None
    print(json.dumps({"state": "running", "job": str(job), "sha": sha}))
    return 0


def now() -> str:
    return datetime.now(UTC).isoformat()


def runtime_flags(*, build: bool = False) -> list[str]:
    # NUC Podman 6.1.4 passes --no-new-keyring during builds; runsc rejects it.
    # Build only the owner's allowlisted repositories' Containerfiles with
    # Podman's default runtime. Actual gate execution stays inside gVisor, on its
    # KVM platform: the NUC's /dev/kvm cut a seam-test run from 62.5 s to 49.9 s
    # against the default systrap platform (2026-12-01 trial, same SHA and CPUs).
    key = "CI_GATE_BUILD_RUNTIME_FLAGS" if build else "CI_GATE_RUNTIME_FLAGS"
    default = (
        []
        if build
        else [
            "--runtime",
            "/usr/local/bin/runsc",
            "--runtime-flag=ignore-cgroups",
            "--runtime-flag=platform=kvm",
        ]
    )
    flags: list[str] = json.loads(os.environ.get(key, json.dumps(default)))
    return flags


def offline_flags(flags: list[str]) -> list[str]:
    sandboxed = any("runsc" in flag for flag in flags)
    return ["--network=none", *(["--runtime-flag=network=none"] if sandboxed else [])]


def checkout_file(src: Path, relative: str) -> Path:
    path = (src / relative).resolve()
    if not path.is_relative_to(src.resolve()):
        raise RuntimeError("Configuration path escapes checkout")
    return path


def run(job: Path) -> int:
    metadata = load(job / "job.json")
    validate(metadata["repo"], metadata["sha"])
    if job.resolve() != job_path(metadata["repo"], metadata["sha"]).resolve():
        raise RuntimeError("Job directory does not match configured state directory")
    with lock(job / "run.lock"):
        if (job / "result.json").exists():
            result = load(job / "result.json")
            return (
                0
                if result["state"] == "success" and not result.get("publicationError")
                else 1
            )
        return execute(job, metadata)


def run_logged(
    argv: list[str],
    log: TextIO | tuple[IO[bytes], TextIO],
    *,
    check: bool,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[bytes]:
    stdout, stderr = log if isinstance(log, tuple) else (log, log)
    return subprocess.run(
        argv,
        stdout=stdout,
        stderr=stderr,
        env=env,
        timeout=timeout,
        check=check,
    )


def container_command(argv: list[str], log: TextIO) -> int:
    process = subprocess.Popen(argv, stdout=log, stderr=log)
    try:
        return process.wait()
    except BaseException:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise


@contextmanager
def container_lifetime(
    podman: str, container: str, log: TextIO
) -> Generator[None, None, None]:
    try:
        yield
    finally:
        # Keep the global slot until an interrupted container is stopped.
        run_logged([podman, "rm", "--force", container], log, timeout=30, check=False)


@dataclass
class PhaseTimings:
    bootstrap: float = 0.0
    audit: float = 0.0
    gate: float = 0.0

    def record(self) -> dict[str, float]:
        return {
            "bootstrapSeconds": round(self.bootstrap, 3),
            "auditSeconds": round(self.audit, 3),
            "gateSeconds": round(self.gate, 3),
        }


@dataclass
class Attempt:
    """One gate execution's outcome so far; the result record is built from it whatever happens."""

    job: Path
    metadata: dict[str, Any]
    image: object = None
    state: str = "error"
    code: int = 1
    reason: str | None = None
    queued: float | None = None
    timings: PhaseTimings = field(default_factory=PhaseTimings)


def terminated(signum: int, frame: FrameType | None) -> NoReturn:
    raise RuntimeError("timeout")


def post_create(config: dict[str, Any]) -> str:
    """The devcontainer's postCreateCommand as one shell command ('' when there is none)."""
    post = config.get("postCreateCommand", "")
    if isinstance(post, list) and all(isinstance(arg, str) for arg in post):
        post = shlex.join(post)
    if not isinstance(post, str):
        raise RuntimeError("Invalid postCreateCommand")
    return post


def configured_image(
    src: Path, config: dict[str, Any], repo: str
) -> tuple[object, Path | None]:
    """The gate image the devcontainer names, with the Containerfile that builds it (None for a pulled image)."""
    if "build" in config:
        dockerfile = checkout_file(
            src, ".devcontainer/" + config["build"]["dockerfile"]
        )
        digest = hashlib.sha256(dockerfile.read_bytes()).hexdigest()[:12]
        return "localhost/ci-gate/" + repo.replace("/", "-") + ":" + digest, dockerfile
    return config["image"], None


def prepare_image(
    podman: str, image: object, dockerfile: Path | None, log: TextIO
) -> str:
    """Check the image name and build a Containerfile image that does not exist yet."""
    if not isinstance(image, str) or not image or image.startswith("-"):
        raise RuntimeError("Invalid container image")
    if dockerfile is not None:
        exists = container_command([podman, "image", "exists", image], log)
        if exists == 1:
            built = container_command(
                [
                    podman,
                    "build",
                    *runtime_flags(build=True),
                    "-t",
                    image,
                    "-f",
                    str(dockerfile),
                    str(dockerfile.parent),
                ],
                log,
            )
            if built:
                raise RuntimeError("Image build failed")
            remove_older_images(podman, image, log)
        elif exists:
            raise RuntimeError("Podman image lookup failed")
    return image


def image_names(podman: str, repository: str, log: TextIO) -> set[str]:
    with tempfile.TemporaryFile() as output:
        listed = run_logged(
            [
                podman,
                "image",
                "ls",
                "--format",
                "{{.Repository}}:{{.Tag}}",
                "--filter",
                "reference=" + repository,
            ],
            (output, log),
            timeout=60,
            check=False,
        )
        output.seek(0)
        names = set(output.read().decode().split())
    if listed.returncode:
        raise RuntimeError("Podman image listing failed")
    return names


def remove_older_images(podman: str, image: str, log: TextIO) -> None:
    repository = image.rpartition(":")[0]
    for older in sorted(image_names(podman, repository, log) - {image}):
        if older.rpartition(":")[0] != repository:
            continue
        if container_command([podman, "image", "rm", older], log):
            raise RuntimeError("Older image removal failed")


def bootstrap_command(post: str, audit: list[str] | None) -> str:
    """The online phase: the devcontainer setup, then the dependency audit when one is set."""
    return ((post + "\n") if post else "") + (
        "bootstrap_status=$?\n"
        'if (( bootstrap_status )); then exit "$bootstrap_status"; fi\n'
        ": > /ci-gate-state/bootstrapped"
        + (
            " && : > /ci-gate-state/auditing && exec " + shlex.join(audit)
            if audit is not None
            else ""
        )
    )


def container_exit(run_argv: list[str], image: str, command: str, log: TextIO) -> int:
    code = container_command(
        [*run_argv, "-w", "/work", image, "bash", "-c", command], log
    )
    if code in {125, 126, 127} or code < 0:
        raise RuntimeError("Podman execution failed")
    return code


def online_bootstrap(
    attempt: Attempt,
    run_argv: list[str],
    image: str,
    command: str,
    log: TextIO,
) -> None:
    with tempfile.TemporaryDirectory(prefix="execute-", dir=attempt.job) as phase:
        marker = Path(phase) / "bootstrapped"
        audit_marker = Path(phase) / "auditing"
        start, wall_start = time.monotonic(), time.time()
        try:
            attempt.code = container_exit(
                [*run_argv, "-v", phase + ":/ci-gate-state:rw"],
                image,
                command,
                log,
            )
        finally:
            elapsed = time.monotonic() - start
            bootstrap = elapsed
            if audit_marker.is_file():
                bootstrap = min(
                    elapsed, max(0.0, audit_marker.stat().st_mtime - wall_start)
                )
                attempt.timings.audit = elapsed - bootstrap
            attempt.timings.bootstrap += bootstrap
        if not marker.is_file():
            raise RuntimeError(f"Container bootstrap failed (exit {attempt.code})")
        if attempt.code:
            attempt.state, attempt.reason = "failure", "dependency audit failed"


def package_cache_flags(repo: str) -> list[str]:
    flags = []
    for name, variable in PACKAGE_CACHES.items():
        host = root("CACHE") / "packages" / repo / name
        host.mkdir(mode=0o700, parents=True, exist_ok=True)
        host.chmod(0o700)
        mount = "/ci-gate-cache/" + name
        flags.extend(["-v", f"{host}:{mount}:rw", "-e", f"{variable}={mount}"])
    return flags


def setup_inputs(src: Path, post: str) -> dict[str, tuple[str, int, str]]:
    """Fingerprint checkout files named directly in the setup command."""
    lexer = shlex.shlex(post, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        raise OSError("Unable to tokenize postCreateCommand") from None
    src = src.resolve()
    inputs = {}
    for token in tokens:
        relative = Path(token)
        if relative.is_absolute() or "\x00" in token:
            continue
        path = (src / relative).resolve()
        if not path.is_relative_to(src) or ".git" in path.relative_to(src).parts:
            continue
        if path.is_file():
            with path.open("rb") as stream:
                inputs[token] = (
                    path.relative_to(src).as_posix(),
                    stat.S_IMODE(os.fstat(stream.fileno()).st_mode),
                    hashlib.file_digest(stream, "sha256").hexdigest(),
                )
    return inputs


def env_cache(
    attempt: Attempt, image: str, post: str, declared: list[str] | None, log: TextIO
) -> tuple[Path, list[str]] | None:
    src = attempt.job / "src"
    # The index records the path, mode and content ID of each tracked dependency input.
    with tempfile.TemporaryFile() as output:
        run_logged(
            [
                executable("git"),
                "-C",
                str(src),
                "ls-files",
                "--stage",
                "-z",
                "--",
                *DEPENDENCY_INPUTS,
            ],
            (output, log),
            check=True,
        )
        output.seek(0)
        tracked = output.read()
    if not tracked and declared is None:
        return None
    dirs = (
        declared if declared is not None else [".venv", ".venv-engine", "node_modules"]
    )
    settings = json.dumps([image, post, dirs, setup_inputs(src, post)], sort_keys=True)
    key = hashlib.sha256(settings.encode() + tracked).hexdigest()
    repo_key = hashlib.sha256(attempt.metadata["repo"].encode()).hexdigest()
    return root("CACHE") / "envs" / repo_key / key, dirs


def prepare_env_cache(
    attempt: Attempt, image: str, post: str, spec: GateSpec, log: TextIO
) -> tuple[str, tuple[Path, list[str]] | None]:
    src = attempt.job / "src"
    try:
        cache = (
            env_cache(attempt, image, post, spec.env_cache_dirs, log)
            if post and spec.env_cache_dirs != []
            else None
        )
        if cache is not None:
            snapshot, dirs = cache
            with lock(repo_lock(attempt.metadata["repo"])):
                if restore_env(snapshot, src, dirs, log):
                    return "", None
            return post, (
                snapshot,
                [relative for relative in dirs if not env_path(src, relative).exists()],
            )
    except (OSError, subprocess.SubprocessError):
        log.write("Environment cache unavailable; running postCreateCommand.\n")
    return post, None


def env_path(base: Path, relative: str) -> Path:
    path = base / relative
    if path.resolve() != base.resolve() / relative:
        raise OSError("Environment cache path traverses a symlink")
    return path


def reflink(source: Path, destination: Path, log: TextIO) -> None:
    run_logged(
        [executable("cp"), "--reflink=auto", "-a", "--", str(source), str(destination)],
        log,
        check=True,
    )


def restore_env(snapshot: Path, src: Path, dirs: list[str], log: TextIO) -> bool:
    if not snapshot.is_dir():
        return False
    with tempfile.TemporaryDirectory(prefix="ci-gate-env-", dir=src) as temporary:
        staged = Path(temporary)
        targets = set()
        for relative in dirs:
            source = env_path(snapshot, relative)
            if not source.is_dir():
                continue
            target = env_path(src, relative)
            if target.exists():
                raise OSError("Environment cache target is unavailable")
            install = target
            while not install.parent.exists():
                install = install.parent
            if not install.parent.is_dir():
                raise OSError("Environment cache target is unavailable")
            copy = staged / relative
            copy.parent.mkdir(parents=True, exist_ok=True)
            reflink(source, copy, log)
            targets.add(install)
        installed = []
        try:
            for target in sorted(targets):
                copy = staged / target.relative_to(src)
                copy.rename(target)
                installed.append((copy, target))
        except OSError:
            for copy, target in reversed(installed):
                target.rename(copy)
            raise
    return bool(targets)


def save_env(snapshot: Path, src: Path, dirs: list[str], log: TextIO) -> None:
    if snapshot.exists():
        return
    sources = [(env_path(src, relative), relative) for relative in dirs]
    populated = [(path, relative) for path, relative in sources if path.is_dir()]
    if not populated:
        return
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="saving-", dir=snapshot.parent
    ) as temporary:
        pending = Path(temporary) / "snapshot"
        for source, relative in populated:
            target = pending / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            reflink(source, target, log)
        pending.rename(snapshot)


def user_mapping(podman: str, image: str, log: TextIO) -> list[str]:
    with tempfile.TemporaryFile() as output:
        inspected = run_logged(
            [podman, "image", "inspect", "--format", "{{.Config.User}}", image],
            (output, log),
            timeout=60,
            check=False,
        )
        output.seek(0)
        user = output.read().decode().strip()
    if inspected.returncode:
        raise RuntimeError("Podman image inspection failed")
    uid, _, gid = user.partition(":")
    if user in {"", "root", "0", "0:0"}:
        return []
    if not re.fullmatch(r"[0-9]+", uid) or not re.fullmatch(r"[0-9]*", gid):
        raise RuntimeError(f"Container image user {user} must be numeric")
    return [f"--userns=keep-id:uid={uid},gid={gid or uid}"]


def run_gate(attempt: Attempt, podman: str, container: str, log: TextIO) -> None:
    """Read the declared gate, prepare the image and run the gate, recording each step on ``attempt``."""
    src = attempt.job / "src"
    config = load(checkout_file(src, DEVCONTAINER))
    spec = gate_spec(config)
    post = post_create(config)
    repo = attempt.metadata["repo"]
    repo_mutex = repo_lock(repo)
    start = time.monotonic()
    with lock(repo_mutex):
        attempt.image, dockerfile = configured_image(src, config, repo)
        image = prepare_image(podman, attempt.image, dockerfile, log)
    run_argv = [
        podman,
        "run",
        "--rm",
        "--name",
        container,
        *runtime_flags(),
        *user_mapping(podman, image, log),
        "-v",
        str(src) + ":/work:rw",
    ]
    post, pending_cache = prepare_env_cache(attempt, image, post, spec, log)
    online_argv = [*run_argv, *package_cache_flags(repo)]
    attempt.timings.bootstrap = time.monotonic() - start
    online_bootstrap(
        attempt, online_argv, image, bootstrap_command(post, spec.audit), log
    )
    if attempt.code:
        return
    if pending_cache is not None:
        start = time.monotonic()
        try:
            with lock(repo_mutex):
                save_env(pending_cache[0], src, pending_cache[1], log)
        except (OSError, subprocess.SubprocessError):
            log.write(
                "Environment cache save failed; continuing with the bootstrapped checkout.\n"
            )
        finally:
            attempt.timings.bootstrap += time.monotonic() - start
    start = time.monotonic()
    try:
        attempt.code = container_exit(
            [
                *run_argv,
                *offline_flags(runtime_flags()),
                "-e",
                "UV_OFFLINE=1",
                "-e",
                "UV_NO_SYNC=1",
            ],
            image,
            "exec " + shlex.join(spec.command),
            log,
        )
    finally:
        attempt.timings.gate = time.monotonic() - start
    attempt.state = "success" if attempt.code == 0 else "failure"
    budget = spec.budget_seconds
    elapsed = attempt.timings.gate
    if attempt.code == 0 and budget is not None and elapsed > budget:
        attempt.state = "failure"
        attempt.reason = f"CI budget exceeded ({elapsed:.1f}s > {budget:g}s)"


def running(job: Path, index: int, log: TextIO) -> None:
    """Replace the queued pending status once the job holds a slot; a failure only loses that hint."""
    try:
        publish(job, "pending", f"Running on NUC (slot {index})")
    except (RuntimeError, OSError) as error:
        log.write(
            (
                str(error)
                if isinstance(error, RuntimeError)
                else "Running status publication failed"
            )
            + "\n"
        )


def finish(job: Path, result: dict[str, Any], description: str) -> int:
    """Publish the final status and save the result; 0 only for a published success."""
    try:
        publish(job, result["state"], description)
    except (RuntimeError, OSError) as error:
        message = (
            str(error)
            if isinstance(error, RuntimeError)
            else "GitHub status publication failed"
        )
        result["publicationError"] = message
        print(message, file=sys.stderr)
        with (job / "log").open("a") as log:
            log.write(message + "\n")
    finally:
        # A completed result means both the gate and final publication have finished.
        save(job / "result.json", result)
    return (
        0 if result["state"] == "success" and not result.get("publicationError") else 1
    )


def execute(job: Path, metadata: dict[str, Any]) -> int:
    start, started = time.monotonic(), now()
    attempt = Attempt(job, metadata)
    container = (
        "ci-gate-" + metadata["repo"].replace("/", "-") + "-" + metadata["sha"][:12]
    )
    podman = executable("podman")
    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        with (job / "log").open("a", buffering=1) as log:
            try:
                with slot() as index, container_lifetime(podman, container, log):
                    attempt.queued = time.monotonic() - start
                    running(job, index, log)
                    with slot_resources(index), deadline_alarm(run_timeout()):
                        run_gate(attempt, podman, container, log)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as error:
                attempt.reason = (
                    str(error)
                    if isinstance(error, RuntimeError)
                    else "Infrastructure failure (" + type(error).__name__ + ")"
                )
                log.write(attempt.reason + "\n")
                attempt.state, attempt.code = "error", 1
    except (OSError, subprocess.SubprocessError):
        attempt.state, attempt.code, attempt.reason = (
            "error",
            1,
            "Container cleanup failed",
        )
    finally:
        signal.signal(signal.SIGTERM, previous)
        total = time.monotonic() - start
        # A job that never got a slot spent all its time queued.
        queued = total if attempt.queued is None else attempt.queued
        result = {
            **attempt.metadata,
            "image": attempt.image,
            "exitCode": attempt.code,
            "state": attempt.state,
            "startedAt": started,
            "finishedAt": now(),
            "durationSeconds": round(total - queued, 3),
            "queuedSeconds": round(queued, 3),
            "timings": attempt.timings.record(),
        }
        if attempt.reason:
            result["error"] = attempt.reason
        shutil.rmtree(job / "src", ignore_errors=True)
    return finish(job, result, status_description(result))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("submit", "status", "wait", "logs"):
        command = commands.add_parser(name)
        command.add_argument("repo")
        command.add_argument("sha")
        if name == "wait":
            command.add_argument("--timeout", type=float, default=1200)
        if name == "logs":
            command.add_argument("--tail", type=int)
    commands.add_parser("run").add_argument("job", type=Path)
    commands.add_parser("fetch").add_argument("job", type=Path)
    command = commands.add_parser("publish")
    command.add_argument("job", type=Path)
    command.add_argument("state")
    command.add_argument("description")
    command = commands.add_parser(
        "hold", help="run a command (a trial gate, a benchmark) inside a gate slot"
    )
    command.add_argument("argv", nargs=argparse.REMAINDER)
    return parser


def hold(argv: list[str]) -> int:
    """Run argv while holding a gate slot pinned to its CPUs, so ad-hoc container work never competes with gates."""
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        raise RuntimeError("hold needs a command: ci_gate.py hold -- <command>")
    with slot() as index, slot_resources(index):
        print(f"Holding gate slot {index}", file=sys.stderr, flush=True)
        return subprocess.call(argv)


def show_logs(job: Path, tail: int | None) -> None:
    with (job / "log").open() as stream:
        if tail is None:
            shutil.copyfileobj(stream, sys.stdout)
        elif tail:
            sys.stdout.writelines(deque(stream, maxlen=tail))


def await_result(job: Path, command: str, timeout: float) -> int:
    """Print the job's result (status, or wait until ``timeout``); exit 0 success, 1 failure, 2 timeout."""
    deadline = time.monotonic() + timeout
    while True:
        if (job / "result.json").exists():
            result = load(job / "result.json")
            print(json.dumps(result))
            if result.get("publicationError"):
                print(result["publicationError"], file=sys.stderr)
                return 1
            return 0 if result["state"] == "success" else 1
        if command == "status":
            if not (job / "job.json").exists():
                raise RuntimeError("Unknown job")
            print(json.dumps({"state": "running", "job": str(job)}))
            return 0
        if time.monotonic() >= deadline:
            print("Timed out waiting for " + str(job), file=sys.stderr)
            return 2
        time.sleep(0.1)


def main() -> int:
    os.umask(0o077)
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "submit":
        return submit(args.repo, args.sha)
    if args.command == "run":
        return run(args.job)
    if args.command == "hold":
        return hold(args.argv)
    if args.command == "fetch":
        fetch(args.job)
    elif args.command == "publish":
        publish(args.job, args.state, args.description)
    elif args.command == "logs":
        job = job_path(args.repo, args.sha)
        if args.tail is not None and args.tail < 0:
            parser.error("--tail must be nonnegative")
        show_logs(job, args.tail)
    else:
        return await_result(
            job_path(args.repo, args.sha), args.command, getattr(args, "timeout", 0)
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        # Never print subprocess argv/output or HTTP exception details: authentication
        # headers may be present. Repository-controlled output is only in the job log.
        print(
            str(error)
            if isinstance(error, RuntimeError)
            else "CI gate operation failed; inspect the job log.",
            file=sys.stderr,
        )
        sys.exit(1)
