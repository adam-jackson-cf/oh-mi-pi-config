import json
import platform
import re
import tomllib
import unittest
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "agent/extensions/agent-rails/references"
CATALOGUE = ROOT / "agent/extensions/agent-rails/engine/data/guardrail-rules.json"
JUDGMENTS = ROOT / "agent/extensions/agent-rails/judgments"
RULES = ROOT / "agent/extensions/agent-rails/rules"
THRESHOLDS = JUDGMENTS / "structure-naming/thresholds.json"
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
QUESTION = re.compile(r"^question: >-\n((?:  \S.*\n?)+)", re.M)


def rule_question(name: str) -> str:
    path = RULES / f"{name}.md"
    assert path.is_file(), path
    frontmatter = FRONTMATTER.match(path.read_text(encoding="utf-8"))
    assert frontmatter, path
    question = QUESTION.search(frontmatter.group(1))
    assert question, path
    return " ".join(line.strip() for line in question.group(1).splitlines())


class DeliveryPolicyTests(unittest.TestCase):
    def test_structure_guidance_holds_only_what_no_rule_or_judgment_decides(
        self,
    ) -> None:
        catalogue = json.loads(CATALOGUE.read_text(encoding="utf-8"))
        decisions = json.loads(THRESHOLDS.read_text(encoding="utf-8"))["decisions"]
        names = {row["id"] for row in catalogue["rules"]} | set(decisions)
        text = (POLICY / "structure-and-naming.md").read_text(encoding="utf-8")
        lines = [line for line in text.splitlines() if line.startswith("- ")]
        assert lines
        for line in lines:
            with self.subTest(line=line):
                assert [name for name in names if name in line] == []

    def test_judged_rules_carry_their_guidance_and_question(self) -> None:
        names = sorted(path.stem for path in RULES.glob("*.md"))
        assert names
        for name in names:
            with self.subTest(rule=name):
                assert "?" in rule_question(name)
                text = (RULES / f"{name}.md").read_text(encoding="utf-8")
                assert "skill://" not in text

    def test_style_lists_have_one_canonical_data_home(self) -> None:
        style_path = CATALOGUE.with_name("house-style.json")
        house_style = json.loads(style_path.read_text(encoding="utf-8"))
        text = (POLICY / "structure-and-naming.md").read_text(encoding="utf-8")
        assert [
            word for word in house_style["banned_words"] if f"`{word}`" in text
        ] == []
        local = [
            source["source"].removeprefix("oh-mi-pi-config ")
            for source in house_style["sources"]
            if source["source"].startswith("oh-mi-pi-config agent/")
        ]
        assert len(local) == 1
        for path in local:
            assert (ROOT / path).is_file(), path


def test_the_gate_image_and_fallback_workflow_use_the_repo_toolchain() -> None:
    bun = json.loads((ROOT / "package.json").read_text())[
        "packageManager"
    ].removeprefix("bun@")
    installer = (ROOT / "scripts/install-quality-gates.sh").read_text()
    [go] = re.findall(r"^go_version=(\S+)$", installer, re.M)
    python = (ROOT / ".python-version").read_text().strip()
    uv = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"][
        "required-version"
    ].removeprefix("==")
    image = (ROOT / ".devcontainer/Containerfile").read_text()
    assert f"FROM docker.io/oven/bun:{bun}@" in image
    assert f"/go{go}.linux-" in image
    assert f"uv=={uv}" in image
    assert f"uv python install {python}" in image

    workflow = yaml.load(
        (ROOT / ".github/workflows/ci-quality-gates.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    triggers = workflow["on"]
    assert {"pull_request", "workflow_dispatch", "schedule"} <= triggers.keys()
    assert "synchronize" in triggers["pull_request"]["types"]
    assert "ready_for_review" in triggers["pull_request"]["types"]
    assert all(entry["cron"].strip() for entry in triggers["schedule"])
    job = workflow["jobs"]["quality-gates"]
    assert "github.event.pull_request.draft" in job["if"]
    actions = {
        step["uses"].split("@")[0]: step.get("with", {})
        for step in job["steps"]
        if "uses" in step
    }
    assert actions["oven-sh/setup-bun"]["bun-version"] == bun
    assert actions["astral-sh/setup-uv"]["version"] == uv
    assert actions["astral-sh/setup-uv"]["enable-cache"] == "true"
    assert actions["actions/setup-go"]["go-version"] == go
    assert actions["actions/cache"]["path"] == "~/.bun/install/cache"
    assert {row["run"] for row in job["strategy"]["matrix"]["include"]} == {
        "bash scripts/audit-dependencies.sh",
        "bash scripts/run-ci-quality-gates.sh",
    }


def test_every_clone_setup_installs_the_quality_gates() -> None:
    devcontainer = json.loads((ROOT / ".devcontainer/devcontainer.json").read_text())
    workflow = yaml.load(
        (ROOT / ".github/workflows/ci-quality-gates.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    installer = "bash scripts/install-quality-gates.sh"
    assert devcontainer["postCreateCommand"] == installer
    assert [
        step.get("run") for step in workflow["jobs"]["quality-gates"]["steps"]
    ].count(installer) == 1


def test_the_locked_environment_runs_the_pinned_interpreter() -> None:
    assert platform.python_version() == (ROOT / ".python-version").read_text().strip()
