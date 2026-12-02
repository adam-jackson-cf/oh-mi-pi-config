from __future__ import annotations

from pathlib import Path

import pytest
from test_toolchain_parity import LOCK, MAKEFILE, PYPROJECT

from guardrails.commands.toolchain import parity
from guardrails.host.process import run_text

pytestmark = pytest.mark.seam


def test_repo_paths_filters_git_ignored_files(tmp_path: Path) -> None:
    run_text(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    (tmp_path / ".gitignore").write_text("ignored.mk\n")
    (tmp_path / "ignored.mk").write_text(
        MAKEFILE.replace("--all-extras", "--extra dev")
    )
    (tmp_path / "Makefile").write_text(MAKEFILE)
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / "uv.lock").write_text(LOCK)
    options = {
        "uv": {
            "project": "pyproject.toml",
            "lock": "uv.lock",
            "installer_sources": ["Makefile", "*.mk"],
            "exact_uv_pin": True,
        }
    }
    config = {"checkers": {"toolchain_parity": options}}
    assert parity.run(tmp_path, config, []) == []
    (tmp_path / ".gitignore").unlink()
    assert any(
        finding.path.startswith("ignored.mk:")
        and finding.rule_id == "PARITY.dependency-inventory"
        for finding in parity.run(tmp_path, config, [])
    )


def test_node_version_probes_the_installed_runtime(tmp_path: Path) -> None:
    version = parity.node_version(tmp_path)
    assert version is not None
    assert len(version.split(".")) == 3
    assert parity.node_version(tmp_path / "missing") is None
