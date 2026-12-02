import json
import platform
import re
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]


def test_nuc_sync_uses_the_repo_bun_pin() -> None:
    package_manager = json.loads((ROOT / "package.json").read_text())["packageManager"]
    assert package_manager.startswith("bun@")
    bun = package_manager.removeprefix("bun@")
    script = (ROOT / "scripts/omp_config_sync.py").read_text()
    [sync_pin] = re.findall(r'^BUN_VERSION = "([^"]+)"$', script, re.M)
    assert sync_pin == bun
    unit = (ROOT / "scripts/systemd/omp-config-pull.service").read_text()
    [service_pin] = re.findall(r"/mise/installs/bun/([^/]+)/bin:", unit)
    assert service_pin == bun


def test_dependabot_tracks_the_root_bun_dependencies() -> None:
    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    assert [
        (entry["package-ecosystem"], entry["directory"]) for entry in config["updates"]
    ] == [("bun", "/")]


def test_the_locked_environment_runs_the_pinned_interpreter() -> None:
    assert platform.python_version() == (ROOT / ".python-version").read_text().strip()
