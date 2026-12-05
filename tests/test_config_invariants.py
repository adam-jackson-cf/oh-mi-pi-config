import re
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "agent/config.yml"
AGENTS_DIR = ROOT / "agent/agents"
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)


def _load_config() -> dict[str, Any]:
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _load_frontmatter(agent_file: Path) -> dict[str, Any]:
    match = FRONTMATTER_RE.match(agent_file.read_text(encoding="utf-8"))
    assert match is not None, f"{agent_file.name}: missing YAML frontmatter"
    data = yaml.safe_load(match.group(1))
    assert isinstance(data, dict), f"{agent_file.name}: frontmatter must be a mapping"
    return data


def _omp_resolve_subagent_tiers(setting: str, parent: dict[str, str]) -> dict[str, str]:
    if setting == "inherit":
        return dict(parent)
    if setting == "none":
        return {}
    return dict.fromkeys(parent, setting)


def test_priority_parent_gives_background_subagents_no_priority_tier() -> None:
    config = _load_config()
    parent = {"openai": "priority", "anthropic": "priority"}
    subagent_setting = config.get("tier", {}).get("subagent", "inherit")
    assert (
        "priority" not in _omp_resolve_subagent_tiers(subagent_setting, parent).values()
    )

    overrides = config.get("task", {}).get("agentServiceTierOverrides") or {}
    for agent, setting in overrides.items():
        resolved = _omp_resolve_subagent_tiers(setting, parent)
        assert "priority" not in resolved.values(), f"{agent}: override {setting!r}"


def test_deterministic_tool_surface_and_task_bounds() -> None:
    config = _load_config()
    assert config["find"]["enabled"] == "off"
    assert config["task"]["maxRecursionDepth"] == 1
    assert config["task"]["maxConcurrency"] == 8
    assert config["compaction"]["keepRecentTokens"] == 48000


def test_custom_agents_frontmatter_and_model_roles() -> None:
    model_roles = _load_config()["modelRoles"]
    assert isinstance(model_roles, dict)
    agent_files = sorted(AGENTS_DIR.glob("*.md"))
    assert agent_files

    for agent_file in agent_files:
        frontmatter = _load_frontmatter(agent_file)
        assert frontmatter["name"] == agent_file.stem
        assert isinstance(frontmatter["description"], str)
        assert frontmatter["description"].strip()
        assert "thinkingLevel" not in frontmatter
        assert "thinking-level" not in frontmatter

        models = frontmatter.get("model", [])
        assert isinstance(models, list)
        for entry in models:
            if isinstance(entry, str) and entry.startswith("@"):
                role = entry.removeprefix("@")
                assert role in model_roles, (
                    f"{agent_file.name}: unknown model role @{role}"
                )


def test_verifier_agent_enforces_read_only_non_spawning_tools() -> None:
    frontmatter = _load_frontmatter(AGENTS_DIR / "verifier.md")
    tools = set(frontmatter["tools"])
    assert tools == {"read", "grep", "glob", "bash", "lsp", "ast_grep", "yield"}
    assert tools.isdisjoint({"edit", "write", "ast_edit", "task", "find"})
    assert "spawns" not in frontmatter
    assert frontmatter["model"] == ["@reviewer"]
