from __future__ import annotations

import unittest

from gate.python_quality import placeholder

from .support import git_repository_from_fixture, python_quality, run_cli

MESSAGE = "has a placeholder body; implement it or delete the function"


class PlaceholderTest(unittest.TestCase):
    def check(self, scenario: str, *options: str) -> tuple[int, str, str]:
        proofs = python_quality('maintained_roots = ["src", "tests"]')
        repo_root = git_repository_from_fixture(self,  "placeholder", scenario, proofs)
        return run_cli(placeholder.main, ["--repo-root", str(repo_root), *options])

    def test_real_bodies_generic_protocol_abstract_and_overload_stubs_pass(self) -> None:
        exit_code, stdout, stderr = self.check("compliant")
        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual((stdout, stderr), ("", ""))

    def test_pass_ellipsis_and_not_implemented_bodies_are_reported(self) -> None:
        exit_code, stdout, _ = self.check("violating", "--exclude", "tests/*")
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            stdout.splitlines(),
            [
                f"src/app/billing.py:1: CODE.no-placeholder-bodies charge {MESSAGE}",
                f"src/app/billing.py:5: CODE.no-placeholder-bodies refund {MESSAGE}",
                f"src/app/billing.py:9: CODE.no-placeholder-bodies settle {MESSAGE}",
                f"src/app/billing.py:14: CODE.no-placeholder-bodies render {MESSAGE}",
                f"src/app/billing.py:18: CODE.no-placeholder-bodies void {MESSAGE}",
            ],
        )

    def test_a_placeholder_under_a_path_without_an_exclude_glob_is_reported(self) -> None:
        exit_code, stdout, _ = self.check("violating", "tests")
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            stdout.splitlines(), [f"tests/support/fakes.py:1: CODE.no-placeholder-bodies fake_charge {MESSAGE}"]
        )

    def test_an_exclude_glob_exempts_test_support_paths(self) -> None:
        exit_code, stdout, _ = self.check("violating", "--exclude", "tests/*", "tests")
        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(stdout, "")


if __name__ == "__main__":
    unittest.main()
