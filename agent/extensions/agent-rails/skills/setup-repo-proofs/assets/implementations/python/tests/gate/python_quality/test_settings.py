from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from gate.python_quality.settings import (
    CodeRulesSettings,
    FanoutLimits,
    PythonQualitySettings,
    ScalabilitySettings,
    ScopeSettings,
    load_settings,
)

from .support import python_quality, write_proofs


class SettingsTest(unittest.TestCase):
    def repository(self, proofs: str = "") -> Path:
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        repo_root = Path(workspace.name)
        if proofs:
            write_proofs(repo_root, proofs)
        return repo_root

    def test_a_missing_proofs_file_falls_back_to_the_defaults(self) -> None:
        settings = load_settings(self.repository())
        self.assertEqual(settings, PythonQualitySettings())
        self.assertEqual(settings.scope, ScopeSettings(maintained_roots=(), skill_roots=()))
        self.assertEqual(settings.code_rules.class_max_lines, 700)
        self.assertEqual(settings.scalability.max_loop_depth, 2)
        self.assertEqual(settings.fanout, FanoutLimits(10, 800, 3))

    def test_a_proofs_file_without_the_table_falls_back_to_the_defaults(self) -> None:
        settings = load_settings(self.repository("schema = 1\n"))
        self.assertEqual(settings, PythonQualitySettings())

    def test_every_configured_key_is_read_from_the_table(self) -> None:
        proofs = python_quality(
            'maintained_roots = ["src"]',
            'skill_roots = ["skills"]',
            code_rules=[
                "class_max_lines = 40",
                "class_max_instance_attributes = 4",
                'seam_subprocess_wrappers = { "src/run.py" = ["run_git"] }',
                'adapter_import_allowlist = ["src/adapters.py"]',
                'dynamic_import_roots = ["src"]',
                'contract_files = ["src/contracts.py"]',
            ],
            scalability=["max_loop_depth = 3"],
            fanout=["architectural_max = 6", "large_module_nloc = 400", "large_module_architectural_max = 2"],
        )
        expected = PythonQualitySettings(
            scope=ScopeSettings(maintained_roots=("src",), skill_roots=("skills",)),
            code_rules=CodeRulesSettings(
                class_max_lines=40,
                class_max_instance_attributes=4,
                seam_subprocess_wrappers={"src/run.py": frozenset({"run_git"})},
                adapter_import_allowlist=frozenset({"src/adapters.py"}),
                dynamic_import_roots=("src",),
                contract_files=frozenset({"src/contracts.py"}),
            ),
            scalability=ScalabilitySettings(max_loop_depth=3),
            fanout=FanoutLimits(architectural_max=6, large_module_nloc=400, large_module_architectural_max=2),
        )
        self.assertEqual(load_settings(self.repository(proofs)), expected)

    def test_a_value_of_the_wrong_type_is_reported_with_its_table_and_key(self) -> None:
        repo_root = self.repository(python_quality(scalability=['max_loop_depth = "deep"']))
        message = r"proofs\.toml \[python_quality\.scalability\] max_loop_depth must be a non-negative integer, got 'deep'"
        with self.assertRaisesRegex(SystemExit, message):
            load_settings(repo_root)

    def test_roots_that_are_not_an_array_of_strings_are_reported(self) -> None:
        repo_root = self.repository(python_quality('maintained_roots = "src"'))
        message = r"proofs\.toml \[python_quality\] maintained_roots must be an array of strings, got 'src'"
        with self.assertRaisesRegex(SystemExit, message):
            load_settings(repo_root)

    def test_a_skill_root_naming_the_whole_repository_is_rejected(self) -> None:
        for root in (".", "", "/"):
            with self.subTest(root=root):
                repo_root = self.repository(python_quality(f'skill_roots = ["{root}"]'))
                with self.assertRaisesRegex(SystemExit, r"skill_roots must name skill folders, never the repository root"):
                    load_settings(repo_root)

    def test_an_unknown_key_is_reported_with_the_allowed_keys(self) -> None:
        repo_root = self.repository(python_quality(code_rules=["class_max_line = 40"]))
        with self.assertRaisesRegex(SystemExit, r"\[python_quality\.code_rules\] has unknown keys: class_max_line;"):
            load_settings(repo_root)

    def test_an_unparsable_proofs_file_is_reported(self) -> None:
        repo_root = self.repository("[python_quality\n")
        with self.assertRaisesRegex(SystemExit, r"cannot read proofs\.toml: .+; fix the file"):
            load_settings(repo_root)


if __name__ == "__main__":
    unittest.main()
