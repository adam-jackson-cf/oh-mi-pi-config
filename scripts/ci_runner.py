#!/usr/bin/env python3
"""Run a CI runner role's submit, wait, status or logs command for one exact revision.

Roles map to commands in the machine config `<omp base>/ci-runners.json` (override the
path with OMP_CI_RUNNERS), written per device by `scripts/device_rollout.py`. A null
submit means the runner starts on push. A null wait or status uses the built-in GitHub
poller for --context: the required context must be a `success` commit status or a
successful check run on the exact SHA, whoever posts it. With --pr, github-actions
reads the PR's check rollup and verifies its head matches the SHA. Each role's
`timeout` (seconds) is the default wait limit; --timeout overrides it.

Exit codes: 0 success, 1 failure or error, 2 configuration error, 3 pending (status),
124 built-in wait timed out; configured commands pass their own exit code through.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parents[1]
OPERATIONS = ("submit", "wait", "status", "logs")


class ConfigError(Exception):
    pass


def config_path() -> Path:
    return Path(os.environ.get("OMP_CI_RUNNERS") or BASE / "ci-runners.json")


def rollout_hint() -> str:
    return (
        f"run python3 {BASE / 'scripts' / 'device_rollout.py'} to write ci-runners.json"
    )


def load_role(role: str) -> dict[str, Any]:
    path = config_path()
    try:
        document = json.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"{path} does not exist; {rollout_hint()}") from None
    except (OSError, ValueError):
        raise ConfigError(f"{path} is not readable JSON; {rollout_hint()}") from None
    runners = document.get("runners") if isinstance(document, dict) else None
    if (
        not isinstance(document, dict)
        or document.get("schemaVersion") != 1
        or not isinstance(runners, dict)
    ):
        raise ConfigError(
            f"{path} is not a schemaVersion 1 runner config; {rollout_hint()}"
        )
    spec = runners.get(role)
    if not isinstance(spec, dict):
        raise ConfigError(
            f"runner role {role!r} is not configured in {path}; {rollout_hint()}"
        )
    for operation in OPERATIONS:
        argv = spec.get(operation, "missing")
        if argv is not None and (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(arg, str) or not arg for arg in argv)
        ):
            raise ConfigError(
                f"runner role {role!r} has an invalid {operation!r} command in {path}; "
                f"{rollout_hint()}"
            )
    timeout = spec.get("timeout")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ConfigError(
            f"runner role {role!r} has no positive timeout in {path}; {rollout_hint()}"
        )
    return spec


def substitute(argv: list[str], values: dict[str, str]) -> list[str]:
    """Replace {repo} {sha} {timeout} {tail} inside each argv element; other braces stay."""
    pattern = re.compile(r"\{(" + "|".join(values) + r")\}")
    return [pattern.sub(lambda match: values[match.group(1)], arg) for arg in argv]


def run_operation(argv: list[str]) -> int:
    return subprocess.run(argv, check=False).returncode


def gh_json(*args: str) -> Any:
    result = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if result.returncode:
        # gh output is not echoed: it can carry request details.
        raise RuntimeError(
            f"gh {' '.join(args)} failed with exit code {result.returncode}"
        )
    return json.loads(result.stdout)


def context_state(repo: str, sha: str, context: str) -> str:
    """Return success, failure or pending for the context on the exact SHA."""
    states = []
    combined = gh_json("api", f"repos/{repo}/commits/{sha}/status")
    for status in combined.get("statuses") or []:
        if status.get("context") == context:
            states.append(
                {"success": "success", "pending": "pending"}.get(
                    status.get("state"), "failure"
                )
            )
    runs = (
        gh_json("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100").get(
            "check_runs"
        )
        or []
    )
    named = [run for run in runs if run.get("name") == context]
    if named:
        latest = max(named, key=lambda run: run.get("id") or 0)
        if latest.get("status") != "completed":
            states.append("pending")
        else:
            states.append(
                "success" if latest.get("conclusion") == "success" else "failure"
            )
    return rollup_state(states)


def rollup_state(states: list[str]) -> str:
    if "failure" in states:
        return "failure"
    if "pending" in states or not states:
        return "pending"
    return "success"


def pr_context_state(repo: str, sha: str, context: str, pr: int) -> str:
    view = gh_json(
        "pr", "view", str(pr), "--repo", repo, "--json", "headRefOid,statusCheckRollup"
    )
    if view.get("headRefOid") != sha:
        print(f"PR #{pr} head does not match expected SHA {sha}", file=sys.stderr)
        return "failure"
    states = []
    for check in view.get("statusCheckRollup") or []:
        kind = check.get("__typename")
        if kind == "CheckRun" and check.get("name") == context:
            if check.get("status") != "COMPLETED":
                states.append("pending")
            else:
                states.append(
                    "success" if check.get("conclusion") == "SUCCESS" else "failure"
                )
        if kind == "StatusContext" and check.get("context") == context:
            states.append(
                {"SUCCESS": "success", "PENDING": "pending", "EXPECTED": "pending"}.get(
                    check.get("state"), "failure"
                )
            )
    return rollup_state(states)


def report(repo: str, sha: str, context: str, state: str) -> None:
    print(json.dumps({"repo": repo, "sha": sha, "context": context, "state": state}))


def poll(args: argparse.Namespace) -> int:
    deadline = time.monotonic() + args.timeout
    while True:
        state = (
            context_state(args.repo, args.sha, args.context)
            if args.pr is None
            else pr_context_state(args.repo, args.sha, args.context, args.pr)
        )
        if args.operation == "status" or state != "pending":
            report(args.repo, args.sha, args.context, state)
            return {"success": 0, "failure": 1}.get(state, 3)
        if time.monotonic() >= deadline:
            report(args.repo, args.sha, args.context, "timeout")
            print(
                f"Timed out after {args.timeout:g}s waiting for {args.context} on {args.sha}",
                file=sys.stderr,
            )
            return 124
        time.sleep(min(args.interval, max(deadline - time.monotonic(), 0)))


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("operation", choices=OPERATIONS)
    parser.add_argument("role")
    parser.add_argument("repo")
    parser.add_argument("sha")
    parser.add_argument(
        "--context",
        help="the gate's ci.requiredContext; required by the built-in poller",
    )
    parser.add_argument(
        "--pr", type=int, help="PR number for github-actions wait or status"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        help="wait limit in seconds (default: the role's configured timeout)",
    )
    parser.add_argument("--tail", type=int, default=200, help="log lines to show")
    parser.add_argument(
        "--interval", type=float, default=10, help="built-in poller interval in seconds"
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("repo must be OWNER/REPO")
    if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
        parser.error("sha must be 40 lowercase hex characters")
    if args.context is not None and not args.context.strip():
        parser.error("--context must be non-empty")
    if args.pr is not None and (
        args.pr <= 0
        or args.role != "github-actions"
        or args.operation not in ("wait", "status")
    ):
        parser.error(
            "--pr requires a positive number and github-actions wait or status"
        )
    if (
        args.timeout is not None
        and not args.timeout >= 0
        or args.tail < 0
        or not args.interval > 0
    ):
        parser.error(
            "--timeout and --tail must be non-negative and --interval positive"
        )
    return args


def builtin(args: argparse.Namespace) -> int:
    """Run an operation whose configured command is null: a push-started submit or the built-in poller."""
    if args.operation == "submit":
        print(f"runner {args.role!r} starts on push; nothing to submit for {args.sha}")
        return 0
    if args.operation == "logs":
        print(f"runner {args.role!r} has no logs command configured", file=sys.stderr)
        return 2
    if args.context is None:
        print(
            f"runner {args.role!r} {args.operation} uses the built-in poller; "
            "pass --context with the gate's ci.requiredContext",
            file=sys.stderr,
        )
        return 2
    try:
        return poll(args)
    except (RuntimeError, ValueError, OSError) as error:
        message = (
            str(error)
            if isinstance(error, RuntimeError)
            else "GitHub status lookup failed"
        )
        print(message, file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    try:
        spec = load_role(args.role)
    except ConfigError as error:
        print(str(error), file=sys.stderr)
        return 2
    command = spec[args.operation]
    if args.pr is not None and command is not None:
        print("--pr requires the built-in poller", file=sys.stderr)
        return 2
    if args.timeout is None:
        args.timeout = float(spec["timeout"])
    if command is None:
        return builtin(args)
    values = {
        "repo": args.repo,
        "sha": args.sha,
        "timeout": f"{args.timeout:g}",
        "tail": str(args.tail),
    }
    try:
        return run_operation(substitute(command, values))
    except OSError:
        print(
            f"runner {args.role!r} {args.operation} command could not start: {command[0]}",
            file=sys.stderr,
        )
        return 127


if __name__ == "__main__":
    sys.exit(main())
