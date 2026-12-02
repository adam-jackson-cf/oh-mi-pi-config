"""The test layout policy independent of Git's allowlist."""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

pytestmark = pytest.mark.fast

MODULE = Path(__file__).resolve().parents[1] / "scripts/check_paths.py"
spec = importlib.util.spec_from_file_location("check_paths", MODULE)
assert spec is not None
assert spec.loader is not None
check_paths = importlib.util.module_from_spec(spec)
sys.modules["check_paths"] = check_paths
spec.loader.exec_module(check_paths)


class LayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)

    def file(self, relative: str) -> None:
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def test_misplaced_tests_require_root_test_folder(self) -> None:
        for path in (
            "foo.test.ts",
            "src/test_feature.py",
            "tests/nested/foo.test.ts",
            "tests/nested/shared.harness.ts",
        ):
            with self.subTest(path=path):
                self.file(path)
                assert check_paths.layout_error(self.repo, path) == (
                    f"{path}: move test files directly under tests/"
                )

    def test_test_sources_require_test_names(self) -> None:
        for path, pattern in (
            ("tests/helper.py", "test_*.py"),
            ("tests/helper.ts", "*.test.ts (shared helpers: *.harness.ts)"),
        ):
            with self.subTest(path=path):
                self.file(path)
                assert check_paths.layout_error(self.repo, path) == (
                    f"{path}: rename test files to {pattern} and place directly under tests/"
                )

    def test_named_tests_fixtures_and_imported_skill_layouts_pass(self) -> None:
        paths = (
            "tests/test_feature.py",
            "tests/feature.test.ts",
            "tests/shared.harness.ts",
            "tests/fixture.json",
            "agent/extensions/agent-rails/skills/setup-repo-proofs/assets/python/tests/test_scope.py",
            "agent/extensions/agent-rails/skills/test-guidance/assets/main.test.ts",
        )
        for path in paths:
            self.file(path)
            assert check_paths.layout_error(self.repo, path) is None

    def test_deleted_path_skips_all_rules(self) -> None:
        assert check_paths.layout_error(self.repo, "misplaced.test.ts") is None
