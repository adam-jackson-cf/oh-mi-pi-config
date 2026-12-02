import importlib.util
import json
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


def test_agent_rails_fast_forwards_and_retries_a_failed_install(tmp_path: Path) -> None:
    source = tmp_path / "source"
    checkout = tmp_path / "Agent Rails"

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
    installer.write_text("exit 1\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "initial")
    git(tmp_path, "clone", "-q", str(source), str(checkout))
    old = git(checkout, "rev-parse", "HEAD")

    installer.write_text(
        "test -f .ready || exit 1\nprintf '%s\\n' installed >> .installed\n"
    )
    git(source, "add", ".")
    git(source, "commit", "-qm", "update")
    new = git(source, "rev-parse", "HEAD")

    check = rollout.Rollout({}, check=True, pin="1.0.0")
    check.rails_checkout("local", checkout, None)
    assert check.rows == [["local", "agent-rails", old, new, "-", "stale"]]
    assert git(checkout, "rev-parse", "HEAD") == old

    apply = rollout.Rollout({}, pin="1.0.0")
    apply.rails_checkout("local", checkout, None)
    assert apply.rows[-1] == ["local", "agent-rails", new, new, "-", "install-failed"]
    assert "install failed" in apply.report()
    check.rails_checkout("local", checkout, None)
    assert check.rows[-1] == ["local", "agent-rails", new, new, "-", "install-pending"]

    (checkout / ".ready").touch()
    apply.rails_checkout("local", checkout, None)
    assert apply.rows[-1] == ["local", "agent-rails", new, new, "-", "current"]
    apply.rails_checkout("local", checkout, None)
    assert (checkout / ".installed").read_text() == "installed\n"

    (checkout / "scripts/install.sh").write_text("exit 2\n")
    apply.rails_checkout("local", checkout, None)
    assert apply.rows[-1][-1] == "dirty-blocked"


if __name__ == "__main__":
    unittest.main()
