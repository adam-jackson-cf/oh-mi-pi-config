"""Check that core skill references resolve within this repository."""

import re
import tomllib
import unittest
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

import pytest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]

PACKAGE = ROOT / "agent/extensions/agent-rails"

PACKAGE_SKILLS = PACKAGE / "skills"

# Plain docs the refusal texts cite by path: no skill owns them.
PACKAGE_REFERENCES = (
    *sorted((PACKAGE / "references").glob("*.md")),
    PACKAGE / "engine/guardrails/commands/adapters/README.md",
)

CORE_SKILLS = (
    "test-guidance",
    "setup-repo-proofs",
    "jev-actions",
    "git-tool",
)

# Skills copied verbatim from their upstream repository. Only their frontmatter differs; the
# quality gates and the reference width cap leave their text as upstream wrote it.
IMPORTED_SKILLS = frozenset({"setup-repo-proofs", "test-guidance"})

# The engine's own rule catalogue is the only rule authority for the rails. The imported
# setup-repo-proofs catalogue (assets/guardrail-rules.json) is the target repository's.
SKILL_ASSETS_READ = re.compile(
    r"setup-repo-proofs[\"']?\s*[,/]\s*[\"']?assets", re.IGNORECASE
)

REFERENCE = re.compile(
    r"skill://([A-Za-z0-9_-]+)(?:/([A-Za-z0-9_./-]+))?(?:#([A-Za-z0-9_-]+))?"
)


def heading_anchors(target: Path) -> set[str]:
    return {
        re.sub(r"[^\w-]", "", heading.strip().lower().replace(" ", "-"))
        for heading in re.findall(
            r"^#{1,6} (.+)$", target.read_text(encoding="utf-8"), re.MULTILINE
        )
    }


def skill_directory(name: str) -> Path:
    return PACKAGE_SKILLS / name


def citing_sources(
    references: Mapping[tuple[str, str, str], set[str]], name: str
) -> set[str]:
    return {
        source
        for (skill, _, _), sources in references.items()
        if skill == name
        for source in sources
    }


def unresolved_links(source: Path) -> list[str]:
    unresolved = []
    text = source.read_text(encoding="utf-8")
    for match in re.finditer(r"\[[^\]\n]*\]\(([^)\s]+)\)", text):
        target = match.group(1)
        if target.startswith("#") or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        relative, _, anchor = target.partition("#")
        linked = source.parent / relative
        if not (linked.is_file() or (relative.endswith("/") and linked.is_dir())) or (
            anchor and linked.suffix == ".md" and anchor not in heading_anchors(linked)
        ):
            unresolved.append(
                f"unresolved relative markdown link: {target} "
                f"(cited by: {source.relative_to(ROOT)})"
            )
    return unresolved


class SkillReferenceTests(unittest.TestCase):
    def test_remote_landing_runbook_requires_owner_config_and_blocks_without_rails(
        self,
    ) -> None:
        runbook = PACKAGE_SKILLS / "git-tool/references/land-pr.md"
        guidance = " ".join(runbook.read_text(encoding="utf-8").split())
        assert "valid, owner-approved `.agentrails/config.json`" in guidance
        assert "`~/.config/pr-lander/agentrails/<owner>__<repo>.json`" in guidance
        assert (
            "the worker finds it inactive or without a valid configuration, the worker "
            "must stop and report `blocked` before attempting any Git writes."
        ) in guidance

    def test_imported_skills_are_independent_of_the_assistant(self) -> None:
        forbidden = re.compile(
            r"\b(?:omp|agent-rails|agentrails|harness)\b", re.IGNORECASE
        )
        for name in sorted(IMPORTED_SKILLS):
            directory = skill_directory(name)
            for source in sorted(directory.rglob("*.md")):
                with self.subTest(source=source.relative_to(ROOT)):
                    assert forbidden.search(source.read_text(encoding="utf-8")) is None
            entry = (directory / "SKILL.md").read_text(encoding="utf-8")
            assert "hide: true" in entry
            assert "disable-model-invocation: true" in entry

    def test_rails_never_read_the_imported_setup_catalogue(self) -> None:
        sources = [
            PACKAGE / "index.ts",
            *(PACKAGE / "engine").rglob("*.py"),
            *(PACKAGE / "lib").rglob("*.ts"),
            *(PACKAGE / "lib").rglob("*.py"),
        ]
        readers = [
            str(source.relative_to(ROOT))
            for source in sorted(sources)
            if SKILL_ASSETS_READ.search(source.read_text(encoding="utf-8"))
        ]
        assert readers == []
        assert SKILL_ASSETS_READ.search('join(skills, "setup-repo-proofs", "assets")')
        assert SKILL_ASSETS_READ.search("skills / 'setup-repo-proofs' / 'assets'")

    def test_quality_gates_leave_imported_skills_verbatim(self) -> None:
        tool = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
            "tool"
        ]
        gates = (ROOT / "scripts/run-ci-quality-gates.sh").read_text(encoding="utf-8")
        for name in sorted(IMPORTED_SKILLS):
            with self.subTest(skill=name):
                path = skill_directory(name).relative_to(ROOT).as_posix()
                assert path in tool["ruff"]["extend-exclude"]
                assert f"^{path}/" in tool["mypy"]["exclude"]
                assert f"{path}/*" in tool["coverage"]["run"]["omit"]
                assert f"*/{path}/*" in tool["coverage"]["run"]["omit"]
                assert f"':(exclude,glob){path}/**'" in gates

    def test_core_skill_references_resolve_locally(self) -> None:
        sources = {
            PACKAGE / "rails.yml",
            PACKAGE / "index.ts",
            PACKAGE / "lib/rails_kernel.py",
            *PACKAGE_REFERENCES,
            *(ROOT / "agent/agents").glob("*.md"),
            *(ROOT / "agent/rules").glob("*.md"),
            *(PACKAGE / "rules").glob("*.md"),
            *(
                path
                for path in PACKAGE_SKILLS.rglob("*")
                if path.suffix in {".md", ".py", ".html"}
                and path.is_file()
                and "fixtures" not in path.parts
            ),
        }
        references: defaultdict[tuple[str, str, str], set[str]] = defaultdict(set)
        for source in sorted(sources):
            for match in REFERENCE.finditer(source.read_text(encoding="utf-8")):
                name, relative, anchor = match.groups()
                if name in CORE_SKILLS:
                    references[(name, relative or "", anchor or "")].add(
                        str(source.relative_to(ROOT))
                    )

        # Every core skill needs an entry point, even if all citations name subpaths.
        for name in CORE_SKILLS:
            references[(name, "", "")].update(citing_sources(references, name))

        unresolved = []
        for (name, relative, anchor), citing in sorted(references.items()):
            directory = skill_directory(name).resolve()
            target = (
                (directory / relative).resolve() if relative else directory / "SKILL.md"
            )
            if (
                not directory.is_relative_to(ROOT)
                or not (directory / "SKILL.md").resolve().is_relative_to(directory)
                or not (directory / "SKILL.md").is_file()
                or not target.resolve().is_relative_to(directory)
                or not target.exists()
                or (anchor and anchor not in heading_anchors(target))
            ):
                reference = (
                    name
                    + ("/" + relative if relative else "")
                    + ("#" + anchor if anchor else "")
                )
                unresolved.append(
                    f"unresolved skill reference: {reference} (cited by: {', '.join(sorted(citing))})"
                )
        if unresolved:
            self.fail("\n".join(unresolved))

    def test_core_skill_relative_markdown_links_resolve_locally(self) -> None:
        unresolved = []
        for name in CORE_SKILLS:
            for source in sorted(skill_directory(name).rglob("*.md")):
                unresolved.extend(unresolved_links(source))
        if unresolved:
            self.fail("\n".join(unresolved))

    def test_package_reference_links_resolve_locally(self) -> None:
        assert {path.name for path in PACKAGE_REFERENCES} == {
            "structure-and-naming.md",
            "code-review-prompt.md",
            "README.md",
        }
        unresolved = [
            failure
            for source in PACKAGE_REFERENCES
            for failure in unresolved_links(source)
        ]
        if unresolved:
            self.fail("\n".join(unresolved))

    def test_core_skill_frontmatter_names_match_directories(self) -> None:
        for name in CORE_SKILLS:
            with self.subTest(skill=name):
                entry = skill_directory(name) / "SKILL.md"
                # Missing entry points are diagnosed with their citations above.
                if not entry.is_file():
                    continue
                text = entry.read_text(encoding="utf-8")
                frontmatter = re.match(
                    r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", text, re.DOTALL
                )
                assert frontmatter is not None, (
                    f"{entry.relative_to(ROOT)}: missing frontmatter"
                )
                declared = re.search(
                    r"^name:\s*([^\r\n]+)$", frontmatter.group(1), re.MULTILINE
                )
                assert declared is not None, (
                    f"{entry.relative_to(ROOT)}: missing frontmatter name"
                )
                assert declared.group(1).strip().strip("\"'") == name, (
                    f"{entry.relative_to(ROOT)}: frontmatter name must match directory"
                )


def skill_directories() -> list[Path]:
    roots = (ROOT / "agent/skills", ROOT / "agent/extensions/agent-rails/skills")
    return sorted(entry.parent for root in roots for entry in root.glob("*/SKILL.md"))


REFERENCE_LINES, REFERENCE_CHARS, DESCRIPTION_CHARS = 120, 10000, 200


LATITUDE = (
    "Where this skill is silent, use judgement: keep existing content, make no irreversible write, "
    "ask the user once when the choice changes the outcome, and state the choice in the result."
)


ROUTES = {
    "# Workflow": ("multi-step-workflow", 120, 5000),
    "# Task": ("simple-task:inline", 120, 12000),
    "# Guidance": ("behaviour-guidance", 100, 8000),
}


def frontmatter_description(text: str) -> str | None:
    block = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    if block is None:
        return None
    found = re.search(
        r"^description:(.*?)(?=^[A-Za-z][\w-]*:|\Z)",
        block.group(1),
        re.DOTALL | re.MULTILINE,
    )
    return " ".join(found.group(1).split()).strip("\"'") if found else None


def description_failures(entry: Path, text: str) -> list[str]:
    description = frontmatter_description(text)
    if (
        description is None
        or not description.lower().startswith("use when")
        or len(description) >= DESCRIPTION_CHARS
        or re.search(r"[.!?;:]\s", description)
    ):
        return [
            f"{entry}: description must be one 'Use when' sentence under 200 characters"
        ]
    return []


def reference_failures(directory: Path, text: str, references: list[Path]) -> list[str]:
    failures = []
    linked = {
        match.split("#", 1)[0]
        for match in re.findall(r"\]\((references/[^)\s]+)\)", text)
    }
    for source in references:
        relative = source.relative_to(directory).as_posix()
        content = source.read_text(encoding="utf-8")
        reference = source.relative_to(ROOT)
        if (ROOT / reference).parent != directory / "references":
            failures.append(f"{reference}: references are one level deep")
        if (
            len(content.splitlines()) > REFERENCE_LINES
            or len(content.encode("utf-8")) > REFERENCE_CHARS
        ):
            failures.append(
                f"{reference}: caps are {REFERENCE_LINES} lines and {REFERENCE_CHARS} characters"
            )
        if relative not in linked:
            failures.append(f"{reference}: not linked directly from SKILL.md")
    return failures


def latitude_failures(entry: Path, body: str) -> list[str]:
    sections = re.split(r"^#{2,3} ", body, flags=re.MULTILINE)
    first = next(
        (section for section in sections[1:] if not section.startswith("Output")), ""
    )
    if LATITUDE not in " ".join(first.split()):
        return [f"{entry}: the first step must carry the latitude clause verbatim"]
    return []


def step_failures(entry: Path, body: str) -> list[str]:
    failures = []
    steps = re.findall(
        r"^#{2,3} Step (\d+):[^\n]*\n(.*?)(?=^#{2,3} |\Z)",
        body,
        re.DOTALL | re.MULTILINE,
    )
    numbers = [int(number) for number, _ in steps]
    if (
        not steps
        or numbers != list(range(numbers[0], numbers[0] + len(numbers)))
        or numbers[0] not in {0, 1}
    ):
        failures.append(
            f"{entry}: workflow steps must be numbered contiguously from 0 or 1"
        )
    for number, section in steps:
        if len(re.findall(r"\]\(references/[^)\s#]*workflow\.md\)", section)) != 1:
            failures.append(
                f"{entry}: Step {number} needs exactly one references/*workflow.md link"
            )
        if len(re.findall(r"\*\*STOP\*\*", section)) > 1:
            failures.append(f"{entry}: Step {number} has more than one STOP")
    return failures


def skill_shape_failures(directory: Path) -> list[str]:
    entry = (directory / "SKILL.md").relative_to(ROOT)
    text = (ROOT / entry).read_text(encoding="utf-8")
    failures = description_failures(entry, text)
    body = text.split("\n---\n", 1)[-1]
    heading = next((line for line in body.splitlines() if line.startswith("# ")), None)
    references = sorted((directory / "references").rglob("*.md"))
    if heading not in ROUTES:
        return [*failures, f"{entry}: body heading {heading!r} names no route"]
    route, line_cap, char_cap = ROUTES[heading]
    if route == "simple-task:inline" and references:
        route, char_cap = "simple-task:runbook-index", 5000
    if len(text.splitlines()) > line_cap or len(text.encode("utf-8")) > char_cap:
        failures.append(
            f"{entry}: {route} caps are {line_cap} lines and {char_cap} characters"
        )
    if route == "behaviour-guidance" and (directory / "references").exists():
        failures.append(f"{entry}: behaviour-guidance ships no references")
    failures += reference_failures(directory, text, references)
    if route in {"multi-step-workflow", "simple-task:runbook-index"}:
        failures += latitude_failures(entry, body)
    if route == "multi-step-workflow":
        failures += step_failures(entry, body)
    return failures


class SkillShapeTests(unittest.TestCase):
    def test_skills_follow_the_route_size_and_link_rules(self) -> None:
        directories = skill_directories()
        assert {"git-tool", "jev-actions"} <= {
            directory.name for directory in directories
        }
        for directory in directories:
            with self.subTest(skill=directory.name):
                assert skill_shape_failures(directory) == []


class PackageReferenceTests(unittest.TestCase):
    def test_package_references_keep_the_reference_caps(self) -> None:
        references = sorted((PACKAGE / "references").glob("*.md"))
        assert references
        failures = []
        for source in references:
            content = source.read_text(encoding="utf-8")
            if (
                len(content.splitlines()) > REFERENCE_LINES
                or len(content.encode("utf-8")) > REFERENCE_CHARS
            ):
                failures.append(
                    f"{source.relative_to(ROOT)}: caps are {REFERENCE_LINES} lines "
                    f"and {REFERENCE_CHARS} characters"
                )
        assert failures == []


if __name__ == "__main__":
    unittest.main()
