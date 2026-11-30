from __future__ import annotations

import unittest

from gate.python_quality import code_rules
from gate.python_quality.settings import CodeRulesSettings

from .support import catalogue_contract, git_repository_from_fixture, python_quality, run_cli


class CodeRulesTest(unittest.TestCase):
    def check(self, scenario: str, *rules: str) -> tuple[int, str, str]:
        proofs = python_quality('maintained_roots = ["src"]', code_rules=rules)
        repo_root = git_repository_from_fixture(self, "code_rules", scenario, proofs)
        return run_cli(code_rules.main, ["--repo-root", str(repo_root)])

    def assert_single_finding(self, scenario: str, expected_prefix: str, *rules: str) -> str:
        exit_code, stdout, stderr = self.check(scenario, *rules)
        self.assertEqual(exit_code, 1)
        self.assertEqual(stdout, "")
        lines = stderr.splitlines()
        self.assertEqual(lines[0], "[python-quality] violations:")
        self.assertEqual(len(lines), 2, stderr)
        self.assertTrue(lines[1].startswith(expected_prefix), lines[1])
        return lines[1]

    def test_configured_seams_adapters_and_contracts_pass_cleanly(self) -> None:
        exit_code, stdout, stderr = self.check(
            "compliant",
            'seam_subprocess_wrappers = { "src/app/runner.py" = ["run_git"] }',
            'dynamic_import_roots = ["src"]',
            'adapter_import_allowlist = ["src/app/adapters.py"]',
            'contract_files = ["src/app/contracts.py"]',
        )
        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(stdout, "[python-quality] OK: 5 maintained Python files checked\n")
        self.assertEqual(stderr, "")

    def test_a_class_over_the_line_limit_is_reported(self) -> None:
        self.assert_single_finding(
            "PYQ200", "src/app/ledger.py:1: PYQ200 class 'Ledger' has 12 lines > 11", "class_max_lines = 11"
        )

    def test_a_class_at_the_line_limit_is_not_reported(self) -> None:
        exit_code, _, stderr = self.check("PYQ200", "class_max_lines = 12")
        self.assertEqual(exit_code, 0, stderr)

    def test_a_class_over_the_instance_attribute_limit_is_reported(self) -> None:
        self.assert_single_finding(
            "PYQ203",
            "src/app/profile.py:1: PYQ203 class 'Profile' assigns 13 instance attributes > 12",
        )

    def test_a_subprocess_call_outside_its_approved_wrapper_is_reported(self) -> None:
        self.assert_single_finding(
            "PYQ220",
            "src/app/deploy.py:9: PYQ220 subprocess.run must be isolated in an approved seam wrapper",
            'seam_subprocess_wrappers = { "src/app/deploy.py" = ["run_make"] }',
        )

    def test_every_subprocess_call_is_reported_when_no_wrapper_is_approved(self) -> None:
        exit_code, _, stderr = self.check("PYQ220")
        self.assertEqual(exit_code, 1)
        self.assertIn("src/app/deploy.py:5: PYQ220", stderr)
        self.assertIn("src/app/deploy.py:9: PYQ220", stderr)

    def test_a_dynamic_import_outside_an_adapter_is_reported(self) -> None:
        self.assert_single_finding(
            "PYQ221",
            "src/app/plugins.py:5: PYQ221 dynamic importlib.import_module calls must stay in adapter modules",
            'dynamic_import_roots = ["src"]',
        )

    def test_a_dynamic_import_outside_the_dynamic_import_roots_is_not_reported(self) -> None:
        exit_code, _, stderr = self.check("PYQ221", 'dynamic_import_roots = ["lib"]')
        self.assertEqual(exit_code, 0, stderr)

    def test_a_bare_callable_contract_field_is_reported(self) -> None:
        self.assert_single_finding(
            "PYQ230",
            "src/app/contracts.py:7: PYQ230 contract dataclass fields must use named Callable aliases",
            'contract_files = ["src/app/contracts.py"]',
        )

    def test_an_any_contract_field_is_reported(self) -> None:
        self.assert_single_finding(
            "PYQ231",
            "src/app/contracts.py:7: PYQ231 contract dataclass fields must not use Any collaborator boundaries",
            'contract_files = ["src/app/contracts.py"]',
        )

    def test_contract_fields_outside_the_contract_files_are_not_reported(self) -> None:
        exit_code, _, stderr = self.check("PYQ231")
        self.assertEqual(exit_code, 0, stderr)

    def test_an_unparsable_file_fails_closed(self) -> None:
        finding = self.assert_single_finding("PYQ299", "src/app/broken.py:2: PYQ299 could not parse Python source:")
        self.assertTrue(finding.endswith("; fix the syntax error"), finding)

    def test_an_undecodable_file_fails_closed(self) -> None:
        self.assert_single_finding(
            "PYQ299-undecodable", "src/app/legacy.py:1: PYQ299 could not decode Python source:"
        )

    def test_path_arguments_limit_the_files_checked(self) -> None:
        proofs = python_quality('maintained_roots = ["src"]')
        repo_root = git_repository_from_fixture(self, "code_rules", "compliant", proofs)
        exit_code, stdout, _ = run_cli(code_rules.main, ["--repo-root", str(repo_root), "src/app/cart.py"])
        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "[python-quality] OK: 1 maintained Python files checked\n")

    def test_default_thresholds_match_the_catalogue_contract(self) -> None:
        defaults = CodeRulesSettings()
        self.assertEqual(defaults.class_max_lines, catalogue_contract("PYQ200")["max_lines"])
        self.assertEqual(defaults.class_max_instance_attributes, catalogue_contract("PYQ203")["max_attributes"])


if __name__ == "__main__":
    unittest.main()
