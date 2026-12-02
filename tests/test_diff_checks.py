"""Diff and coverage rules over in-memory file changes and local reports."""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import patch

import pytest
from test_agentrails_fixture import (
    exception as agentrails_exception,
)
from test_git_fixture import FixtureRepo as FixtureRepo

from guardrails.checker import affected, coverage, growth as growth_checker
from guardrails.commands.diff import (
    coverage_ratchet,
    golden_record,
    growth,
    identity_artefacts,
    timeout_increases,
)
from guardrails.commands.test_evidence import coverage_floor
from guardrails.context.changes import Change, LineChanges
from guardrails.context.config import packs
from guardrails.context.config.suite_files import is_test_file

pytestmark = pytest.mark.fast


FLOOR = "TEST.coverage-floor"
RATCHET = "TEST.coverage-ratchet"


def rules(findings: list[Any]) -> list[tuple[str, str]]:
    return sorted((finding.rule_id, finding.path) for finding in findings)


BASE_REPO_CONFIG: dict[str, Any] = {
    "tests": {
        "layout": {
            "support_dir": "tests/support",
            "fixtures_dir": "tests/fixtures",
            "test_file_patterns": ["test_*.py"],
        },
        "adapters": [
            {
                "name": "pytest",
                "tiers": {
                    "t1": {"location": "tests/unit", "selector": "fast"},
                    "t2": {"location": "tests/journeys", "selector": "journey"},
                    "t3": {"location": "tests/journeys", "selector": "scheduled"},
                },
            }
        ],
        "identity_artefacts": {"migrations/*.sql": "never edit an applied migration"},
    },
    "checkers": {
        "golden_record": {
            "globs": ["tests/fixtures/golden/*"],
            "change_record": "docs/golden-changes.md",
        },
        "identity_artefact_scope": {"non_production": ["docs/*"]},
    },
}


class Pack(NamedTuple):
    source: str
    body: str
    pragma: str
    floor: Callable[[str], dict[str, str]]
    exclusion: dict[str, str]
    checkers: dict[str, str]


PRAGMA_WORDS = {
    "python": "x = 1  # pragma: no cover\n",
    "typescript": "/* istanbul ignore next */\n",
    "go": "// coverage-ignore\n",
    "shell": "# :nocov:\n",
}
KCOV = "kcov"
PACKS = {
    "python": Pack(
        "src/app/service.py",
        "def run():\n    return 1\n",
        PRAGMA_WORDS["python"],
        lambda floor: {
            "pyproject.toml": f"[tool.coverage.report]\nfail_under = {floor}\n"
        },
        {
            "pyproject.toml": "[tool.coverage.report]\nfail_under = 97\n"
            '[tool.coverage.run]\nomit = ["src/app/legacy/*"]\n'
        },
        {"gate/python_quality/coverage.py": "x = 1\n"},
    ),
    "typescript": Pack(
        "src/service.ts",
        "export const run = (): number => 1;\n",
        PRAGMA_WORDS["typescript"],
        lambda floor: {
            "vitest.config.ts": 'import { defineConfig } from "vitest/config";\n'
            "export default defineConfig({ test: { coverage: { thresholds: "
            f"{{ lines: {floor} }} }} }} }});\n"
        },
        {
            "vitest.config.ts": "export default { test: { coverage: { thresholds: "
            '{ lines: 97 }, exclude: ["src/legacy/**"] } } };\n'
        },
        {
            "gate/typescript-quality/coverage-floor.ts": "export {};\n",
            "gate/typescript-quality/coverage-ratchet.ts": "export {};\n",
        },
    ),
    "go": Pack(
        "pkg/service.go",
        "package pkg\n\nfunc Run() int { return 1 }\n",
        PRAGMA_WORDS["go"],
        lambda floor: {".testcoverage.yml": f"threshold:\n  total: {floor}\n"},
        {
            ".testcoverage.yml": 'threshold:\n  total: 97\nexclude:\n  paths: ["legacy"]\n'
        },
        {"gate/testevidence/coverage/coverage.go": "package coverage\n"},
    ),
    "shell": Pack(
        "scripts/run.sh",
        "#!/usr/bin/env bash\necho run\n",
        PRAGMA_WORDS["shell"],
        lambda _floor: {},
        {
            "scripts/coverage.sh": f"#!/usr/bin/env bash\n{KCOV} --exclude-path=lib/legacy "
            "out scripts/run.sh\n",
        },
        {"gate/python_quality/coverage.py": "x = 1\n"},
    ),
}
COVERAGE_REPO_CONFIG: dict[str, Any] = {"checkers": {"check": {"exclude": []}}}
CONFIG_FLOOR_HOME = ".agentrails/config.json"


def with_floor(floor: float) -> dict[str, Any]:
    return {**COVERAGE_REPO_CONFIG, "tests": {"coverage": {"floor": floor}}}


def excepted(rule: str, path: str, check: str) -> dict[str, Any]:
    return {"exceptions": [agentrails_exception(rule, path, "owner approved", check)]}


class CoverageRatchetTests(unittest.TestCase):
    def ratchet(
        self,
        pack: Pack,
        base: Mapping[str, str | None],
        head: Mapping[str, str | None],
        repo_config: dict[str, Any] = COVERAGE_REPO_CONFIG,
    ) -> list[Any]:
        before = {pack.source: pack.body, **base}
        after = {**before, **head}
        changes = [
            Change(
                "D" if text is None else "M" if before.get(path) is not None else "A",
                path,
            )
            for path, text in head.items()
            if before.get(path) != text
        ]

        def lines(_repo: Path, _diff: object, path: str) -> LineChanges:
            old = (before.get(path) or "").splitlines()
            new = (after.get(path) or "").splitlines()
            edits = SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
            return LineChanges(
                tuple(
                    (i + 1, new[i])
                    for tag, _, _, start, end in edits
                    if tag != "equal"
                    for i in range(start, end)
                ),
                tuple(
                    (i + 1, old[i])
                    for tag, start, end, _, _ in edits
                    if tag != "equal"
                    for i in range(start, end)
                ),
            )

        snapshots = {"base": before, "HEAD": after}
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(packs, "owned_paths", return_value=list(after))
            )
            stack.enter_context(
                patch.object(
                    coverage_ratchet,
                    "revision_reader",
                    side_effect=lambda _repo, revision: snapshots[revision].get,
                )
            )
            stack.enter_context(
                patch.object(
                    coverage,
                    "owned_mentions",
                    side_effect=lambda _repo, _config, revision, word: [
                        path
                        for path, text in snapshots[revision].items()
                        if word in (text or "")
                    ],
                )
            )
            stack.enter_context(
                patch.object(coverage_ratchet, "changed_files", return_value=changes)
            )
            stack.enter_context(
                patch.object(coverage_ratchet, "line_changes", side_effect=lines)
            )
            return coverage_ratchet.run(Path("."), repo_config, ["--base", "base"])

    def test_an_added_pragma_is_reported_and_an_unchanged_one_is_not(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                added = self.ratchet(pack, {}, {pack.source: pack.body + pack.pragma})
                assert rules(added) == [(RATCHET, pack.source)]
                assert added[0].check == "pragma"
                kept = self.ratchet(
                    pack,
                    {pack.source: pack.body + pack.pragma},
                    {pack.source: pack.body + pack.pragma + pack.body},
                )
                assert kept == []

    def test_a_pragma_in_a_new_file_is_reported(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                folder, _, file_name = pack.source.rpartition("/")
                extra = f"{folder}/extra{file_name[file_name.index('.') :]}"
                found = self.ratchet(pack, {}, {extra: pack.body + pack.pragma})
                assert rules(found) == [(RATCHET, extra)]

    def test_a_pragma_exception_for_a_matching_glob_clears_it(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                folder = pack.source.rpartition("/")[0]
                owner = excepted(RATCHET, f"{folder}/*", "pragma")
                found = self.ratchet(
                    pack, {}, {pack.source: pack.body + pack.pragma}, owner
                )
                assert found == []
                other = excepted(RATCHET, f"{folder}/*", "floor")
                found = self.ratchet(
                    pack, {}, {pack.source: pack.body + pack.pragma}, other
                )
                assert rules(found) == [(RATCHET, pack.source)]

    def test_a_line_matching_a_configured_marker_is_a_pragma(self) -> None:
        python = PACKS["python"]
        found = self.ratchet(
            python,
            {
                "pyproject.toml": '[tool.coverage.report]\nexclude_also = ["if TYPE_CHECKING:"]\n'
            },
            {python.source: python.body + "if TYPE_CHECKING:\n    pass\n"},
        )
        assert rules(found) == [(RATCHET, python.source)]
        shell = PACKS["shell"]
        script = (
            f"#!/usr/bin/env bash\n{KCOV} --exclude-line=SKIPCOV out scripts/run.sh\n"
        )
        found = self.ratchet(
            shell,
            {"scripts/coverage.sh": script},
            {shell.source: shell.body + "echo skipped # SKIPCOV\n"},
        )
        assert rules(found) == [(RATCHET, shell.source)]

    def test_a_lowered_or_removed_floor_is_reported_and_a_raised_one_is_not(
        self,
    ) -> None:
        for name in ("python", "typescript", "go"):
            pack = PACKS[name]
            with self.subTest(pack=name):
                (home,) = pack.floor("97")
                lowered = self.ratchet(pack, pack.floor("97"), pack.floor("96"))
                assert rules(lowered) == [(RATCHET, home)]
                assert "lowered from 97 to 96" in lowered[0].message
                removed = self.ratchet(pack, pack.floor("97"), {home: None})
                assert rules(removed) == [(RATCHET, home)]
                assert "was removed" in removed[0].message
                assert self.ratchet(pack, pack.floor("95"), pack.floor("96")) == []
                owner = excepted(RATCHET, home, "floor")
                assert (
                    self.ratchet(pack, pack.floor("97"), pack.floor("96"), owner) == []
                )

    def test_a_floor_that_stops_being_a_literal_is_reported(self) -> None:
        pack = PACKS["typescript"]
        found = self.ratchet(pack, pack.floor("97"), pack.floor("FLOOR"))
        assert rules(found) == [(RATCHET, "vitest.config.ts")]
        assert "not statically readable" in found[0].message

    def test_removing_a_native_go_floor_checks_the_config_fallback(self) -> None:
        go = PACKS["go"]
        base = go.floor("97")
        (home,) = base
        head = {home: None}
        assert self.ratchet(go, base, head, with_floor(97)) == []
        assert self.ratchet(go, base, head, with_floor(98)) == []
        lowered = self.ratchet(go, base, head, with_floor(96))
        assert rules(lowered) == [(RATCHET, CONFIG_FLOOR_HOME)]
        assert "lowered from 97 to 96" in lowered[0].message
        removed = self.ratchet(go, base, head)
        assert rules(removed) == [(RATCHET, home)]
        assert "was removed" in removed[0].message
        re_lowered = self.ratchet(go, {}, go.floor("95"), with_floor(97))
        assert rules(re_lowered) == [(RATCHET, home)]
        assert "lowered from 97 to 95" in re_lowered[0].message

    def test_an_added_exclusion_setting_is_reported_unless_excepted(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                homes = list(pack.exclusion)
                found = self.ratchet(pack, pack.floor("97"), pack.exclusion)
                assert rules(found) == [(RATCHET, home) for home in homes]
                assert {finding.check for finding in found} == {"exclusion"}
                owner = excepted(RATCHET, homes[0], "exclusion")
                assert self.ratchet(pack, pack.floor("97"), pack.exclusion, owner) == []

    def test_settings_outside_the_coverage_tables_are_not_coverage(self) -> None:
        pack = PACKS["python"]
        found = self.ratchet(
            pack,
            {
                "pyproject.toml": '[tool.ruff]\nexclude = ["build"]\n[tool.other]\nfail_under = 9\n'
            },
            {
                "pyproject.toml": '[tool.ruff]\nexclude = ["vendor"]\n[tool.other]\nfail_under = 1\n'
            },
        )
        assert found == []

    def test_a_pack_whose_coverage_checker_the_repo_tracks_is_left_to_it(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                owned = pack.checkers
                found = self.ratchet(
                    pack, owned, {pack.source: pack.body + pack.pragma}
                )
                assert found == []

    def test_a_missing_base_is_a_finding(self) -> None:
        findings = coverage_ratchet.run(Path("."), COVERAGE_REPO_CONFIG, [])
        assert rules(findings) == [(RATCHET, ".")]
        assert "--base" in findings[0].message


GO_PROFILE = "mode: set\n" + "".join(
    f"pkg/service.go:{line}.1,{line}.9 1 {{count}}\n" for line in range(1, 21)
)


def go_profile(covered: int) -> str:
    lines = GO_PROFILE.splitlines(keepends=True)
    return lines[0] + "".join(
        line.format(count=1 if index < covered else 0)
        for index, line in enumerate(lines[1:])
    )


class CoverageFloorTests(unittest.TestCase):
    def floor(
        self,
        pack: Pack,
        files: Mapping[str, str],
        repo_config: dict[str, Any] = COVERAGE_REPO_CONFIG,
        reports: Mapping[str, str] | None = None,
        argv: list[str] | None = None,
    ) -> list[Any]:
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch)
            for name, text in (reports or {}).items():
                (repo / name).write_text(text, encoding="utf-8")
            with (
                patch.object(packs, "owned_paths", return_value=[pack.source, *files]),
                patch.object(coverage_floor, "revision_reader", return_value=files.get),
                patch.object(packs, "staged_first_lines", return_value={}),
                patch.object(coverage, "owned_mentions", return_value=[]),
            ):
                return coverage_floor.run(repo, repo_config, argv or [])

    def reported(self, name: str) -> list[str]:
        return {
            "go": ["--report", "coverage.out"],
            "shell": ["--report", "cobertura.xml"],
        }.get(name, [])

    def test_a_missing_floor_is_reported(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                found = self.floor(pack, {})
                assert [finding.rule_id for finding in found] == [FLOOR]
                assert "no " in found[0].message

    def test_a_floor_at_the_minimum_passes_and_one_below_it_needs_an_exception(
        self,
    ) -> None:
        reports = {
            "coverage.out": go_profile(20),
            "cobertura.xml": '<coverage line-rate="1"/>',
        }
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                argv = self.reported(name)
                if name == "shell":
                    assert self.floor(pack, {}, with_floor(95), reports, argv) == []
                    home = CONFIG_FLOOR_HOME
                    settings = with_floor(90)
                    files = {}
                else:
                    assert (
                        self.floor(pack, pack.floor("95"), reports=reports, argv=argv)
                        == []
                    )
                    files = pack.floor("90")
                    (home,) = files
                    settings = COVERAGE_REPO_CONFIG
                below = self.floor(pack, files, settings, reports, argv)
                assert rules(below) == [(FLOOR, home)]
                assert below[0].check == "minimum"
                owner = excepted(FLOOR, home, "minimum")
                assert (
                    self.floor(pack, files, {**settings, **owner}, reports, argv) == []
                )
                other = excepted(RATCHET, home, "floor")
                assert rules(
                    self.floor(pack, files, {**settings, **other}, reports, argv)
                ) == [(FLOOR, home)]

    def test_two_native_floor_settings_are_reported(self) -> None:
        pack = PACKS["python"]
        files = {**pack.floor("95"), ".coveragerc": "[report]\nfail_under = 95\n"}
        found = self.floor(pack, files)
        assert set(rules(found)) == {(FLOOR, "pyproject.toml"), (FLOOR, ".coveragerc")}

    def test_native_floor_takes_precedence(
        self,
    ) -> None:
        pack = PACKS["go"]
        assert self.floor(pack, pack.floor("95"), with_floor(20)) == []

    def test_a_floor_that_is_not_a_number_literal_is_reported(self) -> None:
        found = self.floor(PACKS["typescript"], PACKS["typescript"].floor("FLOOR"))
        assert rules(found) == [(FLOOR, "vitest.config.ts")]
        assert "not statically readable" in found[0].message

    def test_an_owner_config_floor_is_measured_against_the_report(self) -> None:
        go, shell = PACKS["go"], PACKS["shell"]
        settings = with_floor(95)
        at_floor = self.floor(
            go,
            {},
            settings,
            reports={"coverage.out": go_profile(19)},
            argv=self.reported("go"),
        )
        assert at_floor == []
        below = self.floor(
            go,
            {},
            settings,
            reports={"coverage.out": go_profile(18)},
            argv=self.reported("go"),
        )
        assert rules(below) == [(FLOOR, "coverage.out")]
        cobertura = {"cobertura.xml": '<coverage line-rate="0.95"/>'}
        assert (
            self.floor(
                shell, {}, settings, reports=cobertura, argv=self.reported("shell")
            )
            == []
        )
        bashcov = {".last_run.json": '{"result": {"line": 94.9}}'}
        found = self.floor(
            shell, {}, settings, reports=bashcov, argv=["--report", ".last_run.json"]
        )
        assert rules(found) == [(FLOOR, ".last_run.json")]
        for name, pack in (("go", go), ("shell", shell)):
            with self.subTest(pack=name):
                missing = self.floor(pack, {}, settings, argv=self.reported(name))
                assert [finding.rule_id for finding in missing] == [FLOOR]
                assert "cannot be read" in missing[0].message
                no_report = self.floor(pack, {}, settings)
                assert rules(no_report) == [(FLOOR, CONFIG_FLOOR_HOME)]
                assert "no coverage report" in no_report[0].message

    def test_a_pack_whose_coverage_checker_the_repo_tracks_is_left_to_it(self) -> None:
        for name, pack in PACKS.items():
            with self.subTest(pack=name):
                assert self.floor(pack, pack.checkers) == []


class TimeoutIncreaseTests(unittest.TestCase):
    """TEST.no-evasion: a changed test never raises a timeout literal."""

    def setUp(self) -> None:
        self.before = {
            "tests/unit/test_sync.py": (
                "import subprocess\n\n\ndef test_sync():\n"
                "    subprocess.run(['sync'], timeout=5, check=True)\n"
            ),
            "tests/unit/sync.test.ts": "it('syncs', async () => {}, { timeout: 2000 });\n",
            "src/app.py": "TIMEOUT_S = 5\nrequest(timeout=5)\n",
        }
        self.after: dict[str, str] = {}

    def check(self, repo_config: dict[str, Any] = BASE_REPO_CONFIG) -> list[Any]:
        hunks = {
            path: LineChanges(
                tuple(enumerate(text.splitlines(), 1)),
                tuple(enumerate(self.before[path].splitlines(), 1)),
            )
            for path, text in self.after.items()
        }
        with (
            patch.object(
                timeout_increases,
                "changed_files",
                return_value=[Change("M", path) for path in hunks],
            ),
            patch.object(
                timeout_increases,
                "hunks",
                side_effect=lambda _repo, _diff, path: [hunks[path]],
            ),
        ):
            return timeout_increases.run(Path("."), repo_config, ["--base", "base"])

    def test_raised_timeout_in_a_changed_test_is_reported(self) -> None:
        self.after = {
            "tests/unit/test_sync.py": (
                "import subprocess\n\n\ndef test_sync():\n"
                "    subprocess.run(['sync'], timeout=30, check=True)\n"
            )
        }
        findings = self.check()
        assert rules(findings) == [("TEST.no-evasion", "tests/unit/test_sync.py")]
        assert "raises timeout 'timeout' from 5 to 30" in findings[0].message

    def test_raised_object_style_timeout_is_reported(self) -> None:
        layout = {
            **BASE_REPO_CONFIG["tests"]["layout"],
            "test_file_patterns": ["*.test.ts"],
        }
        repo_config = {
            **BASE_REPO_CONFIG,
            "tests": {**BASE_REPO_CONFIG.get("tests", {}), "layout": layout},
        }
        self.after = {
            "tests/unit/sync.test.ts": "it('syncs', async () => {}, { timeout: 9000 });\n"
        }
        assert rules(self.check(repo_config)) == [
            ("TEST.no-evasion", "tests/unit/sync.test.ts")
        ]

    def test_lowered_new_or_production_timeouts_pass(self) -> None:
        self.after = {
            "tests/unit/test_sync.py": (
                "import subprocess\n\n\ndef test_sync():\n"
                "    subprocess.run(['sync'], timeout=2, check=True)\n\n\n"
                "def test_other():\n    subprocess.run(['true'], timeout=60, check=True)\n"
            ),
            "src/app.py": "TIMEOUT_S = 50\nrequest(timeout=50)\n",
        }
        assert self.check() == []

    def test_reason_backed_exception_waives_the_increase(self) -> None:
        self.after = {
            "tests/unit/test_sync.py": (
                "import subprocess\n\n\ndef test_sync():\n"
                "    subprocess.run(['sync'], timeout=30, check=True)\n"
            )
        }
        exception = agentrails_exception(
            "TEST.no-evasion",
            "tests/unit/test_sync.py",
            "Owner-approved external sync deadline",
        )
        waived = {**BASE_REPO_CONFIG, "exceptions": [exception]}
        assert self.check(waived) == []


AFFECTED_REPO_CONFIG: dict[str, Any] = {
    **BASE_REPO_CONFIG,
    "tests": {
        **BASE_REPO_CONFIG.get("tests", {}),
        "adapters": [
            {
                "name": "pytest",
                "tiers": {
                    "t1": {"location": "tests/unit", "selector": "fast"},
                    "t2": {"location": "tests/boundary", "selector": "boundary"},
                    "t3": {"location": "tests/boundary", "selector": "scheduled"},
                },
            }
        ],
        "coverage": {"scope": ["src/shop"]},
        "verification_surface": {"journey_file_pattern": "journeys/*.journey.py"},
    },
    "structure": {
        "owners": {
            "files": {"src/shop/pricing.py": "billing"},
            "directories": {"src/shop/": "cart", "src/shop/billing/": "billing"},
        },
        "ownership_areas": {
            "map": {
                "tests/boundary/test_cart_*.py": "cart",
                "tests/boundary/test_billing_*.py": "billing",
                "journeys/checkout.journey.py": "cart",
                "journeys/invoice.journey.py": "billing",
            }
        },
    },
}
AFFECTED_FILES = {
    "src/shop/cart.py": "x = 1\n",
    "src/shop/pricing.py": "x = 1\n",
    "src/shop/billing/invoice.py": "x = 1\n",
    "tests/boundary/test_cart_flow.py": "def test_a():\n    pass\n",
    "tests/boundary/test_billing_flow.py": "def test_b():\n    pass\n",
    "tests/unit/test_cart.py": "def test_c():\n    pass\n",
    "journeys/checkout.journey.py": "x = 1\n",
    "journeys/invoice.journey.py": "x = 1\n",
    "docs/readme.md": "docs\n",
}


class AffectedSelectionTests(unittest.TestCase):
    """Affected T2 from Ownership areas: seams and journeys of the changed areas."""

    def select(
        self, *changed: str, repo_config: dict[str, Any] = AFFECTED_REPO_CONFIG
    ) -> affected.Selection:
        return affected.select(list(changed), list(AFFECTED_FILES), repo_config)

    def test_change_selects_the_owning_areas_seams_and_journeys(self) -> None:
        assert self.select("src/shop/billing/invoice.py").paths == (
            "journeys/invoice.journey.py",
            "tests/boundary/test_billing_flow.py",
        )

    def test_exact_file_owner_beats_its_directory(self) -> None:
        assert self.select("src/shop/pricing.py").paths == (
            "journeys/invoice.journey.py",
            "tests/boundary/test_billing_flow.py",
        )

    def test_changed_t2_file_is_selected_and_docs_select_nothing(self) -> None:
        assert self.select(
            "tests/boundary/test_cart_flow.py", "docs/readme.md"
        ).paths == ("tests/boundary/test_cart_flow.py",)

    def test_unowned_production_change_selects_all_t2(self) -> None:
        repo_config = json.loads(json.dumps(AFFECTED_REPO_CONFIG))
        repo_config["structure"]["owners"]["directories"] = {
            "src/shop/billing/": "billing"
        }
        selection = self.select("src/shop/cart.py", repo_config=repo_config)
        assert len(selection.paths) == 4
        assert "src/shop/cart.py" in selection.reason


GROWTH_REPO_CONFIG = BASE_REPO_CONFIG
CART_TEST = (
    "from shop.cart import total\n\n\n"
    "def test_empty_cart_totals_zero():\n    assert total([]) == 0\n"
)
SUMMED = "def test_items_are_summed():\n{comment}    assert total([1, 2]) == 3\n"


class DiffConfigurationTests(unittest.TestCase):
    def test_no_golden_globs_means_nothing_to_check(self) -> None:
        assert golden_record.run(Path("."), {}, ["--base", "base"]) == []

    def test_globs_without_change_record_is_a_config_finding(self) -> None:
        repo_config = {
            "checkers": {"golden_record": {"globs": ["tests/fixtures/golden/*"]}}
        }
        findings = golden_record.run(Path("."), repo_config, ["--base", "base"])
        assert rules(findings) == [
            ("TEST.golden-change-record", ".agentrails/config.json#checkers")
        ]

    def test_identity_artefacts_require_a_diff_base(self) -> None:
        found = identity_artefacts.run(Path("."), BASE_REPO_CONFIG, [])
        assert rules(found) == [("TEST.identity-artefacts", ".")]
        assert "--base" in found[0].message

    def test_an_exemption_disables_the_rule_without_an_approval(self) -> None:
        exempt = {
            **BASE_REPO_CONFIG,
            "tests": {
                **BASE_REPO_CONFIG.get("tests", {}),
                "identity_artefacts": {"none": True},
            },
        }
        assert identity_artefacts.run(Path("."), exempt, ["--base", "base"]) == []


class TestGrowthTests(unittest.TestCase):
    """TEST.growth.justified and TEST.duplicate-path through the pytest static collector."""

    def setUp(self) -> None:
        self.after: dict[str, str] = {}

    def check(self, repo_config: dict[str, Any] = GROWTH_REPO_CONFIG) -> list[Any]:
        before = {"tests/unit/test_cart.py": CART_TEST}
        after = {**before, **self.after}

        def listing(_repo: Path, ref: str, config: dict[str, Any]) -> dict[str, str]:
            return {
                path: text
                for path, text in (before if ref == "base" else after).items()
                if is_test_file(path, config)
            }

        with (
            patch.object(
                growth_checker,
                "changed_files",
                return_value=[
                    Change("M" if path in before else "A", path) for path in self.after
                ],
            ),
            patch.object(growth_checker, "test_blobs", side_effect=listing),
            patch.object(
                growth_checker, "git", side_effect=lambda _repo, _cmd, _kind, blob: blob
            ),
        ):
            return growth.run(Path("."), repo_config, ["--base", "base"])

    def add_test(self, source: str) -> list[Any]:
        self.after = {"tests/unit/test_cart.py": CART_TEST + "\n\n" + source}
        return self.check()

    def test_new_descriptive_behavior_name_passes_without_comments(self) -> None:
        assert self.add_test(SUMMED.format(comment="")) == []

    def test_placeholder_or_generic_names_are_reported(self) -> None:
        for name in ("test_case", "test_TBD", "test_123", "test_total"):
            with self.subTest(name=name):
                source = SUMMED.format(comment="").replace(
                    "test_items_are_summed", name
                )
                findings = self.add_test(source)
                assert rules(findings) == [
                    ("TEST.growth.justified", "tests/unit/test_cart.py")
                ]
                assert name in findings[0].message
                assert "name the test" in findings[0].fix

    def test_behavior_comments_do_not_rescue_placeholder_names(self) -> None:
        findings = self.add_test(
            "def test_case():\n    # behaviour: totals sum the items\n    assert total([1, 2]) == 3\n"
        )
        assert rules(findings) == [("TEST.growth.justified", "tests/unit/test_cart.py")]

    def test_existing_test_names_are_not_rejudged(self) -> None:
        self.after = {"tests/unit/test_cart.py": CART_TEST + "\n"}
        assert self.check() == []

    def test_one_descriptive_name_covers_every_parameter_row(self) -> None:
        rows = (
            "import pytest\nfrom shop.cart import total\n\n\n"
            "class TestTotals:\n"
            "    @pytest.mark.parametrize('items, expected', [([1], 1), ([2], 2)])\n"
            "    def test_cart_totals_items(self, items, expected):\n        assert total(items) == expected\n"
            "\n"
            "    @pytest.mark.parametrize('items', [[1], [2]])\n"
            "    def test_case(self, items):\n        assert total(items) > 0\n"
        )
        self.after = {"tests/unit/test_rows.py": rows}
        findings = self.check()
        assert len(findings) == 1
        assert "TestTotals::test_case has no descriptive" in findings[0].message

    def test_distinct_assertions_are_not_duplicates(self) -> None:
        source = (
            "# behaviour: one item totals itself\n"
            "def test_one_item():\n    assert total([4]) == 4\n"
        )
        assert self.add_test(source) == []

    def test_dynamic_rows_in_a_changed_test_are_reported(self) -> None:
        self.after = {
            "tests/unit/test_cart.py": CART_TEST.replace(
                "def test_empty",
                "@pytest.mark.parametrize('x', rows())\ndef test_empty",
            ).replace("from shop", "import pytest\nfrom shop"),
        }
        findings = self.check()
        assert ("TEST.growth.justified", "tests/unit/test_cart.py") in rules(findings)
        assert any("cannot collect tests statically" in f.message for f in findings)

    def test_no_changed_tests_needs_no_adapter(self) -> None:
        self.after = {"src/shop/cart.py": "def total(items):\n    return 1\n"}
        assert self.check({**BASE_REPO_CONFIG}) == []

    def test_changed_tests_without_a_collector_adapter_are_reported(self) -> None:
        self.after = {"tests/unit/test_cart.py": CART_TEST + "\n"}
        repo_config = {
            **BASE_REPO_CONFIG,
            "tests": {
                **BASE_REPO_CONFIG.get("tests", {}),
                "adapters": [
                    {
                        "name": "uninstalled_adapter",
                        "tiers": {"t1": {"location": "tests"}},
                    }
                ],
            },
        }
        findings = self.check(repo_config)
        assert rules(findings) == [
            ("TEST.growth.justified", ".agentrails/config.json#tests")
        ]
