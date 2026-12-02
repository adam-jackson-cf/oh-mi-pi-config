import importlib.util
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

import pytest
from _subprocess import run_text

pytestmark = pytest.mark.seam


PROCESS_TIMEOUT = 60
MODULE = Path(__file__).resolve().parents[1] / "scripts/device_rollout.py"
spec = importlib.util.spec_from_file_location("device_rollout", MODULE)
assert spec is not None
assert spec.loader is not None
rollout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rollout)


def test_rollout_cli_help_is_available_without_running_a_rollout() -> None:
    result = rollout.run_command([sys.executable, str(MODULE), "--help"])
    assert result.returncode == 0
    assert "--check" in result.stdout


def test_pipeline_reports_missing_producer_and_consumer(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing-command")
    exits_cleanly = [sys.executable, "-c", "pass"]
    assert rollout.run_pipeline([missing], exits_cleanly) == (
        127,
        127,
        f"cannot start {missing}",
    )
    assert rollout.run_pipeline(exits_cleanly, [missing]) == (
        0,
        127,
        f"cannot start {missing}",
    )


class JudgeKeyTests(unittest.TestCase):
    def test_credential_builder_emits_auth_import_document(self) -> None:
        env = {"PATH": "/usr/bin:/bin", "FAKE_JUDGE_KEY": "fake-value"}
        result = run_text(
            [
                sys.executable,
                "-c",
                rollout.CREDENTIAL_BUILDER,
                "FAKE_JUDGE_KEY",
                "typesafe",
            ],
            env=env,
            check=False,
            timeout=PROCESS_TIMEOUT,
        )
        assert result.returncode == 0
        assert json.loads(result.stdout) == {
            "version": 1,
            "credentials": [
                {
                    "provider": "typesafe",
                    "credential": {"type": "api_key", "key": "fake-value"},
                }
            ],
        }
        missing = run_text(
            [
                sys.executable,
                "-c",
                rollout.CREDENTIAL_BUILDER,
                "FAKE_JUDGE_KEY",
                "typesafe",
            ],
            env={"PATH": "/usr/bin:/bin"},
            check=False,
            timeout=PROCESS_TIMEOUT,
        )
        assert (missing.returncode, missing.stdout) == (3, "")

    def test_pipeline_streams_stdout_to_stdin_without_output(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "sink"
            codes = rollout.run_pipeline(
                [sys.executable, "-c", "print('payload')"],
                [
                    sys.executable,
                    "-c",
                    f"import sys; open({str(sink)!r}, 'w').write(sys.stdin.read())",
                ],
            )
            assert codes == (0, 0, "")
            assert sink.read_text() == "payload\n"
            failed = rollout.run_pipeline(
                [sys.executable, "-c", "print('payload')"],
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.stdin.read(); sys.exit('import refused')",
                ],
            )
            assert failed == (0, 1, "import refused")


@pytest.fixture
def rails_install_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, args in (
        ("bun", "install --frozen-lockfile"),
        ("uv", "sync --locked --project engine"),
    ):
        tool = tools / name
        tool.write_text(
            f'#!/bin/sh\ntest "$*" = "{args}" || exit 1\n'
            f'printf "%s\\n" {name} >> .install-steps\n'
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.usefixtures("rails_install_tools")
@pytest.mark.parametrize("update", [False, True], ids=["fresh-clone", "fast-forward"])
def test_agent_rails_retries_and_records_successful_install(
    tmp_path: Path, update: bool
) -> None:
    source = tmp_path / "source"
    checkout = tmp_path / "Agent Rails"
    launcher = tmp_path / ".local/bin/agent-rails"
    launcher.parent.mkdir(parents=True)

    def git(path: Path, *args: str) -> str:
        return run_text(
            [
                "git",
                "-C",
                str(path),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            check=True,
            timeout=PROCESS_TIMEOUT,
        ).stdout.strip()

    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    (source / "scripts").mkdir()
    installer = source / "scripts/install.sh"
    installer.write_text(
        "test -f .ready || exit 1\n"
        "mkdir -p node_modules/zod\n"
        "touch node_modules/zod/package.json\n"
        f"touch {shlex.quote(str(launcher))}\n"
        "printf '%s\\n' installed >> .install-steps\n"
    )
    git(source, "add", ".")
    git(source, "commit", "-qm", "initial")
    git(tmp_path, "clone", "-q", str(source), str(checkout))
    old = git(checkout, "rev-parse", "HEAD")

    if update:
        zod = checkout / "node_modules/zod/package.json"
        zod.parent.mkdir(parents=True)
        zod.touch()
        launcher.touch()
        git(checkout, "config", "--local", "agent-rails.installedRevision", old)
        git(source, "commit", "--allow-empty", "-qm", "update")
    new = git(source, "rev-parse", "HEAD")

    machine = rollout.Machine(home=tmp_path)
    check = rollout.Rollout({}, machine, check=True, pin="1.0.0")
    initial_state = "stale" if update else "install-needed"
    check.rails_checkout("local", checkout, None)
    assert check.rows == [["local", "agent-rails", old, new, "-", initial_state]]
    assert git(checkout, "rev-parse", "HEAD") == old
    assert not (checkout / ".install-steps").exists()

    apply = rollout.Rollout({}, machine, pin="1.0.0")
    apply.rails_checkout("local", checkout, None)
    assert apply.rows[-1] == ["local", "agent-rails", new, new, "-", "install-failed"]
    assert check.rails_checkout("local", checkout, None) == "install-needed"

    (checkout / ".ready").touch()
    assert apply.rails_checkout("local", checkout, None) == "current"
    assert (
        git(checkout, "config", "--local", "--get", "agent-rails.installedRevision")
        == new
    )
    assert check.rails_checkout("local", checkout, None) == "current"
    assert apply.rails_checkout("local", checkout, None) == "current"
    assert (checkout / ".install-steps").read_text().splitlines() == [
        "bun",
        "uv",
        "bun",
        "uv",
        "installed",
    ]

    for artifact in (launcher, checkout / "node_modules/zod/package.json"):
        artifact.unlink()
        assert check.rails_checkout("local", checkout, None) == "install-needed"
        assert apply.rails_checkout("local", checkout, None) == "current"
        assert artifact.is_file()

    launcher.unlink()
    (checkout / ".ready").unlink()
    assert apply.rails_checkout("local", checkout, None) == "install-failed"
    launcher.touch()
    assert check.rails_checkout("local", checkout, None) == "install-needed"

    (checkout / "scripts/install.sh").write_text("exit 2\n")
    assert apply.rails_checkout("local", checkout, None) == "dirty-blocked"


if __name__ == "__main__":
    unittest.main()
