#!/usr/bin/env python3
"""Run allowlisted exact-revision CI gates in rootless Podman on the NUC.

The gate policy comes from the repo's agent-rails config, never from the checked-out tree: a
NUC-local copy at <XDG_DATA_HOME or ~/.local/share>/ci-gate/configs/<owner>/<name>/config.json.
The engine's config validator validates it. Only a config with ci.enabled true and ci.runner "ci-gate"
runs here: commands.ci is the offline gate, ci.requiredContext the status context, and
commands.audit runs online after the devcontainer setup when gates.audit is true.

`ci_gate.py config-import <file>` installs a config made by `/agentrails export`: it validates
the file, checks its repo.slug is allowlisted in ci-gate-repos.json and writes it atomically.

Jobs share CI_GATE_SLOTS slots (default 2), each pinned to an even share of the CPUs. A job waits
at most CI_GATE_QUEUE_TIMEOUT seconds for a slot, then runs for at most CI_GATE_TIMEOUT seconds.
`ci_gate.py hold -- <command>` runs other container work (a trial gate, a benchmark) in a slot.
"""

import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import IO, Any, NoReturn, TextIO, cast

# The agent-rails engine's config validator, located from this file.
sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "agent"
        / "extensions"
        / "agent-rails"
        / "engine"
    ),
)
from guardrails.context.config import validator

SELF = Path(__file__).resolve()


def executable(name: str) -> str:
    return os.environ.get("CI_GATE_" + name.upper().replace("-", "_"), name)


def root(kind: str) -> Path:
    default = "~/.local/state" if kind == "STATE" else "~/.local/share"
    return (
        Path(os.environ.get("XDG_" + kind + "_HOME", default)).expanduser() / "ci-gate"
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


def config_file(repo: str) -> Path:
    """The NUC-local agent-rails config of an allowlisted owner/name (lowercase path)."""
    owner, name = repo.lower().split("/")
    return root("DATA") / "configs" / owner / name / validator.CONFIG_FILE


def checked_config(config: object, slug: str, where: Path) -> dict[str, Any]:
    """The config when the engine validator accepts it for slug; else RuntimeError naming its problems."""
    problems = validator.validate(config, origin=slug)
    if problems:
        raise RuntimeError(
            f"Invalid agent-rails config {where}: {'; '.join(problems)}"
            " (no ci.requiredContext)"
        )
    return cast(dict[str, Any], config)


def repo_settings(repo: str) -> dict[str, Any]:
    """The allowlisted repo's agent-rails config, validated, that routes its CI to ci-gate."""
    path = config_file(repo)
    try:
        config = validator.read_config(path)
    except validator.ConfigError as error:
        if error.kind == "missing":
            raise RuntimeError(
                f"No agent-rails config for {repo} at {path}; run ci_gate.py config-import "
                "with a file made by /agentrails export (no ci.requiredContext)"
            ) from None
        raise RuntimeError(
            f"Invalid agent-rails config {path}: {error} (no ci.requiredContext)"
        ) from None
    settings = checked_config(config, repo.lower(), path)
    ci = settings["ci"]
    if not ci["enabled"] or ci["runner"] != "ci-gate":
        raise RuntimeError(f"config for {repo} does not route CI to ci-gate")
    return settings


def required_context(settings: dict[str, Any]) -> str:
    """The commit status context: ci.requiredContext."""
    context: str = settings["ci"]["requiredContext"]
    return context


def gate_argv(settings: dict[str, Any]) -> list[str]:
    """The offline gate: commands.ci, which the validator requires for the ci-gate runner."""
    argv: list[str] = settings["commands"]["ci"]
    return argv


def audit_argv(settings: dict[str, Any]) -> list[str] | None:
    """commands.audit when gates.audit is on, else None (the validator ties the two)."""
    if not settings["gates"]["audit"]:
        return None
    argv: list[str] = settings["commands"]["audit"]
    return argv


def config_import(source: Path) -> int:
    """Validate an exported config, check its slug is allowlisted and install it atomically."""
    try:
        config = validator.read_config(source)
    except validator.ConfigError as error:
        raise RuntimeError(f"Cannot import {source}: {error}") from None
    repo = config.get("repo") if isinstance(config, dict) else None
    slug = repo.get("slug") if isinstance(repo, dict) else None
    if not isinstance(slug, str) or slug not in {
        name.lower() for name in repositories()
    }:
        raise RuntimeError(
            f"Cannot import {source}: repo.slug {slug!r} is not allowlisted in ci-gate-repos.json"
        )
    checked_config(config, slug, source)
    target = config_file(slug)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".config.")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(config, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    print(f"Imported the agent-rails config for {slug} to {target}")
    return 0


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
    return seconds("CI_GATE_TIMEOUT", 1200)


def queue_timeout() -> int:
    """CI_GATE_QUEUE_TIMEOUT: how long a job may wait for a free slot."""
    return seconds("CI_GATE_QUEUE_TIMEOUT", 3600)


def slot_cpus(cpus: set[int], index: int, count: int) -> set[int]:
    """Slot index's even share of cpus (all of them when there are fewer CPUs than slots)."""
    ordered = sorted(cpus)
    share = len(ordered) // count
    return set(ordered[index * share : (index + 1) * share]) or cpus


@contextmanager
def slot() -> Generator[int, None, None]:
    """Hold one of CI_GATE_SLOTS slot locks, waiting at most CI_GATE_QUEUE_TIMEOUT; yields its index."""
    count = seconds("CI_GATE_SLOTS", 2)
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
    os.sched_setaffinity(0, slot_cpus(previous, index, seconds("CI_GATE_SLOTS", 2)))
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
    if not metadata.get("context"):
        raise RuntimeError(
            "No ci.requiredContext recorded for this job; check the repo's agent-rails config "
            "(ci_gate.py config-import)"
        )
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
    if not metadata.get("context"):
        log.write("No ci.requiredContext recorded; pending status not published.\n")
        return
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


def republish(job: Path, repo: str, result: dict[str, Any]) -> bool:
    """Retry the final status publication a cached result failed; True once it is published."""
    state = result["state"]
    description = (
        f"{state}: {result.get('error') or 'gate'} ({result['durationSeconds']:.1f}s)"
    )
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
    try:
        context = required_context(repo_settings(repo))
        save(job / "job.json", {"repo": repo, "sha": sha, "context": context})
    except (OSError, RuntimeError) as error:
        # run() records the same failure as an error result.
        log.write(
            (
                str(error)
                if isinstance(error, RuntimeError)
                else "Unreadable agent-rails config"
            )
            + "\n"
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
            or key in {"XDG_DATA_HOME", "XDG_STATE_HOME"}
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
class Attempt:
    """One gate execution's outcome so far; the result record is built from it whatever happens."""

    job: Path
    metadata: dict[str, Any]
    image: object = None
    state: str = "error"
    code: int = 1
    reason: str | None = None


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
        + (" && exec " + shlex.join(audit) if audit is not None else "")
    )


def container_exit(
    job: Path, run_argv: list[str], image: str, command: str, log: TextIO
) -> tuple[int, bool]:
    with tempfile.TemporaryDirectory(prefix="execute-", dir=job) as phase:
        code = container_command(
            [
                *run_argv,
                "-v",
                phase + ":/ci-gate-state:rw",
                "-w",
                "/work",
                image,
                "bash",
                "-c",
                command,
            ],
            log,
        )
        if code in {125, 126, 127} or code < 0:
            raise RuntimeError("Podman execution failed")
        return code, (Path(phase) / "bootstrapped").is_file()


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
    """Resolve the repo's config, prepare the image and run the gate, recording each step on ``attempt``."""
    src = attempt.job / "src"
    settings = repo_settings(attempt.metadata["repo"])
    attempt.metadata = {**attempt.metadata, "context": required_context(settings)}
    save(attempt.job / "job.json", attempt.metadata)
    audit = audit_argv(settings)
    gate = gate_argv(settings)
    config = load(checkout_file(src, ".devcontainer/devcontainer.json"))
    post = post_create(config)
    with lock(repo_lock(attempt.metadata["repo"])):
        attempt.image, dockerfile = configured_image(
            src, config, attempt.metadata["repo"]
        )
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
    attempt.code, bootstrapped = container_exit(
        attempt.job, run_argv, image, bootstrap_command(post, audit), log
    )
    if not bootstrapped:
        raise RuntimeError(f"Container bootstrap failed (exit {attempt.code})")
    if attempt.code:
        attempt.state, attempt.reason = "failure", "dependency audit failed"
        return
    attempt.code, _ = container_exit(
        attempt.job,
        [*run_argv, *offline_flags(runtime_flags())],
        image,
        "exec " + shlex.join(gate),
        log,
    )
    attempt.state = "success" if attempt.code == 0 else "failure"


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
        duration = round(time.monotonic() - start, 3)
        result = {
            **attempt.metadata,
            "image": attempt.image,
            "exitCode": attempt.code,
            "state": attempt.state,
            "startedAt": started,
            "finishedAt": now(),
            "durationSeconds": duration,
        }
        if attempt.reason:
            result["error"] = attempt.reason
        shutil.rmtree(job / "src", ignore_errors=True)
    return finish(
        job, result, f"{attempt.state}: {attempt.reason or 'gate'} ({duration:.1f}s)"
    )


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
    commands.add_parser("config-import").add_argument("file", type=Path)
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
    if args.command == "config-import":
        return config_import(args.file)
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
