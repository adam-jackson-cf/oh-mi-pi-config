import fcntl
import json
import shlex
import shutil
import signal
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from _subprocess import run_bytes
from test_device_rollout import CURRENT, Runner, execute, row
from test_omp_config_sync import sync

pytestmark = pytest.mark.seam

PROCESS_TIMEOUT = 60
HOST = "omarchy"
CONFIG = "agent/config.yml"
PROJECTS_RULE = "agent/rules/projects-folder.md"
BUN = f".local/share/mise/installs/bun/{sync.BUN_VERSION}/bin/bun"


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "source"
        self.runtime = self.root / ".omp"
        self.state = self.root / "state"
        self.source.mkdir()
        self.runtime.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.write("agent/skills/workflow-templates/SKILL.md", b"old workflow")
        self.write("agent/config.yml", b"old config")
        self.commit()
        self.previous = self.head()
        self.deploy()
        self.bun()
        self.tool(".local/bin/agent-introspection", "exit 0")
        handler = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, handler)

    def git(self, *args: str) -> bytes:
        completed = run_bytes(
            ["git", "-C", str(self.source), *args],
            check=True,
            timeout=PROCESS_TIMEOUT,
        )
        return completed.stdout

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").decode().strip()

    def write(self, name: str, data: bytes) -> None:
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def tool(self, name: str, body: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def bun(self, install: str = "exit 0") -> None:
        bun = shutil.which("bun")
        assert bun is not None
        self.tool(
            BUN,
            f'case "$1" in\n'
            f"--version) echo {sync.BUN_VERSION} ;;\n"
            f'-e) exec {shlex.quote(bun)} "$@" ;;\n'
            f"install) {install} ;;\n"
            "esac",
        )

    def commit(self) -> None:
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def publish_main(self) -> None:
        upstream = self.root / "upstream.git"
        self.git("init", "--bare", str(upstream))
        self.git("remote", "add", "origin", str(upstream))
        self.git("push", "origin", "main")

    def rename(self) -> None:
        self.git(
            "mv", "agent/skills/workflow-templates", "agent/skills/omp-dyna-workflows"
        )
        self.write("agent/config.yml", b"new config")
        self.commit()

    def deployment(self, journal: Path | None = None) -> Any:
        return sync.Deployment(
            self.source, self.runtime, self.root / "backups", HOST, journal
        )

    def deploy(self, expected: dict[str, str] | None = None) -> str:
        revision: str = sync.deploy(self.deployment(), self.previous, expected)
        return revision

    def cli(self, *argv: str) -> Any:
        return patch.object(
            sync.sys,
            "argv",
            [
                "sync",
                "--source",
                str(self.source),
                "--state",
                str(self.state),
                "--host",
                HOST,
                *argv,
            ],
        )

    def home(self) -> Any:
        return patch.object(sync.Path, "home", return_value=self.root)

    def linux(self) -> Any:
        return patch.object(sync.sys, "platform", "linux")


class DeploymentTests(Fixture):
    def test_rename_removes_unchanged_retired_file_and_backs_up_privately(
        self,
    ) -> None:
        self.rename()
        self.deploy()
        assert not (self.runtime / "agent/skills/workflow-templates").exists()
        assert (
            self.runtime / "agent/skills/omp-dyna-workflows/SKILL.md"
        ).read_bytes() == b"old workflow"
        backups = list(
            (self.root / "backups").glob("*/agent/skills/workflow-templates/SKILL.md")
        )
        assert len(backups) == 1
        assert backups[0].read_bytes() == b"old workflow"
        assert backups[0].stat().st_mode & 0o777 == 0o600
        assert (self.root / "backups").stat().st_mode & 0o777 == 0o700

    def test_locally_modified_retirement_blocks_before_any_runtime_change(
        self,
    ) -> None:
        self.rename()
        retired = self.runtime / "agent/skills/workflow-templates/SKILL.md"
        retired.write_bytes(b"local changes")
        with pytest.raises(
            RuntimeError, match="Locally modified retired file preserved"
        ):
            self.deploy()
        assert retired.read_bytes() == b"local changes"
        assert (self.runtime / "agent/config.yml").read_bytes() == b"old config"
        assert not (self.runtime / "agent/skills/omp-dyna-workflows").exists()

    def test_auth_sessions_and_untracked_files_survive(self) -> None:
        private = [
            "agent/auth.json",
            "agent/sessions/history.jsonl",
            "agent/skills/local/SKILL.md",
            ".private",
        ]
        for name in private:
            path = self.runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private fixture")
        self.rename()
        self.deploy()
        for name in private:
            assert (self.runtime / name).read_bytes() == b"private fixture"
        assert not (self.runtime / ".git").exists()

    def test_runtime_symlink_cannot_escape_into_another_directory(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        target = self.runtime / "agent/config.yml"
        target.unlink()
        target.symlink_to(outside / "config.yml")
        with pytest.raises(RuntimeError, match="Refusing runtime symlink"):
            self.deploy()
        assert not (outside / "config.yml").exists()

    def test_runtime_directory_at_tracked_path_is_refused(self) -> None:
        config = self.runtime / "agent/config.yml"
        config.unlink()
        config.mkdir()
        with pytest.raises(RuntimeError, match="Runtime destination is not a file"):
            self.deploy()
        assert config.is_dir()

    def test_blocked_runtime_ancestors_fail_before_backups_or_writes(self) -> None:
        self.rename()
        self.write("blocked/deeper/nested/file", b"new")
        self.commit()
        blocker = self.runtime / "blocked"
        blocker.write_bytes(b"keep")
        journal = self.root / "pending.json"
        deployment = self.deployment(journal)
        with pytest.raises(RuntimeError, match="Runtime ancestor is not a directory"):
            sync.deploy(deployment, self.previous)
        blocker.unlink()
        blocker.symlink_to(self.root / "missing")
        with pytest.raises(RuntimeError, match="Refusing runtime symlink"):
            sync.deploy(deployment, self.previous)
        assert not journal.exists()
        assert not deployment.backups.exists()
        assert (self.runtime / CONFIG).read_bytes() == b"old config"
        assert (self.runtime / "agent/skills/workflow-templates/SKILL.md").exists()

    def test_symlink_in_source_is_unsupported(self) -> None:
        (self.source / "link").symlink_to("agent/config.yml")
        self.commit()
        with pytest.raises(RuntimeError, match="Unsupported tracked file: link"):
            self.deploy()
        assert not (self.runtime / "link").exists()

    def test_unsupported_entries_only_block_their_own_host(self) -> None:
        other = self.source / "hosts/other-host"
        other.mkdir(parents=True)
        (other / "link").symlink_to("missing")
        self.write(f"hosts/{HOST}/{CONFIG}", b"host config")
        self.commit()

        self.deploy()
        assert (self.runtime / CONFIG).read_bytes() == b"host config"
        with pytest.raises(
            RuntimeError, match="Unsupported tracked file: hosts/other-host/link"
        ):
            sync.tracked(self.source, self.head(), "other-host")

    def test_modified_current_file_is_preserved_before_other_changes(self) -> None:
        self.rename()
        config = self.runtime / "agent/config.yml"
        config.write_bytes(b"UI edit")
        with pytest.raises(
            RuntimeError, match="Locally modified tracked file preserved"
        ):
            self.deploy()
        assert config.read_bytes() == b"UI edit"
        assert (self.runtime / "agent/skills/workflow-templates/SKILL.md").exists()

    def test_no_change_creates_no_backups_and_preserves_expected_overlay(
        self,
    ) -> None:
        config = self.runtime / "agent/config.yml"
        config.write_bytes(b"managed overlay")
        self.deploy(sync.runtime_hashes(self.deployment(), self.head()))
        assert config.read_bytes() == b"managed overlay"
        assert not (self.root / "backups").exists()

    def test_missing_and_unavailable_revisions_are_explicit(self) -> None:
        state = self.root / "deployment.json"
        state.write_text(json.dumps({"revision": "0" * 40}))
        with pytest.raises(RuntimeError, match="revision is unavailable"):
            sync.load_state(self.source, state)
        state.unlink()
        assert sync.load_state(self.source, state) == {
            "revision": None,
            "installed_revision": self.previous,
        }


class HostOverlayTests(Fixture):
    def publish_overlay(self) -> None:
        self.write(f"hosts/{HOST}/{CONFIG}", b"host configuration")
        self.write(f"hosts/{HOST}/{PROJECTS_RULE}", b"host rule")
        self.write("hosts/mac-cf3/agent/rules/mac.md", b"other host rule")
        self.commit()

    def test_main_fast_forward_deploys_overlay_from_previous_branch_state(self) -> None:
        self.publish_main()

        self.git("switch", "-c", "previous-release")
        self.write("agent/AGENTS.md", b"previous host guidance")
        self.commit()
        previous = self.deploy()
        self.state.mkdir()
        state_file = self.state / "deployment.json"
        state_file.write_text(
            json.dumps({
                "revision": previous,
                "hashes": sync.runtime_hashes(self.deployment(), previous),
            })
        )

        self.git("switch", "-c", "publish-main", "main")
        self.publish_overlay()
        revision = self.head()
        self.git("push", "origin", "HEAD:main")
        self.git("switch", "main")
        assert self.head() != revision
        with self.home(), self.linux(), self.cli():
            sync.main()

        assert self.head() == revision
        assert (self.runtime / CONFIG).read_bytes() == b"host configuration"
        assert (self.runtime / PROJECTS_RULE).read_bytes() == b"host rule"
        assert not (self.runtime / "agent/AGENTS.md").exists()
        assert not (self.runtime / "agent/rules/mac.md").exists()
        assert not (self.runtime / "hosts").exists()
        state = sync.load_state(self.source, state_file)
        assert state["revision"] == revision
        assert state["host"] == HOST
        assert state["hashes"][CONFIG] == sync.digest(b"host configuration")
        assert state["hashes"][PROJECTS_RULE] == sync.digest(b"host rule")
        assert all(not name.startswith("hosts/") for name in state["hashes"])
        (backup,) = (self.state / "backups").glob(f"*/{CONFIG}")
        assert backup.read_bytes() == b"old config"
        assert backup.stat().st_mode & 0o777 == 0o600

    def test_changing_hosts_reconciles_the_previous_overlay_during_recovery(
        self,
    ) -> None:
        self.publish_main()
        self.publish_overlay()
        self.git("push", "origin", "main")
        self.git("reset", "--hard", self.previous)
        state_file = self.state / "deployment.json"
        pending_file = self.state / "pending.json"
        with self.home(), self.linux(), self.cli():
            sync.main()
        assert (self.runtime / PROJECTS_RULE).exists()
        with self.home(), self.linux(), self.cli("--host", "mac-cf3"):
            with (
                patch.object(sync, "back_up", side_effect=OSError("interrupted")),
                pytest.raises(OSError, match="interrupted"),
            ):
                sync.main()
            pending = sync.load_pending(self.source, pending_file, "mac-cf3")
            assert pending["host"] == "mac-cf3"
            assert pending["previous_host"] == HOST
            sync.main()
        assert not pending_file.exists()
        assert not (self.runtime / PROJECTS_RULE).exists()
        assert (self.runtime / "agent/rules/mac.md").read_bytes() == b"other host rule"
        assert (self.runtime / CONFIG).read_bytes() == b"old config"
        assert sync.load_state(self.source, state_file)["host"] == "mac-cf3"

    def test_host_without_an_overlay_gets_only_base_files(self) -> None:
        self.publish_overlay()
        deployment = sync.Deployment(
            self.source, self.runtime, self.root / "backups", "other-host"
        )
        sync.deploy(deployment, self.previous)
        assert not (self.runtime / "hosts").exists()
        assert not (self.runtime / PROJECTS_RULE).exists()
        assert (self.runtime / CONFIG).read_bytes() == b"old config"

    def remove_overlay(self) -> None:
        self.git("rm", "-r", f"hosts/{HOST}")
        self.commit()

    def test_removing_overlay_restores_base_and_retires_overlay_only_file(self) -> None:
        self.publish_overlay()
        self.previous = self.deploy()
        hashes = sync.runtime_hashes(self.deployment(), self.previous)
        self.remove_overlay()
        self.deploy(hashes)
        assert (self.runtime / CONFIG).read_bytes() == b"old config"
        assert not (self.runtime / PROJECTS_RULE).exists()
        (backup,) = (self.root / "backups").glob(f"*/{PROJECTS_RULE}")
        assert backup.read_bytes() == b"host rule"
        assert backup.stat().st_mode & 0o777 == 0o600
        assert PROJECTS_RULE not in sync.runtime_hashes(self.deployment(), self.head())

    def test_overlay_uses_hashes_to_protect_updates_and_retirement(self) -> None:
        self.publish_overlay()
        self.previous = self.deploy()
        hashes = sync.runtime_hashes(self.deployment(), self.previous)
        config = self.runtime / CONFIG
        config.write_bytes(b"local config")
        self.remove_overlay()
        with pytest.raises(
            RuntimeError, match="Locally modified tracked file preserved"
        ):
            self.deploy(hashes)
        assert config.read_bytes() == b"local config"

        config.write_bytes(b"host configuration")
        rule = self.runtime / PROJECTS_RULE
        rule.write_bytes(b"local rule")
        with pytest.raises(
            RuntimeError, match="Locally modified retired file preserved"
        ):
            self.deploy(hashes)
        assert rule.read_bytes() == b"local rule"
        assert config.read_bytes() == b"host configuration"

    def test_rejects_overlay_file_conflicting_with_base_directory(self) -> None:
        self.write(f"hosts/{HOST}/agent", b"file collides with base folder")
        self.commit()
        with pytest.raises(
            RuntimeError, match="Host overlay conflicts with a tracked directory"
        ):
            self.deploy()
        assert (self.runtime / CONFIG).read_bytes() == b"old config"

    def test_rejects_overlay_destinations_in_hosts_namespace(self) -> None:
        self.write(f"hosts/{HOST}/hosts/extra", b"invalid destination")
        self.commit()
        with pytest.raises(RuntimeError, match="Host overlay targets reserved path"):
            self.deploy()
        assert not (self.runtime / "hosts").exists()


class CommandTests(Fixture):
    def test_agent_rails_preflight_blocks_sync_until_both_files_exist(self) -> None:
        self.publish_main()
        self.rename()
        config = b'extensions: ["~/Projects/tools/agent-rails"]\n'
        self.write(CONFIG, config)
        self.commit()
        self.git("push", "origin", "main")
        self.git("reset", "--hard", self.previous)
        checkout = self.root / "Projects/tools/agent-rails"
        adapter = checkout / "src/adapters/omp/index.ts"
        zod = checkout / "node_modules/zod/package.json"

        with self.home(), self.linux(), self.cli():
            with pytest.raises(RuntimeError, match="Agent Rails install required"):
                sync.main()
            adapter.parent.mkdir(parents=True)
            adapter.touch()
            with pytest.raises(
                RuntimeError, match="missing node_modules/zod/package.json"
            ):
                sync.main()
            assert (self.runtime / CONFIG).read_bytes() == b"old config"
            assert (self.runtime / "agent/skills/workflow-templates/SKILL.md").is_file()
            assert not (self.state / "pending.json").exists()
            assert not (self.state / "backups").exists()
            zod.parent.mkdir(parents=True)
            zod.touch()
            sync.main()

        assert (self.runtime / CONFIG).read_bytes() == config

    def test_agent_rails_preflight_reads_only_the_selected_extensions(self) -> None:
        self.write(CONFIG, b"extensions:\n  - ~/Projects/tools/agent-rails\n")
        overlay = b"disabledExtensions:\n  - ~/Projects/tools/agent-rails\n"
        self.write(f"hosts/{HOST}/{CONFIG}", overlay)
        self.commit()
        self.publish_main()
        self.git("reset", "--hard", self.previous)

        with self.home(), self.linux(), self.cli():
            sync.main()

        assert (self.runtime / CONFIG).read_bytes() == overlay

    def test_failed_overlay_records_hashes_and_retry_succeeds(self) -> None:
        self.rename()
        self.publish_main()
        self.state.mkdir()
        state_file = self.state / "deployment.json"
        sync.save_state(state_file, self.previous, {}, HOST)
        config = self.runtime / "agent/config.yml"
        failure = self.root / "overlay-fails"
        failure.touch()
        self.tool(
            ".local/bin/agent-introspection",
            f"printf 'managed overlay' > {shlex.quote(str(config))}\n"
            f"if [ -e {shlex.quote(str(failure))} ]; then exit 1; fi",
        )
        with self.home(), self.linux(), self.cli():
            with pytest.raises(subprocess.CalledProcessError):
                sync.main()
            recorded = sync.load_state(self.source, state_file)
            assert recorded["revision"] == self.previous
            assert recorded["hashes"]["agent/config.yml"] == sync.digest(
                b"managed overlay"
            )
            failure.unlink()
            sync.main()
        completed = sync.load_state(self.source, state_file)
        assert completed["revision"] == self.head()
        assert "installed_revision" not in completed
        assert state_file.stat().st_mode & 0o777 == 0o600
        assert config.read_bytes() == b"managed overlay"

    def test_failed_first_bun_install_keeps_revision_null(self) -> None:
        self.publish_main()
        self.rename()
        self.git("push", "origin", "main")
        self.git("reset", "--hard", self.previous)
        state_file = self.state / "deployment.json"
        self.bun(install="exit 1")
        with self.home(), self.linux(), self.cli():
            with pytest.raises(subprocess.CalledProcessError):
                sync.main()
            failed = sync.load_state(self.source, state_file)
            assert failed["revision"] is None
            assert failed["host"] == HOST
            assert failed["hashes"][CONFIG] == sync.digest(b"new config")
            self.bun()
            sync.main()
        assert sync.load_state(self.source, state_file)["revision"] == self.head()

    def test_rollout_check_rejects_incomplete_post_install_at_current_sha(self) -> None:
        runner = Runner(
            deployment_state=json.dumps({
                "revision": CURRENT,
                "installed_revision": CURRENT,
                "host": HOST,
            })
        )
        rollout, code = execute(runner, check=True)
        assert code == 1
        assert row(rollout, "ci-host", "omp")[2:] == [
            CURRENT,
            CURRENT,
            "complete",
            "failed",
        ]

    def test_local_only_commits_are_refused_after_fast_forward_only_pull(self) -> None:
        self.publish_main()
        self.rename()
        with (
            self.home(),
            self.linux(),
            self.cli(),
            pytest.raises(RuntimeError, match="Source HEAD does not match origin/main"),
        ):
            sync.main()
        assert self.head() != self.git("rev-parse", "origin/main").decode().strip()
        assert (self.runtime / CONFIG).read_bytes() == b"old config"
        assert not (self.state / "pending.json").exists()
        assert not (self.state / "backups").exists()

    def test_lock_prevents_overlapping_sync_before_source_or_runtime_mutation(
        self,
    ) -> None:
        self.state.mkdir(mode=0o700)
        with (
            (self.state / "sync.lock").open("a") as held,
            self.home(),
            self.linux(),
            self.cli("--runtime", str(self.runtime)),
        ):
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(RuntimeError, match="Another configuration sync"):
                sync.main()
        assert (self.runtime / "agent/config.yml").read_bytes() == b"old config"
        assert not (self.state / "deployment.json").exists()

    def test_source_must_be_a_clean_main_checkout(self) -> None:
        self.git("switch", "-c", "other")
        with self.home(), self.linux(), self.cli():
            with pytest.raises(RuntimeError, match="Source must be on main"):
                sync.main()
            self.git("switch", "main")
            self.write("agent/config.yml", b"uncommitted")
            with pytest.raises(RuntimeError, match="Source checkout must be clean"):
                sync.main()
        assert not (self.state / "deployment.json").exists()

    def test_wrong_bun_version_is_refused(self) -> None:
        self.tool(
            f".local/share/mise/installs/bun/{sync.BUN_VERSION}/bin/bun", "echo 0.0.0"
        )
        with (
            self.home(),
            pytest.raises(RuntimeError, match=f"Install Bun {sync.BUN_VERSION}"),
        ):
            sync.dependencies()

    def test_entry_point_hides_operating_system_error_details(self) -> None:
        self.state.write_text("private fixture")
        errors = StringIO()
        with self.home(), self.linux(), self.cli(), redirect_stderr(errors):
            assert sync.run() == 1
        assert errors.getvalue() == sync.SYNC_FAILED + "\n"
        assert self.state.read_text() == "private fixture"


class RecoveryTests(Fixture):
    def interrupted_deployment(self) -> Path:
        self.rename()
        self.write(f"hosts/{HOST}/{CONFIG}", b"new host config")
        self.commit()
        journal = self.root / "pending.json"
        original_replace = Path.replace
        interrupted = False

        def interrupt_after_write(path: Path, target: Path) -> Path:
            nonlocal interrupted
            result = original_replace(path, target)
            if target == self.runtime / CONFIG:
                interrupted = True
                raise OSError("injected interruption")
            return result

        with (
            patch.object(sync.Path, "replace", interrupt_after_write),
            pytest.raises(OSError, match="injected interruption"),
        ):
            sync.deploy(self.deployment(journal), self.previous)
        assert interrupted
        assert journal.stat().st_mode & 0o777 == 0o600
        return journal

    def test_partial_deployment_recovers_only_known_old_or_new_bytes(self) -> None:
        journal = self.interrupted_deployment()
        private = self.runtime / "auth.json"
        private.write_bytes(b"private fixture")
        pending = sync.load_pending(self.source, journal, HOST)
        revision = sync.deploy(
            self.deployment(journal),
            pending["previous_revision"],
            pending["hashes"],
            recovering=True,
        )
        assert revision == pending["revision"]
        assert (self.runtime / CONFIG).read_bytes() == b"new host config"
        assert not (self.runtime / "agent/skills/workflow-templates/SKILL.md").exists()
        assert private.read_bytes() == b"private fixture"

    def test_partial_deployment_refuses_third_hash_and_moved_head(self) -> None:
        journal = self.interrupted_deployment()
        with pytest.raises(RuntimeError, match="differs from the selected host"):
            sync.load_pending(self.source, journal, "other-host")
        pending = sync.load_pending(self.source, journal, HOST)
        config = self.runtime / "agent/config.yml"
        config.write_bytes(b"third unknown edit")
        with pytest.raises(
            RuntimeError, match="Locally modified tracked file preserved"
        ):
            sync.deploy(
                self.deployment(journal),
                pending["previous_revision"],
                pending["hashes"],
                recovering=True,
            )
        assert config.read_bytes() == b"third unknown edit"
        self.write("extra", b"new source")
        self.commit()
        with pytest.raises(RuntimeError, match="differs from source HEAD"):
            sync.load_pending(self.source, journal, HOST)

    def test_absent_state_persists_old_baseline_before_pull_then_completes(
        self,
    ) -> None:
        state_file = self.state / "deployment.json"
        original_run = subprocess.run

        def managed_run(command: list[str], *args: Any, **kwargs: Any) -> Any:
            if command[0] == "git" and "pull" in command:
                assert command[-4:] == ["pull", "--ff-only", "origin", "main"]
                baseline = json.loads(state_file.read_text())
                assert baseline == {
                    "revision": None,
                    "installed_revision": self.previous,
                    "hashes": {},
                    "host": HOST,
                }
                self.rename()
                self.git("update-ref", "refs/remotes/origin/main", self.head())
                return subprocess.CompletedProcess(command, 0)
            return original_run(command, *args, **kwargs)

        with (
            self.home(),
            self.linux(),
            self.cli(),
            patch.object(sync.subprocess, "run", side_effect=managed_run),
        ):
            assert sync.run() == 0
        completed = sync.load_state(self.source, state_file)
        assert completed["revision"] == self.head()
        assert completed["hashes"] == sync.runtime_hashes(
            self.deployment(), self.head()
        )
        assert not (self.state / "pending.json").exists()

    def test_main_recovers_pending_target_before_any_pull(self) -> None:
        journal = self.interrupted_deployment()
        self.state.mkdir()
        journal.replace(self.state / "pending.json")
        original_run = subprocess.run
        original_fsync = sync.fsync_directory
        synced: set[Path] = set()

        def managed_run(command: list[str], *args: Any, **kwargs: Any) -> Any:
            if command[0] == "git" and "pull" in command:
                pytest.fail(
                    "Recovery must not pull before completing its pinned target"
                )
            return original_run(command, *args, **kwargs)

        def record_fsync(path: Path) -> None:
            original_fsync(path)
            if path.is_relative_to(self.runtime):
                assert (self.state / "pending.json").exists()
                assert not (self.state / "deployment.json").exists()
                synced.add(path)

        with (
            self.home(),
            self.linux(),
            self.cli(),
            patch.object(sync.subprocess, "run", side_effect=managed_run),
            patch.object(sync, "fsync_directory", side_effect=record_fsync),
        ):
            sync.main()
        assert synced == {
            self.runtime,
            self.runtime / "agent",
            self.runtime / "agent/skills",
            self.runtime / "agent/skills/omp-dyna-workflows",
        }
        assert not (self.state / "pending.json").exists()
        completed = sync.load_state(self.source, self.state / "deployment.json")
        assert completed["revision"] == self.head()
        assert completed["hashes"] == sync.runtime_hashes(
            self.deployment(), self.head()
        )
