from __future__ import annotations

import re
import unittest

from gate.python_quality import fanout

from .support import catalogue_contract, git_repository_from_fixture, python_quality, run_cli

FIX = "; move imports behind fewer modules or split the module"


class FanoutTest(unittest.TestCase):
    def check(self, scenario: str, *options: str, proofs: str = "") -> tuple[int, str, str]:
        repo_root = git_repository_from_fixture(self, "fanout", scenario, proofs)
        return run_cli(
            fanout.main,
            ["--repo-root", str(repo_root), "--source-root", "src", "--root-package", "shop", *options],
        )

    def test_a_module_within_the_fanout_limits_passes(self) -> None:
        exit_code, stdout, stderr = self.check("compliant")
        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(stdout, "[fanout] OK: 3 Python files checked\n")

    def test_a_module_over_the_architectural_import_limit_is_reported(self) -> None:
        exit_code, stdout, stderr = self.check("FANOUT.general")
        self.assertEqual(exit_code, 1)
        self.assertEqual(stdout, "")
        self.assertEqual(
            stderr.splitlines(),
            [
                "[fanout] Architectural fan-out limit exceeded:",
                "src/shop/hub.py:1: FANOUT.general: architectural imports 11 > 10"
                f" (attrs, click, httpx, jinja2, numpy, pandas, pydantic, requests, rich, sqlalchemy, yaml){FIX}",
            ],
        )

    def test_a_large_module_over_the_tighter_import_limit_is_reported(self) -> None:
        exit_code, _, stderr = self.check("FANOUT.large-module", "--large-module-nloc", "5")
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            stderr.splitlines(),
            [
                "[fanout] Architectural fan-out limit exceeded:",
                "src/shop/catalogue.py:1: FANOUT.large-module: large module 10 NLOC with architectural imports"
                f" 4 > 3 (httpx, pydantic, requests, shop.pricing){FIX}",
            ],
        )

    def test_limits_configured_in_proofs_toml_are_applied(self) -> None:
        proofs = python_quality(fanout=["large_module_nloc = 5"])
        exit_code, _, stderr = self.check("FANOUT.large-module", proofs=proofs)
        self.assertEqual(exit_code, 1)
        self.assertIn("src/shop/catalogue.py:1: FANOUT.large-module: large module 10 NLOC", stderr)

    def test_a_limit_flag_overrides_the_configured_limit(self) -> None:
        proofs = python_quality(fanout=["large_module_nloc = 5"])
        exit_code, _, stderr = self.check("FANOUT.large-module", "--large-module-nloc", "800", proofs=proofs)
        self.assertEqual(exit_code, 0, stderr)

    def test_a_small_module_with_the_same_imports_is_not_held_to_the_large_module_limit(self) -> None:
        exit_code, _, stderr = self.check("FANOUT.large-module")
        self.assertEqual(exit_code, 0, stderr)

    def test_a_missing_source_root_is_refused(self) -> None:
        repo_root = git_repository_from_fixture(self, "fanout", "compliant")
        with self.assertRaisesRegex(SystemExit, "source root does not exist: lib"):
            run_cli(fanout.main, ["--repo-root", str(repo_root), "--source-root", "lib", "--root-package", "shop"])

    def test_default_limits_match_the_catalogue_contract(self) -> None:
        repo_root = git_repository_from_fixture(self, "fanout", "FANOUT.general")
        _, _, stderr = run_cli(
            fanout.main, ["--repo-root", str(repo_root), "--source-root", "src", "--root-package", "shop"]
        )
        self.assertIn(f"> {catalogue_contract('FANOUT.general')['max_non_stdlib_dependencies']} (", stderr)

    def test_a_finding_names_the_line_it_reports(self) -> None:
        _, _, stderr = self.check("FANOUT.general")
        self.assertRegex(stderr, re.compile(r"src/shop/hub\.py:\d+: FANOUT\.general"))


if __name__ == "__main__":
    unittest.main()
