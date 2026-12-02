from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest
from test_git_fixture import isolate_git

from guardrails.commands.structure_naming import layout
from guardrails.foundation.findings import Finding
from guardrails.host.process import run_text
from guardrails.subcommand import dispatch

pytestmark = pytest.mark.seam


class NamingScopeCase(unittest.TestCase):
    def setUp(self) -> None:
        isolate_git(self)
        scratch = tempfile.TemporaryDirectory(prefix="omp-naming-scope-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.environment = dict(
            os.environ,
            HOME=str(self.root),
            XDG_CONFIG_HOME=str(self.root / "config"),
            XDG_CACHE_HOME=str(self.root / "cache"),
            XDG_DATA_HOME=str(self.root / "data"),
        )
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "scope@example.invalid")
        self.git("config", "user.name", "Scope outcomes")
        self.repo_config: dict[str, Any] = {
            "checkers": {
                "layout": {"root_directories": ["catalogue"], "root_files": []}
            },
            "structure": {"owners": {"patterns": {"**": "catalogue"}}},
        }
        self.write("legacyUtils/misc.py")
        self.write("catalogue/reader.py")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args: str) -> str:
        return run_text(
            ["git", "-C", str(self.repo), *args],
            env=self.environment,
            timeout=30,
            check=True,
        ).stdout

    def write(self, path: str, content: str = "VALUE = 1\n") -> None:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def findings(self, *args: str) -> list[Finding]:
        return dispatch.run_modules(
            dispatch.module_names("path-check", self.repo_config),
            self.repo,
            self.repo_config,
            list(args),
        )


class ChangedPathScopeTests(NamingScopeCase):
    """Edit, staged and PR events judge only introduced names and paths."""

    def test_editing_existing_bad_name_does_not_rejudge_names_or_structure(
        self,
    ) -> None:
        self.write("legacyUtils/misc.py", "VALUE = 2\n")
        assert self.findings("--event", "edit", "legacyUtils/misc.py") == []

    def test_new_file_in_legacy_folder_does_not_rejudge_parent(self) -> None:
        self.write("legacyUtils/reader.py")
        assert self.findings("--event", "edit", "legacyUtils/reader.py") == []

    def test_untracked_and_added_names_are_judged(self) -> None:
        self.write("catalogue/misc.py")
        for staged in (False, True):
            if staged:
                self.git("add", "catalogue/misc.py")
            with self.subTest(staged=staged):
                assert any(
                    f.rule_id == "NAME.conventions" and f.path == "catalogue/misc.py"
                    for f in self.findings("--event", "edit", "catalogue/misc.py")
                )

    def test_new_directory_segments_and_placement_are_judged(self) -> None:
        self.write("legacyUtils/misc/reader.py")
        self.write("scratch/reader.py")
        found = self.findings(
            "--event", "edit", "legacyUtils/misc/reader.py", "scratch/reader.py"
        )
        assert any(
            f.rule_id == "NAME.conventions" and "misc" in f.message for f in found
        )
        assert any(
            f.rule_id == "STRUCT.folder-placement" and f.path == "scratch/"
            for f in found
        )
        assert not any("legacyUtils" in f.message for f in found)

    def test_staged_scope_excludes_modified_and_unstaged_paths(self) -> None:
        self.write("legacyUtils/misc.py", "VALUE = 2\n")
        self.git("add", "legacyUtils/misc.py")
        self.write("catalogue/misc.py")
        assert self.findings("--event", "staged") == []
        self.git("add", "catalogue/misc.py")
        assert any(
            f.rule_id == "NAME.conventions" for f in self.findings("--event", "staged")
        )

    def test_staged_rename_checks_destination_only(self) -> None:
        self.git("mv", "catalogue/reader.py", "catalogue/misc.py")
        found = self.findings("--event", "staged")
        assert any(
            f.rule_id == "NAME.conventions" and f.path == "catalogue/misc.py"
            for f in found
        )
        assert not any("legacyUtils" in f.path for f in found)

    def test_renamed_directory_is_new_even_with_unchanged_file_name(self) -> None:
        self.git("mv", "legacyUtils", "misc")
        found = self.findings("--event", "staged")
        assert any(f.rule_id == "NAME.conventions" for f in found)
        assert any(
            f.rule_id == "STRUCT.folder-placement" and f.path == "misc/" for f in found
        )

    def test_pr_scope_uses_committed_head_not_dirty_checkout(self) -> None:
        self.write("catalogue/misc.py")
        self.commit()
        head = self.git("rev-parse", "HEAD").strip()
        (self.repo / "catalogue/misc.py").unlink()
        self.write("scratch/misc.py")
        found = self.findings("--base", self.base, "--head", head)
        assert any(
            f.rule_id == "NAME.conventions" and f.path == "catalogue/misc.py"
            for f in found
        )
        assert not any("scratch" in f.path or "legacyUtils" in f.path for f in found)

    def test_pr_merge_base_keeps_changes_already_on_target_out_of_scope(self) -> None:
        self.git("checkout", "-qb", "feature")
        self.write("catalogue/reader.py", "VALUE = 2\n")
        self.commit()
        head = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "main")
        self.write("catalogue/misc.py")
        self.commit()
        target = self.git("rev-parse", "HEAD").strip()
        assert self.findings("--base", target, "--head", head) == []

    def test_full_scan_remains_explicit_and_no_paths_default(self) -> None:
        for arguments in ([], ["--all"]):
            found = self.findings(*arguments)
            assert any(
                f.rule_id == "NAME.conventions" and "legacyUtils" in f.path
                for f in found
            )
            assert any(f.rule_id == "STRUCT.folder-placement" for f in found)

    def test_structure_range_ignores_existing_folder_debt(self) -> None:
        self.write("legacyUtils/reader.py")
        self.commit()
        head = self.git("rev-parse", "HEAD").strip()
        assert (
            layout.run(
                self.repo, self.repo_config, ["--base", self.base, "--head", head]
            )
            == []
        )


class StructureScopeTests(NamingScopeCase):
    """Structure, instance and rename checks keep legacy content out of scope."""

    def test_staged_structure_reads_index_contents_not_worktree_contents(self) -> None:
        self.repo_config["checkers"]["layout"]["forbidden_imports"] = [
            {"root": "catalogue", "modules": ["requests"]},
        ]
        self.write("catalogue/network.py", "import requests\n")
        self.git("add", "catalogue/network.py")
        self.write("catalogue/network.py")
        found = self.findings("--event", "staged")
        assert any(
            f.rule_id == "STRUCT.dependency-direction"
            and f.path == "catalogue/network.py"
            for f in found
        )

    def test_new_instance_requires_marker_but_existing_instance_is_not_rejudged(
        self,
    ) -> None:
        self.repo_config["checkers"]["layout"]["instances"] = [
            {"root": "catalogue", "depth": 1, "marker": "manifest.json"},
        ]
        self.write("catalogue/archive/reader.py")
        self.commit()
        self.write("catalogue/archive/writer.py")
        assert self.findings("--event", "edit", "catalogue/archive/writer.py") == []
        self.write("catalogue/shipping/reader.py")
        found = self.findings("--event", "edit", "catalogue/shipping/reader.py")
        assert any(
            f.rule_id == "STRUCT.folder-placement" and f.path == "catalogue/shipping/"
            for f in found
        )
        self.write("catalogue/shipping/manifest.json", "{}\n")
        assert self.findings("--event", "edit", "catalogue/shipping/reader.py") == []

    def test_naming_command_shares_event_and_full_scan_scope(self) -> None:
        self.write("legacyUtils/misc.py", "VALUE = 2\n")
        modules = dispatch.module_names("naming", self.repo_config)
        assert (
            dispatch.run_modules(
                modules,
                self.repo,
                self.repo_config,
                ["--event", "edit", "legacyUtils/misc.py"],
            )
            == []
        )
        self.write("catalogue/misc.py")
        self.git("add", "catalogue/misc.py")
        found = dispatch.run_modules(
            modules, self.repo, self.repo_config, ["--event", "staged"]
        )
        assert any(
            f.path == "catalogue/misc.py" and f.rule_id == "NAME.conventions"
            for f in found
        )
        assert not any("legacyUtils" in f.path for f in found)
        found = dispatch.run_modules(modules, self.repo, self.repo_config, ["--all"])
        assert any(
            "legacyUtils" in f.path and f.rule_id == "NAME.conventions" for f in found
        )

    def test_edit_rename_judges_new_name(self) -> None:
        self.git("mv", "catalogue/reader.py", "catalogue/misc.py")
        found = self.findings("--event", "edit", "catalogue/misc.py")
        assert any(
            f.rule_id == "NAME.conventions" and f.path == "catalogue/misc.py"
            for f in found
        )

    def test_pr_rename_judges_new_name(self) -> None:
        self.git("mv", "catalogue/reader.py", "catalogue/misc.py")
        self.commit()
        head = self.git("rev-parse", "HEAD").strip()
        found = self.findings("--base", self.base, "--head", head)
        assert any(
            f.rule_id == "NAME.conventions" and f.path == "catalogue/misc.py"
            for f in found
        )

    def test_staged_addition_in_legacy_folder_does_not_rejudge_parent(self) -> None:
        self.write("legacyUtils/reader.py")
        self.git("add", "legacyUtils/reader.py")
        assert self.findings("--event", "staged") == []

    def test_pr_content_only_edit_does_not_rejudge_legacy_file(self) -> None:
        self.write("legacyUtils/misc.py", "VALUE = 2\n")
        self.commit()
        head = self.git("rev-parse", "HEAD").strip()
        assert self.findings("--base", self.base, "--head", head) == []
