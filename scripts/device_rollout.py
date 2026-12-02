#!/usr/bin/env python3
"""Report device revisions and update skills, Agent Rails and OMP deployments.

Apply mode also provisions the judge key into each device's omp credential store
(Infisical -> builder -> `omp auth import -`, streamed over stdin only), runs a
`omp find` canary per device, fails a device whose `omp --version` differs from the
package.json pin of @oh-my-pi/pi-coding-agent (both modes).
"""

import argparse
import json
import re
import shlex
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The omp package whose package.json pin every device's `omp --version` must equal.
OMP_PACKAGE = "@oh-my-pi/pi-coding-agent"
# `omp --version` prints one line such as `omp/19.0.1`.
OMP_VERSION_LINE = re.compile(r"^omp/(\d+\.\d+\.\d+)$", re.MULTILINE)
# Configuration keys in the registry that are not hosts.
SETTINGS = ("local", "infisical", "judgeKey", "findCanary", "agentRails")
RAILS_INSTALLED = "agent-rails.installedRevision"
# Reads the secret named by argv[1] from the environment and prints an
# `omp auth export` document for provider argv[2]; the key never reaches argv.
CREDENTIAL_BUILDER = (
    "import json, os, sys\n"
    "key = os.environ.get(sys.argv[1], '')\n"
    "if not key:\n"
    "    sys.exit(3)\n"
    "json.dump({'version': 1, 'credentials': [{'provider': sys.argv[2],"
    " 'credential': {'type': 'api_key', 'key': key}}]}, sys.stdout)\n"
)


def omp_pin(checkout: Path) -> str:
    """The exact @oh-my-pi/pi-coding-agent version package.json pins in `checkout`."""
    try:
        document = json.loads((checkout / "package.json").read_text())
        pin = document["devDependencies"][OMP_PACKAGE]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"package.json has no {OMP_PACKAGE} pin: {error}") from None
    if not isinstance(pin, str) or not re.fullmatch(r"\d+\.\d+\.\d+", pin):
        raise ValueError(f"package.json must pin {OMP_PACKAGE} to an exact version")
    return pin


class CommandError(Exception):
    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
Pipeline = Callable[[list[str], list[str]], tuple[int, int, str]]


def run_command(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


# Long unbroken word runs in a consumer's error line could be credential material; never report them.
SECRET_LIKE = re.compile(r"[A-Za-z0-9_\-+/=.]{20,}")


def failure_line(stderr: bytes | None) -> str:
    """The consumer's last stderr line, with credential-like runs redacted, at most 200 characters."""
    lines = [
        line.strip()
        for line in (stderr or b"").decode(errors="replace").splitlines()
        if line.strip()
    ]
    return SECRET_LIKE.sub("<redacted>", lines[-1])[:200] if lines else ""


def run_pipeline(producer: list[str], consumer: list[str]) -> tuple[int, int, str]:
    """Stream producer stdout into consumer stdin.

    Returns both exit codes and the consumer's redacted last stderr line; all other output is
    discarded, and the producer's output never leaves the pipe."""
    try:
        source = subprocess.Popen(
            producer, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except OSError:
        return 127, 127, f"cannot start {producer[0]}"
    with source:
        try:
            sink = subprocess.run(
                consumer, stdin=source.stdout, capture_output=True, check=False
            )
            code, reason = sink.returncode, failure_line(sink.stderr)
        except OSError:
            code, reason = 127, f"cannot start {consumer[0]}"
    assert source.returncode is not None
    return source.returncode, code, reason


def shell_path(path: str) -> str:
    return (
        '"$HOME"/' + shlex.quote(path[2:])
        if path.startswith("~/")
        else shlex.quote(path)
    )


@dataclass(frozen=True)
class Machine:
    """Where the rollout runs and how it runs commands; tests replace each part."""

    runner: Runner = run_command
    pipeline: Pipeline = run_pipeline
    home: Path = field(default_factory=Path.home)
    hostname: str = field(default_factory=socket.gethostname)


class Rollout:
    def __init__(
        self,
        hosts: dict[str, Any],
        machine: Machine | None = None,
        *,
        check: bool = False,
        pin: str,
    ) -> None:
        machine = Machine() if machine is None else machine
        self.pin = pin
        hostname = machine.hostname.split(".")[0].lower()
        self.local: str = hosts.get("local", {}).get(hostname, hostname)
        self.hosts = {
            host: config
            for host, config in hosts.items()
            if host not in (*SETTINGS, self.local, hostname)
        }
        self.infisical = hosts.get("infisical")
        self.judge_key = hosts.get("judgeKey")
        self.canary = hosts.get("findCanary")
        self.rails_path: str | None = hosts.get("agentRails")
        self.local_has_rails = self.local in hosts
        self.machine = machine
        self.check = check
        self.rows: list[list[str]] = []
        self.notes: list[str] = []

    def remote(self, argv: list[str], host: str) -> list[str]:
        command = shlex.join(argv)
        config = self.hosts[host]
        if config.get("loginShell"):
            command = "bash -lc " + shlex.quote(command)
        target = config.get("sshHost", host)
        return [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            target,
            command,
        ]

    def command(
        self, argv: list[str], host: str | None = None, allowed: Sequence[int] = (0,)
    ) -> subprocess.CompletedProcess[str]:
        if host:
            argv = self.remote(argv, host)
        try:
            result = self.machine.runner(argv)
        except OSError:
            raise CommandError("unreachable" if host else "failed") from None
        if result.returncode not in allowed:
            raise CommandError(
                "unreachable" if host and result.returncode == 255 else "failed"
            )
        return result

    def git(
        self,
        path: str | Path,
        *args: str,
        host: str | None = None,
        allowed: Sequence[int] = (0,),
    ) -> subprocess.CompletedProcess[str]:
        if host:
            # Expand only the configured home-relative path, never command output.
            script = "git -C " + shell_path(str(path)) + " " + shlex.join(args)
            return self.command(["sh", "-c", script], host, allowed)
        return self.command(["git", "-C", str(path), *args], allowed=allowed)

    def checkout(
        self, device: str, component: str, path: str | Path, host: str | None = None
    ) -> str:
        deployed = expected = "-"
        state = "failed"
        try:
            self.git(path, "fetch", "origin", host=host)
            expected = self.git(
                path, "rev-parse", "origin/main", host=host
            ).stdout.strip()
            deployed = self.git(path, "rev-parse", "HEAD", host=host).stdout.strip()
            state = "current" if deployed == expected else "stale"
            if host:
                dirty = self.git(
                    path, "status", "--porcelain", "--untracked-files=no", host=host
                )
                if dirty.stdout.strip():
                    state = "dirty-blocked"
            if host and not self.check and state != "dirty-blocked":
                self.git(path, "pull", "--ff-only", "origin", "main", host=host)
                deployed = self.git(path, "rev-parse", "HEAD", host=host).stdout.strip()
                expected = self.git(
                    path, "rev-parse", "origin/main", host=host
                ).stdout.strip()
                state = "current" if deployed == expected else "stale"
        except CommandError as error:
            state = error.state
        self.rows.append([device, component, deployed, expected, "-", state])
        return state

    def fast_forward_rails(
        self, path: str | Path, host: str | None, deployed: str, expected: str
    ) -> str:
        if deployed != expected:
            self.git(path, "merge", "--ff-only", "origin/main", host=host)
            return self.git(path, "rev-parse", "HEAD", host=host).stdout.strip()
        return deployed

    def rails_artifacts_exist(self, path: str | Path, host: str | None) -> bool:
        zod = str(Path(path) / "node_modules/zod/package.json")
        launcher = "~/.local/bin/agent-rails"
        if host:
            probe = f"test -f {shell_path(zod)} && test -f {shell_path(launcher)}"
            return (
                self.command(["sh", "-c", probe], host, allowed=(0, 1)).returncode == 0
            )
        return Path(zod).is_file() and (self.machine.home / launcher[2:]).is_file()

    def rails_install_state(
        self, path: str | Path, host: str | None, deployed: str, *, changed: bool
    ) -> str:
        if not re.fullmatch(r"[0-9a-f]{40}", deployed):
            raise CommandError("failed")
        installed = self.git(
            path,
            "config",
            "--local",
            "--get",
            RAILS_INSTALLED,
            host=host,
            allowed=(0, 1),
        ).stdout.strip()
        if (
            not changed
            and installed == deployed
            and self.rails_artifacts_exist(path, host)
        ):
            return "current"
        if self.check:
            return "install-needed"
        target = shell_path(str(path))
        try:
            # An incomplete repair must not inherit a successful stamp.
            if installed == deployed:
                self.git(
                    path, "config", "--local", "--unset-all", RAILS_INSTALLED, host=host
                )
            script = (
                f"cd {target} && bun install --frozen-lockfile"
                " && uv sync --locked --project engine && bash scripts/install.sh"
            )
            if host:
                script = (
                    'export PATH="$HOME/.local/share/mise/installs/bun/1.4.4/bin:'
                    "$HOME/.local/share/mise/shims:$HOME/.local/bin:$HOME/.bun/bin:"
                    '/opt/homebrew/bin:$PATH" && ' + script
                )
            self.command(["sh", "-c", script], host)
            if not self.rails_artifacts_exist(path, host):
                raise CommandError("install-failed")
            self.git(path, "config", "--local", RAILS_INSTALLED, deployed, host=host)
        except CommandError as error:
            if error.state == "unreachable":
                raise
            return "install-failed"
        return "current"

    def rails_checkout(self, device: str, path: str | Path, host: str | None) -> str:
        deployed = expected = "-"
        try:
            probe = self.git(
                path, "rev-parse", "--show-prefix", host=host, allowed=(0, 128)
            )
            if probe.returncode or probe.stdout.strip():
                self.notes.append(f"{device}: Agent Rails checkout missing at {path}")
                raise CommandError("not-cloned")
            self.git(path, "fetch", "origin", host=host)
            expected = self.git(
                path, "rev-parse", "origin/main", host=host
            ).stdout.strip()
            deployed = self.git(path, "rev-parse", "HEAD", host=host).stdout.strip()
            dirty = self.git(
                path, "status", "--porcelain", "--untracked-files=no", host=host
            )
            if dirty.stdout.strip():
                raise CommandError("dirty-blocked")
            before = deployed
            if not self.check:
                deployed = self.fast_forward_rails(path, host, deployed, expected)
            state = "stale"
            if self.check or deployed == expected:
                state = self.rails_install_state(
                    path, host, deployed, changed=before != deployed
                )
                if state == "current" and deployed != expected:
                    state = "stale"
            if state == "install-failed":
                self.notes.append(f"{device}: Agent Rails install failed at {path}")
        except CommandError as error:
            state = error.state
        self.rows.append([device, "agent-rails", deployed, expected, "-", state])
        return state

    def provision(self, host: str | None = None) -> str | None:
        """Stream the judge key from Infisical into `omp auth import -`; None on success, else why."""
        key, source = self.judge_key, self.infisical
        if key is None or source is None:
            return "the registry's infisical or judgeKey setting is incomplete"
        try:
            producer = [
                "infisical",
                "run",
                "--silent",
                "--projectId",
                source["project"],
                "--env",
                source["environment"],
                "--",
                sys.executable,
                "-c",
                CREDENTIAL_BUILDER,
                key["secret"],
                key["provider"],
            ]
        except (TypeError, KeyError):
            return "the registry's infisical or judgeKey setting is incomplete"
        consumer = ["omp", "auth", "import", "-"]
        if host:
            consumer = self.remote(consumer, host)
        try:
            produced, imported, reason = self.machine.pipeline(producer, consumer)
        except OSError:
            return "cannot start the key pipeline"
        if produced:
            return f"infisical exited {produced}"
        if imported:
            return f"omp auth import exited {imported}" + (
                f": {reason}" if reason else ""
            )
        return None

    def find(self, host: str | None = None) -> str:
        """Run the find canary and return its coverage, or why it has none."""
        canary = self.canary or {}
        path = canary["path"]
        if host:
            target = shell_path(path)
        else:
            target = shlex.quote(
                str(self.machine.home / path[2:]) if path.startswith("~/") else path
            )
        script = (
            "omp find " + shlex.quote(canary["query"]) + " " + target + " --json -q"
        )
        try:
            result = self.command(["sh", "-c", script], host, allowed=(0, 1))
            coverage: object = json.loads(result.stdout).get("coverage")
        except CommandError as error:
            return error.state
        except (ValueError, AttributeError):
            return "failed"
        return (
            coverage
            if isinstance(coverage, str)
            and coverage in {"complete", "partial", "unavailable"}
            else "failed"
        )

    def finish_device(
        self, device: str, start: int, host: str | None = None, *, omp: bool = True
    ) -> None:
        """Apply key and find results to the device's rows from index `start`.

        Key provisioning and the find canary run only on devices that run omp."""
        rows = self.rows[start:]
        coverage: str | None
        if any(row[5] == "unreachable" for row in rows):
            coverage = "unreachable"
        elif not omp:
            coverage = None
        else:
            coverage = None
            failure = (
                self.provision(host) if self.judge_key and not self.check else None
            )
            if failure:
                coverage = "key-failed"
                self.notes.append(
                    f"{device}: judge key provisioning failed ({failure})"
                )
            if self.canary:
                found = self.find(host)
                coverage = coverage or found
        for row in rows:
            row[4] = coverage or "-"
            if coverage and coverage != "complete" and row[5] == "current":
                row[5] = "find-blocked"

    def omp_version(self, device: str, start: int, host: str | None = None) -> None:
        """Record the device's `omp --version` against the package.json pin as a row."""
        reported = "-"
        if any(row[5] == "unreachable" for row in self.rows[start:]):
            state = "unreachable"
        else:
            try:
                output = self.command(["omp", "--version"], host).stdout
                found = OMP_VERSION_LINE.findall(output)
                if len(found) != 1:
                    raise CommandError("failed")
                reported = found[0]
                state = "current" if reported == self.pin else "version-mismatch"
            except CommandError as error:
                state = error.state
        if state == "version-mismatch":
            self.notes.append(
                f"{device}: omp {reported} differs from the package.json pin {self.pin}; "
                f"install omp {self.pin} there"
            )
        self.rows.append([device, "omp-version", reported, self.pin, "-", state])

    def deployment(
        self, host: str, config: dict[str, Any], *, local_ready: bool
    ) -> None:
        deployed = expected = "-"
        state = "failed"
        try:
            if not local_ready:
                raise CommandError("failed")
            source = self.machine.home / ".omp"
            branch = "origin/" + config["branch"]
            expected = self.git(source, "rev-parse", branch).stdout.strip()
            if not self.check:
                try:
                    self.command(["systemctl", "--user", "start", config["unit"]], host)
                except CommandError:
                    # No journal messages or command environments: status metadata only.
                    status = self.command(
                        [
                            "systemctl",
                            "--user",
                            "status",
                            config["unit"],
                            "--no-pager",
                            "--lines=0",
                        ],
                        host,
                        allowed=(0, 1, 3),
                    )
                    lines = [
                        line.strip()
                        for line in status.stdout.splitlines()
                        if line.strip().startswith(("Active:", "Result:"))
                    ]
                    self.notes.append(
                        f"{host}: service failed; status tail: "
                        + " | ".join(lines[-10:])
                    )
                    raise CommandError("failed") from None
            result = self.command(
                ["sh", "-c", "cat " + shell_path(config["stateFile"])], host
            )
            deployment = json.loads(result.stdout)
            revision = deployment["revision"]
            if (
                not isinstance(revision, str)
                or len(revision) != 40
                or any(char not in "0123456789abcdef" for char in revision)
            ):
                raise ValueError("invalid revision")
            deployed = revision
            if deployed != expected:
                state = "stale"
            else:
                state = "failed" if "installed_revision" in deployment else "current"
        except CommandError as error:
            state = error.state
        except (ValueError, KeyError, TypeError):
            deployed = "-"
            state = "failed"
        self.rows.append([host, "omp", deployed, expected, "-", state])

    def execute(self) -> int:
        local_omp = self.checkout(self.local, "omp", self.machine.home / ".omp")
        agents = self.machine.home / ".agents"
        self.checkout(self.local, "agents", agents)
        if self.rails_path and self.local_has_rails:
            local_rails = self.machine.home / self.rails_path.removeprefix("~/")
            self.rails_checkout(self.local, local_rails, None)
        self.finish_device(self.local, 0)
        self.omp_version(self.local, 0)
        for host, config in self.hosts.items():
            start = len(self.rows)
            self.checkout(host, "agents", config["agents"], host)
            rails_ready = not self.rails_path or (
                self.rails_checkout(host, self.rails_path, host) == "current"
            )
            if "omp" in config and (self.check or rails_ready):
                self.deployment(
                    host, config["omp"], local_ready=local_omp in {"current", "stale"}
                )
            self.finish_device(host, start, host, omp="omp" in config)
            if "omp" in config:
                self.omp_version(host, start, host)
        return int(any(row[5] != "current" for row in self.rows))

    def report(self) -> str:
        rows = [
            ("device", "component", "deployed", "expected", "find", "state"),
            *self.rows,
        ]
        widths = [max(len(row[column]) for row in rows) for column in range(6)]
        return "\n".join(
            "  ".join(
                value.ljust(width) for value, width in zip(row, widths, strict=True)
            ).rstrip()
            for row in rows
        ) + ("\n" + "\n".join(self.notes) if self.notes else "")


def main(argv: list[str] | None = None, machine: Machine | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fetch and report without updating, installing, starting services or provisioning keys",
    )
    args = parser.parse_args(argv)
    registry = Path(__file__).with_name("device-rollout-hosts.json")
    rollout = Rollout(
        json.loads(registry.read_text()),
        machine,
        check=args.check,
        pin=omp_pin(Path(__file__).resolve().parents[1]),
    )
    code = rollout.execute()
    print(rollout.report())
    return code


if __name__ == "__main__":
    sys.exit(main())
