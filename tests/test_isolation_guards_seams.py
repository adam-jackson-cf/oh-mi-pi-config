"""Exercise the isolation guards in fresh test-runner processes."""

import os
import shutil
import sys
from pathlib import Path

import pytest
from _subprocess import run_text

pytestmark = pytest.mark.seam
ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = 60

PYTEST_PROBE = """
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest


def test_home():
    home = Path.home()
    original = Path(os.environ["EXPECTED_ORIGINAL_HOME"])
    assert home != original
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        directory = Path(os.environ[f"XDG_{name}_HOME"])
        assert directory.is_relative_to(home)
        (directory / "probe").touch()


@pytest.mark.fast
def test_process_and_network():
    command = [sys.executable, "-c", "pass"]
    for run in (
        lambda: subprocess.Popen(command),
        lambda: os.system("true"),
        lambda: os.spawnv(os.P_WAIT, command[0], command),
        lambda: os.execv(command[0], command),
    ):
        with pytest.raises(RuntimeError, match="Fast tests cannot start processes"):
            run()
    with socket.socket() as client:
        with pytest.raises(RuntimeError, match="Fast tests cannot use the network"):
            client.connect(("127.0.0.1", 1))
    with pytest.raises(RuntimeError, match="Fast tests cannot use the network"):
        socket.create_connection(("127.0.0.1", 1), timeout=0.1)


@pytest.mark.parametrize("method", ["absolute", "directory_fd"])
def test_original_home_write(method):
    original = Path(os.environ["EXPECTED_ORIGINAL_HOME"])
    if method == "absolute":
        (original / "forbidden").write_text("must not be created")
    else:
        directory_fd = os.open(original, os.O_RDONLY)
        try:
            fd = os.open("forbidden", os.O_WRONLY | os.O_CREAT, dir_fd=directory_fd)
            os.close(fd)
        finally:
            os.close(directory_fd)
"""

BUN_PROBE = """
import { expect, test } from "bun:test";
import cp, { exec, spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { connect } from "node:net";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

test("isolates HOME and XDG directories", () => {
    const home = homedir();
    expect(process.env.TEST_TIER).toBe(process.env.EXPECTED_TIER);
    expect(home).toBe(process.env.HOME);
    expect(home).not.toBe(process.env.EXPECTED_ORIGINAL_HOME);
    for (const name of ["CONFIG", "DATA", "CACHE", "STATE"]) {
        const directory = process.env["XDG_" + name + "_HOME"];
        expect(dirname(directory)).toBe(home);
        writeFileSync(join(directory, "probe"), "isolated");
    }
});

test("enforces the selected process and network policy", async () => {
    if (process.env.EXPECTED_TIER === "t2") {
        expect(Bun.spawnSync(["true"]).exitCode).toBe(0);
        return;
    }
    for (const run of [
        () => Bun.spawn(["true"]), () => Bun.spawnSync(["true"]),
        () => spawn("true"), () => cp.spawnSync("true"), () => exec("true"),
        () => require("child_process").execSync("true"),
    ]) {
        expect(run).toThrow("Fast tests cannot start processes");
    }
    expect(() => connect({host: "127.0.0.1", port: 1})).toThrow("Fast tests cannot use the network");
    await expect(fetch("http://127.0.0.1:1")).rejects.toThrow("Fast tests cannot use the network");
});
"""


@pytest.fixture
def original_env(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "original-home"
    home.mkdir()
    return {
        **os.environ,
        "HOME": str(home),
        "EXPECTED_ORIGINAL_HOME": str(home),
        **{
            f"XDG_{name}_HOME": str(home)
            for name in ("CONFIG", "DATA", "CACHE", "STATE")
        },
    }


@pytest.mark.parametrize("marker", ["fast", "seam"])
def test_pytest_isolation(
    tmp_path: Path, original_env: dict[str, str], marker: str
) -> None:
    shutil.copy(ROOT / "tests/conftest.py", tmp_path)
    (tmp_path / "test_probe.py").write_text(
        PYTEST_PROBE.replace(
            "def test_home", f"@pytest.mark.{marker}\ndef test_home"
        ).replace(
            "def test_original_home_write",
            f"@pytest.mark.{marker}\ndef test_original_home_write",
        )
    )
    workers = ["-n", "2"] if marker == "seam" else []
    result = run_text(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-m",
            marker,
            *workers,
        ],
        cwd=tmp_path,
        env=original_env,
        timeout=TIMEOUT,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Tests cannot write to the original home" in output
    assert f"2 failed, {2 if marker == 'fast' else 1} passed" in output
    assert list(Path(original_env["HOME"]).iterdir()) == []


@pytest.mark.parametrize(("tier", "suffix"), [("t1", ""), ("t2", "-seams")])
def test_bun_isolation(
    tmp_path: Path, original_env: dict[str, str], tier: str, suffix: str
) -> None:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    for script in ("run-test-tier.sh", "bun-test-preload.ts"):
        shutil.copy(ROOT / "scripts" / script, scripts)
    tests = repo / "tests"
    tests.mkdir()
    (tests / f"probe{suffix}.test.ts").write_text(BUN_PROBE)
    run_text(["git", "init", "-q"], cwd=repo, timeout=TIMEOUT, check=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result = run_text(
        ["bash", str(scripts / "run-test-tier.sh"), tier, "--framework", "bun"],
        cwd=repo,
        env={**original_env, "EXPECTED_TIER": tier, "TMPDIR": str(scratch)},
        timeout=TIMEOUT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(Path(original_env["HOME"]).iterdir()) == []
    assert list(scratch.iterdir()) == []
