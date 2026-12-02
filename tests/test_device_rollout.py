"""Device rollout classification without SSH, Infisical, omp or checkout side effects."""

import importlib.util
import io
import json
import shlex
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

pytestmark = pytest.mark.fast

MODULE = Path(__file__).resolve().parents[1] / "scripts/device_rollout.py"

spec = importlib.util.spec_from_file_location("device_rollout", MODULE)

assert spec is not None

assert spec.loader is not None

rollout = importlib.util.module_from_spec(spec)

spec.loader.exec_module(rollout)

HOSTS: dict[str, Any] = {
    "local": {"workstation": "developer", "file-host": "archive"},
    "infisical": {"project": "test-project", "environment": "test-env"},
    "judgeKey": {"secret": "FIXTURE_JUDGE_KEY", "provider": "typesafe"},
    "findCanary": {"query": "fixture search", "path": "~/.agents/scripts"},
    "archive": {"agents": "~/.agents"},
    "ci-host": {
        "loginShell": True,
        "agents": "~/.agents",
        "omp": {
            "unit": "deploy-fixture.service",
            "branch": "main",
            "stateFile": "~/.fixture/deployment.json",
        },
    },
}

PIN = rollout.omp_pin(MODULE.parents[1])

CURRENT = "a" * 40

OLD = "b" * 40

READ_TEXT = Path.read_text


def read_rollout_fixture(path: Path) -> str:
    if path.name == "device-rollout-hosts.json":
        return json.dumps(HOSTS)
    return READ_TEXT(path)


@dataclass
class Runner:
    """A fake command runner: answers rollout commands from its flags and records every argv."""

    stale: bool = False
    unreachable: bool = False
    dirty: bool = False
    service_failed: bool = False
    deployment_state: str | None = None
    pull_failed: bool = False
    coverage: str = "complete"
    find_output: str | None = None
    find_exit: int = 0
    version: str = f"omp/{PIN}"
    commands: list[list[str]] = field(default_factory=list)

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(argv)
        text = " ".join(argv)
        if argv[0] == "ssh" and self.unreachable:
            code, stdout = 255, ""
        else:
            code, stdout = (
                self.reads(text) or self.git(text) or self.service(text) or (0, "")
            )
        return subprocess.CompletedProcess(
            argv, code, stdout, "secret error not displayed"
        )

    def reads(self, text: str) -> tuple[int, str] | None:
        """Answers for the omp version and the find canary."""
        if "omp --version" in text:
            return 0, self.version + "\n"
        if "omp find" in text:
            return self.find_exit or int(self.coverage == "unavailable"), (
                self.find_output
                if self.find_output is not None
                else json.dumps({"coverage": self.coverage, "hits": []})
            )
        return None

    def git(self, text: str) -> tuple[int, str] | None:
        """Answers for git revision, status and pull commands."""
        if "rev-parse" in text:
            return 0, (OLD if "HEAD" in text and self.stale else CURRENT) + "\n"
        if "--porcelain" in text:
            return 0, " M tracked\n" if self.dirty else ""
        if "pull" in text and "--ff-only" in text:
            if not self.pull_failed:
                self.stale = False
            return int(self.pull_failed), ""
        return None

    def service(self, text: str) -> tuple[int, str] | None:
        """Answers for the deployment service and its state file."""
        if "systemctl" in text and "start" in text:
            return int(self.service_failed), ""
        if "systemctl" in text and "status" in text:
            return 3, "Active: failed (Result: exit-code)\nsecret log not displayed\n"
        if "cat" in text:
            return 0, (
                self.deployment_state
                if self.deployment_state is not None
                else json.dumps({"revision": OLD if self.stale else CURRENT})
            )
        return None


class Pipeline:
    def __init__(self, codes: tuple[int, int] = (0, 0), reason: str = "") -> None:
        self.codes = codes
        self.reason = reason
        self.calls: list[tuple[list[str], list[str]]] = []

    def __call__(
        self, producer: list[str], consumer: list[str]
    ) -> tuple[int, int, str]:
        self.calls.append((producer, consumer))
        return (*self.codes, self.reason)


def execute(
    runner: Runner,
    *,
    check: bool = True,
    hostname: str = "workstation",
    pipeline: Pipeline | None = None,
) -> tuple[Any, int]:
    """Run a rollout against the fakes from a local home of /local; the rollout and its exit code."""
    machine = rollout.Machine(
        runner=runner,
        pipeline=pipeline or Pipeline(),
        home=Path("/local"),
        hostname=hostname,
    )
    deployment = rollout.Rollout(HOSTS, machine, check=check, pin=PIN)
    return deployment, deployment.execute()


def row(deployment: Any, device: str, component: str) -> list[str]:
    found: list[str] = next(
        item for item in deployment.rows if item[:2] == [device, component]
    )
    return found


def checkouts(deployment: Any, skip: tuple[str, ...] = ()) -> list[list[str]]:
    """Checkout and deployment rows, excluding omp-version and skipped devices."""
    return [
        item
        for item in deployment.rows
        if item[1] != "omp-version" and item[0] not in skip
    ]


def test_missing_agent_rails_reports_each_affected_device_and_continues() -> None:
    registry = json.loads(MODULE.with_name("device-rollout-hosts.json").read_text())
    hosts = {
        name: registry[name]
        for name in ("local", "agentRails", "mac-cf3", "mac-cf2", "codex-omarchy-nuc")
    }
    runner = Runner()

    def command(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "--show-prefix" in " ".join(argv):
            return subprocess.CompletedProcess(argv, 128, "", "")
        return runner(argv)

    machine = rollout.Machine(
        runner=command, home=Path("/local"), hostname="cdhvc2hw3l"
    )
    deployment = rollout.Rollout(hosts, machine, check=True, pin=PIN)
    assert deployment.execute() == 1
    for host in ("mac-cf3", "mac-cf2", "codex-omarchy-nuc"):
        assert row(deployment, host, "agent-rails")[-1] == "not-cloned"
        assert row(deployment, host, "agents")[-1] == "current"
        assert f"{host}: Agent Rails checkout missing" in deployment.report()
    assert row(deployment, "codex-omarchy-nuc", "omp")[-1] == "current"
    assert {cmd[-2] for cmd in runner.commands if cmd[0] == "ssh"} == {
        "adams-macbook-pro.tailf3b31b.ts.net",
        "codex-omarchy-nuc",
    }


@pytest.mark.parametrize("login_shell", [False, True])
def test_remote_agent_rails_install_prepends_tool_paths(login_shell: bool) -> None:
    runner = Runner()
    machine = rollout.Machine(
        runner=runner, home=Path("/local"), hostname="workstation"
    )
    hosts = {"ci-host": {"loginShell": login_shell}}
    deployment = rollout.Rollout(hosts, machine, pin=PIN)

    assert (
        deployment.rails_install_state(
            "~/Agent Rails", "ci-host", CURRENT, changed=False
        )
        == "current"
    )
    (install,) = [
        argv[-1]
        for argv in runner.commands
        if "bun install --frozen-lockfile" in argv[-1]
    ]
    if login_shell:
        shell, flag, install = shlex.split(install)
        assert (shell, flag) == ("bash", "-lc")
    shell, flag, script = shlex.split(install)
    assert (shell, flag) == ("sh", "-c")
    assert script == (
        'export PATH="$HOME/.local/share/mise/installs/bun/1.4.4/bin:'
        "$HOME/.local/share/mise/shims:$HOME/.local/bin:$HOME/.bun/bin:"
        '/opt/homebrew/bin:$PATH" && cd "$HOME"/\'Agent Rails\''
        " && bun install --frozen-lockfile && uv sync --locked --project engine"
        " && bash scripts/install.sh"
    )


@pytest.mark.parametrize("install_failed", [True, False])
def test_remote_omp_starts_only_after_agent_rails_install(install_failed: bool) -> None:
    runner = Runner()

    def command(argv: list[str]) -> subprocess.CompletedProcess[str]:
        text = " ".join(argv)
        if "--show-prefix" in text:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "--get agent-rails.installedRevision" in text:
            return subprocess.CompletedProcess(argv, 1, "", "")
        if "bash scripts/install.sh" in text:
            runner.commands.append(argv)
            return subprocess.CompletedProcess(argv, int(install_failed), "", "")
        return runner(argv)

    machine = rollout.Machine(
        runner=command, home=Path("/local"), hostname="workstation"
    )
    hosts = {"ci-host": HOSTS["ci-host"], "agentRails": "~/Projects/tools/agent-rails"}
    deployment = rollout.Rollout(hosts, machine, pin=PIN)

    assert deployment.execute() == int(install_failed)
    commands = [" ".join(argv) for argv in runner.commands]
    installer = next(
        i for i, cmd in enumerate(commands) if "bash scripts/install.sh" in cmd
    )
    starts = [i for i, cmd in enumerate(commands) if "systemctl --user start" in cmd]
    if install_failed:
        assert row(deployment, "ci-host", "agent-rails")[-1] == "install-failed"
        assert starts == []
    else:
        assert row(deployment, "ci-host", "agent-rails")[-1] == "current"
        assert len(starts) == 1
        assert starts[0] > installer


class DeviceRolloutTests(unittest.TestCase):
    def test_current_and_read_only_check(self) -> None:
        runner = Runner()
        pipeline = Pipeline()
        deployment, code = execute(runner, pipeline=pipeline)
        assert pipeline.calls == []
        assert not any("pull" in cmd for cmd in runner.commands)
        assert code == 0
        assert {row[4] for row in checkouts(deployment, skip=("archive",))} == {
            "complete"
        }
        assert {row[5] for row in deployment.rows} == {"current"}
        assert not any(
            "pull" in " ".join(cmd) or "systemctl" in " ".join(cmd)
            for cmd in runner.commands
        )
        assert "device" in deployment.report()
        assert ["archive", "omp"] not in [item[:2] for item in deployment.rows]

    def test_local_label_resolves_normalized_hostname(self) -> None:
        deployment, code = execute(Runner(), hostname="WORKSTATION.example.test")
        assert code == 0
        assert [row[0] for row in deployment.rows[:2]] == ["developer"] * 2

    def test_unknown_local_label_uses_short_hostname(self) -> None:
        deployment, code = execute(Runner(), hostname="OTHER-MAC.example.test")
        assert code == 0
        assert [row[0] for row in deployment.rows[:2]] == ["other-mac"] * 2

    def test_local_registry_host_is_not_contacted(self) -> None:
        runner = Runner()
        deployment, code = execute(runner, hostname="FILE-HOST.local")
        assert code == 0
        assert [row[0] for row in deployment.rows[:2]] == ["archive"] * 2
        assert [row[:2] for row in deployment.rows[2:]] == [
            ["archive", "omp-version"],
            ["ci-host", "agents"],
            ["ci-host", "omp"],
            ["ci-host", "omp-version"],
        ]
        assert all(cmd[5] != "archive" for cmd in runner.commands if cmd[0] == "ssh")

    def test_stale_is_nonzero(self) -> None:
        deployment, code = execute(Runner(stale=True))
        assert code == 1
        assert {row[5] for row in checkouts(deployment)} == {"stale"}

    def test_unreachable_is_nonzero_and_does_not_crash(self) -> None:
        deployment, code = execute(Runner(unreachable=True))
        assert code == 1
        remote = [item for item in deployment.rows if item[0] != "developer"]
        assert {item[0] for item in remote} == {"archive", "ci-host"}
        assert {item[5] for item in remote} == {"unreachable"}
        assert row(deployment, "ci-host", "omp-version")[2] == "-"
        assert [row[4] for row in checkouts(deployment, ("developer",))] == [
            "unreachable"
        ] * 3
        assert "secret" not in deployment.report()

    def test_dirty_blocks_pull_in_both_modes(self) -> None:
        for check in (False, True):
            runner = Runner(dirty=True)
            deployment, code = execute(runner, check=check)
            assert code == 1
            assert row(deployment, "archive", "agents")[5] == "dirty-blocked"
            assert not any("--ff-only" in " ".join(cmd) for cmd in runner.commands)
            assert any(
                "--untracked-files=no" in " ".join(cmd) for cmd in runner.commands
            )

    def test_service_revision_is_checked_against_origin_main(self) -> None:
        runner = Runner(deployment_state=json.dumps({"revision": OLD}))
        deployment, code = execute(runner)
        assert code == 1
        assert row(deployment, "ci-host", "omp")[2:] == [
            OLD,
            CURRENT,
            "complete",
            "stale",
        ]
        assert (
            runner.commands.count([
                "git",
                "-C",
                "/local/.omp",
                "rev-parse",
                "origin/main",
            ])
            == 2
        )
        assert not any(
            "merge-base" in command or "rev-list" in command
            for command in runner.commands
        )

    def test_apply_pulls_only_remote_and_starts_service(self) -> None:
        runner = Runner(stale=True)
        deployment, code = execute(runner, check=False)
        assert code == 1  # Local revisions are never pulled.
        pulls = [cmd for cmd in runner.commands if "--ff-only" in " ".join(cmd)]
        assert len(pulls) == 2
        assert all(cmd[0] == "ssh" for cmd in pulls)
        assert [row[5] for row in checkouts(deployment, ("developer",))] == [
            "current"
        ] * 3
        assert any(
            "systemctl --user start deploy-fixture.service" in " ".join(cmd)
            for cmd in runner.commands
        )
        for cmd in runner.commands:
            if cmd[0] == "ssh":
                assert cmd[1:5] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
                if cmd[5] == "ci-host":
                    assert cmd[6].startswith("bash -lc ")
                    assert "git -C" not in (
                        cmd[6].replace(".agents", "") if ".omp" in cmd[6] else ""
                    )

    def test_service_failure_reports_safe_status(self) -> None:
        runner = Runner(service_failed=True)
        deployment, code = execute(runner, check=False)
        assert code == 1
        assert row(deployment, "ci-host", "omp")[5] == "failed"
        assert "Active: failed" in deployment.report()
        assert "secret" not in deployment.report()

    def test_malformed_deployment_is_failed(self) -> None:
        for state in ("{}", json.dumps({"revision": "g" * 40})):
            deployment, code = execute(Runner(deployment_state=state))
            assert code == 1
            assert row(deployment, "ci-host", "omp")[5] == "failed"

    def test_unreadable_local_checkout_stops_nuc_deployment(self) -> None:
        runner = Mock(side_effect=FileNotFoundError)
        machine = rollout.Machine(
            runner=runner,
            pipeline=Pipeline(),
            home=Path("/local"),
            hostname="workstation",
        )
        deployment = rollout.Rollout(HOSTS, machine, check=False, pin=PIN)
        assert deployment.execute() == 1
        assert row(deployment, "developer", "omp")[5] == "failed"
        assert row(deployment, "ci-host", "agents")[5] == "unreachable"
        assert row(deployment, "ci-host", "omp")[5] == "failed"
        assert not any(
            "systemctl" in " ".join(call.args[0]) for call in runner.call_args_list
        )

    def test_failed_pull_is_failed(self) -> None:
        deployment, code = execute(Runner(pull_failed=True), check=False)
        assert code == 1
        assert row(deployment, "archive", "agents")[5] == "failed"

    def test_cli_exit_and_table_use_injected_runner(self) -> None:
        for runner, expected in ((Runner(), 0), (Runner(unreachable=True), 1)):
            pipeline = Pipeline()
            with (
                redirect_stdout(io.StringIO()) as output,
                patch.object(
                    Path, "read_text", autospec=True, side_effect=read_rollout_fixture
                ),
            ):
                machine = rollout.Machine(
                    runner=runner,
                    pipeline=pipeline,
                    hostname="workstation",
                )
                assert rollout.main(["--check"], machine) == expected
            assert "deployed" in output.getvalue()
            assert "find" in output.getvalue().splitlines()[0]
            assert pipeline.calls == []

    def test_apply_streams_judge_key_to_every_device(self) -> None:
        pipeline = Pipeline()
        deployment, code = execute(Runner(), check=False, pipeline=pipeline)
        assert code == 0
        assert len(pipeline.calls) == 2
        key, source = HOSTS["judgeKey"], HOSTS["infisical"]
        for producer, consumer in pipeline.calls:
            assert producer[:7] == [
                "infisical",
                "run",
                "--silent",
                "--projectId",
                source["project"],
                "--env",
                source["environment"],
            ]
            assert producer[-2:] == [key["secret"], key["provider"]]
            assert (
                consumer == ["omp", "auth", "import", "-"]
                or consumer[0] == "ssh"
                and "omp auth import -" in consumer[-1]
            )
        assert [call[1][5] for call in pipeline.calls[1:]] == ["ci-host"]
        assert pipeline.calls[1][1][6].startswith("bash -lc ")

    def test_devices_without_omp_skip_key_and_find(self) -> None:
        runner, pipeline = Runner(), Pipeline((3, 1))
        deployment, _ = execute(runner, check=False, pipeline=pipeline)
        assert "archive" not in [
            call[1][5] for call in pipeline.calls if call[1][0] == "ssh"
        ]
        assert not any(
            "omp find" in " ".join(cmd) and "archive" in cmd for cmd in runner.commands
        )
        assert row(deployment, "archive", "agents")[4:] == ["-", "current"]
        assert "archive: judge key" not in deployment.report()

    def test_key_failure_keeps_rows_non_current(self) -> None:
        deployment, code = execute(Runner(), check=False, pipeline=Pipeline((3, 1)))
        assert code == 1
        assert {row[4] for row in checkouts(deployment, skip=("archive",))} == {
            "key-failed"
        }
        assert {row[5] for row in checkouts(deployment, skip=("archive",))} == {
            "find-blocked"
        }
        assert (
            "judge key provisioning failed (infisical exited 3)" in deployment.report()
        )

    def test_key_failure_names_the_import_error_without_credential_material(
        self,
    ) -> None:
        reason = rollout.failure_line(
            b"warming up\nerror: credential sk-or-v1-0123456789abcdef0123 rejected\n"
        )
        assert reason == "error: credential <redacted> rejected"
        deployment, code = execute(
            Runner(), check=False, pipeline=Pipeline((0, 1), reason)
        )
        assert code == 1
        assert (
            "judge key provisioning failed (omp auth import exited 1: "
            "error: credential <redacted> rejected)" in deployment.report()
        )
        assert "0123456789abcdef" not in deployment.report()

    def test_non_complete_find_keeps_rows_non_current(self) -> None:
        for coverage, output, find_exit in (
            ("partial", None, 0),
            ("unavailable", None, 1),
            ("failed", "not json", 0),
            ("failed", json.dumps({"coverage": "odd"}), 0),
            ("failed", None, 2),
        ):
            deployment, code = execute(
                Runner(coverage=coverage, find_output=output, find_exit=find_exit)
            )
            assert code == 1
            assert {row[4] for row in checkouts(deployment, skip=("archive",))} == {
                coverage
            }
            assert {row[5] for row in checkouts(deployment, skip=("archive",))} == {
                "find-blocked"
            }

    def test_find_canary_runs_on_configured_path(self) -> None:
        runner = Runner()
        execute(runner)
        finds = [
            " ".join(cmd) for cmd in runner.commands if "omp find" in " ".join(cmd)
        ]
        assert len(finds) == 2
        assert "/local/.agents/scripts --json -q" in finds[0]
        assert all("--json -q" in text for text in finds[1:])


def test_rollout_without_a_canary_leaves_find_blank() -> None:
    runner = Runner()
    machine = rollout.Machine(
        runner=runner, home=Path("/local"), hostname="workstation"
    )
    deployment = rollout.Rollout(
        {"local": HOSTS["local"]}, machine, check=True, pin=PIN
    )
    assert deployment.execute() == 0
    assert not any("omp find" in " ".join(cmd) for cmd in runner.commands)
    assert row(deployment, "developer", "omp")[4:] == ["-", "current"]


class JudgeKeySettingsTests(unittest.TestCase):
    def test_shipped_registry_supplies_judge_key_settings(self) -> None:
        text = MODULE.with_name("device-rollout-hosts.json").read_text()
        registry = json.loads(text)
        source = registry["infisical"]
        assert text.count(source["project"]) == 1
        assert "infisicalProject" not in registry["judgeKey"]
        assert registry["judgeKey"]["secret"]
        assert registry["judgeKey"]["provider"]
        assert source["project"] not in MODULE.read_text()

    def test_shipped_registry_deploys_main_on_the_nuc(self) -> None:
        registry = json.loads(MODULE.with_name("device-rollout-hosts.json").read_text())
        assert registry["codex-omarchy-nuc"]["omp"]["branch"] == "main"

    def test_incomplete_infisical_settings_prevent_key_provisioning(self) -> None:
        pipeline = Mock()
        machine = rollout.Machine(
            runner=Runner(),
            pipeline=pipeline,
            home=Path("/local"),
            hostname="workstation",
        )
        for source in (None, {"project": "test-project"}):
            deployment = rollout.Rollout(
                {**HOSTS, "infisical": source}, machine, pin=PIN
            )
            assert deployment.execute() == 1
            assert (
                "the registry's infisical or judgeKey setting is incomplete"
                in deployment.report()
            )
        pipeline.assert_not_called()

    def test_key_pipeline_launch_failure_marks_the_device_blocked(self) -> None:
        machine = rollout.Machine(
            runner=Runner(),
            pipeline=Mock(side_effect=OSError),
            home=Path("/local"),
            hostname="workstation",
        )
        deployment = rollout.Rollout(HOSTS, machine, pin=PIN)
        assert deployment.execute() == 1
        assert row(deployment, "developer", "omp")[4:] == ["key-failed", "find-blocked"]
        assert (
            "judge key provisioning failed (cannot start the key pipeline)"
            in deployment.report()
        )


class OmpVersionTests(unittest.TestCase):
    """Every omp device's `omp --version` against the package.json pin."""

    def test_omp_version_row_per_omp_device_matches_the_pin(self) -> None:
        runner = Runner()
        deployment, code = execute(runner)
        assert code == 0
        assert [item for item in deployment.rows if item[1] == "omp-version"] == [
            ["developer", "omp-version", PIN, PIN, "-", "current"],
            ["ci-host", "omp-version", PIN, PIN, "-", "current"],
        ]
        versions = [cmd for cmd in runner.commands if "omp --version" in " ".join(cmd)]
        assert versions[0] == ["omp", "--version"]
        assert versions[1][5] == "ci-host"
        assert versions[1][6] == "bash -lc 'omp --version'"
        assert not any("archive" in cmd for cmd in versions)

    def test_omp_version_mismatch_fails_the_row_and_reports_the_version(self) -> None:
        for check in (True, False):
            deployment, code = execute(Runner(version="omp/18.9.0"), check=check)
            assert code == 1
            assert row(deployment, "ci-host", "omp-version")[2:] == [
                "18.9.0",
                PIN,
                "-",
                "version-mismatch",
            ]
            assert (
                f"developer: omp 18.9.0 differs from the package.json pin {PIN}"
                in deployment.report()
            )

    def test_unreadable_omp_version_is_failed(self) -> None:
        for output in ("omp v19\n", f"omp/{PIN}\nomp/{PIN}", ""):
            deployment, code = execute(Runner(version=output))
            assert code == 1
            assert row(deployment, "developer", "omp-version")[2:] == [
                "-",
                PIN,
                "-",
                "failed",
            ]

    def test_omp_pin_requires_an_exact_package_json_version(self) -> None:
        assert (
            json.loads((MODULE.parents[1] / "package.json").read_text())[
                "devDependencies"
            ]["@oh-my-pi/pi-coding-agent"]
            == PIN
        )
        with tempfile.TemporaryDirectory(prefix="omp-pin-") as scratch:
            checkout = Path(scratch)
            for text in (
                None,
                "{",
                json.dumps({"devDependencies": {}}),
                json.dumps({"devDependencies": {rollout.OMP_PACKAGE: "^19.0.1"}}),
            ):
                if text is not None:
                    (checkout / "package.json").write_text(text)
                with pytest.raises(ValueError, match="pi-coding-agent"):
                    rollout.omp_pin(checkout)
            (checkout / "package.json").write_text(
                json.dumps({"devDependencies": {rollout.OMP_PACKAGE: "19.0.1"}})
            )
            assert rollout.omp_pin(checkout) == "19.0.1"


if __name__ == "__main__":
    unittest.main()
