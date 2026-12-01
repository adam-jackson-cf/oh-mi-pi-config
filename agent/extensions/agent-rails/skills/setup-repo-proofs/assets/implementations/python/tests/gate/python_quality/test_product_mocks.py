from __future__ import annotations

import unittest

from gate.python_quality import product_mocks

from .support import git_repository_from_fixture, python_quality, run_cli

RULE = "CODE.no-product-mocks"
MESSAGE = "; move the substitute to test support code"


class ProductMocksTest(unittest.TestCase):
    def check(self, scenario: str, *options: str) -> tuple[int, str, str]:
        proofs = python_quality('maintained_roots = ["src", "tests"]')
        repo_root = git_repository_from_fixture(self,  "product_mocks", scenario, proofs)
        return run_cli(product_mocks.main, ["--repo-root", str(repo_root), *options])

    def test_product_code_without_mock_libraries_passes(self) -> None:
        exit_code, stdout, _ = self.check("compliant")
        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(stdout, "")

    def test_each_mock_library_import_in_product_code_is_reported(self) -> None:
        exit_code, stdout, _ = self.check("violating", "--exclude", "tests/*")
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            stdout.splitlines(),
            [
                f"src/app/billing.py:1: {RULE} product code imports the mock library mock{MESSAGE}",
                f"src/app/billing.py:2: {RULE} product code imports the mock library unittest.mock{MESSAGE}",
                f"src/app/billing.py:3: {RULE} product code imports the mock library unittest.mock{MESSAGE}",
                f"src/app/billing.py:4: {RULE} product code imports the mock library pytest_mock{MESSAGE}",
            ],
        )

    def test_a_mock_import_under_a_path_without_an_exclude_glob_is_reported(self) -> None:
        exit_code, stdout, _ = self.check("violating", "tests")
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            stdout.splitlines(),
            [f"tests/support/doubles.py:1: {RULE} product code imports the mock library unittest.mock{MESSAGE}"],
        )

    def test_an_exclude_glob_exempts_test_support_paths(self) -> None:
        exit_code, stdout, _ = self.check("violating", "--exclude", "tests/*", "tests")
        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(stdout, "")


if __name__ == "__main__":
    unittest.main()
