from __future__ import annotations

import unittest

from gate.python_quality import scalability
from gate.python_quality.settings import ScalabilitySettings

from .support import catalogue_contract, git_repository_from_fixture, python_quality, run_cli

ROOTS = 'maintained_roots = ["src"]'


class ScalabilityTest(unittest.TestCase):
    def check(self, scenario: str, *paths: str, proofs: str = python_quality(ROOTS)) -> tuple[int, str, str]:
        repo_root = git_repository_from_fixture(self, "scalability", scenario, proofs)
        return run_cli(scalability.main, ["--repo-root", str(repo_root), *paths])

    def test_loops_and_comprehensions_within_the_depth_limit_pass(self) -> None:
        exit_code, stdout, _ = self.check("compliant")
        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout, "Python scalability quality check passed.\n")

    def test_loops_and_comprehensions_nested_past_the_depth_limit_are_reported(self) -> None:
        exit_code, stdout, _ = self.check("PYS250")
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            stdout.splitlines(),
            [
                "Python scalability quality check failed:",
                "src/app/grid.py:5: PYS250 nested loop depth 3 exceeds 2 in cell_total",
                "src/app/grid.py:11: PYS250 nested loop depth 3 exceeds 2 in flattened",
            ],
        )

    def test_a_raised_depth_limit_accepts_deeper_nesting(self) -> None:
        proofs = python_quality(ROOTS, scalability=["max_loop_depth = 3"])
        exit_code, stdout, _ = self.check("PYS250", proofs=proofs)
        self.assertEqual(exit_code, 0, stdout)

    def test_an_unparsable_file_fails_closed(self) -> None:
        exit_code, stdout, _ = self.check("PYS000")
        self.assertEqual(exit_code, 1)
        lines = stdout.splitlines()
        self.assertEqual(lines[0], "Python scalability quality check failed:")
        self.assertEqual(len(lines), 2, stdout)
        self.assertTrue(lines[1].startswith("src/app/broken.py:2: PYS000 could not parse Python file:"), lines[1])

    def test_path_arguments_outside_the_violation_skip_it(self) -> None:
        exit_code, stdout, _ = self.check("PYS250", "src/other")
        self.assertEqual(exit_code, 0, stdout)

    def test_default_depth_matches_the_catalogue_contract(self) -> None:
        self.assertEqual(ScalabilitySettings().max_loop_depth, catalogue_contract("PYS250")["max_loop_depth"])


if __name__ == "__main__":
    unittest.main()
