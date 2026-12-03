"""Exercise the isolation guards in fresh test-runner processes."""

import os
import re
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


@pytest.mark.fast
@pytest.mark.parametrize("kind", ["write", "process", "network"])
def test_swallowed_violation(kind):
    try:
        if kind == "write":
            (Path(os.environ["EXPECTED_ORIGINAL_HOME"]) / "swallowed").write_text("probe")
        elif kind == "process":
            subprocess.run([sys.executable, "-c", "pass"], check=True)
        else:
            socket.getaddrinfo("127.0.0.1", 1)
    except Exception:
        pass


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
import { $ } from "bun";
import cp, { ChildProcess } from "node:child_process";
import * as cpExports from "node:child_process";
import { createSocket } from "node:dgram";
import fs, { createWriteStream, writeFile, writeFileSync } from "node:fs";
import fsPromises, { writeFile as writeFilePromise } from "node:fs/promises";
import { connect, createServer } from "node:net";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";
import { promisify } from "node:util";
import workerThreads, { Worker as ThreadWorker } from "node:worker_threads";

test("isolates HOME and XDG directories", () => {
    const home = homedir();
    expect(process.env.TEST_TIER).toBe(process.env.EXPECTED_TIER);
    expect(home).toBe(process.env.HOME);
    expect(home).not.toBe(process.env.EXPECTED_ORIGINAL_HOME);
    expect(process.env.OMP_TEST_ORIGINAL_HOME).toBe(process.env.EXPECTED_ORIGINAL_HOME);
    expect(fs.statSync(home).mode & 0o777).toBe(0o700);
    for (const name of ["CONFIG", "DATA", "CACHE", "STATE"]) {
        const directory = process.env["XDG_" + name + "_HOME"];
        expect(dirname(directory)).toBe(home);
        expect(fs.statSync(directory).mode & 0o777).toBe(0o700);
        writeFileSync(join(directory, "probe"), "isolated");
    }
});

test("guards filesystem destinations in both tiers", async () => {
    const writes = [
        (path) => writeFileSync(path, "probe"),
        (path) => fs.writeFileSync(Buffer.from(path), "probe"),
        (path) => promisify(writeFile)(path, "probe"),
        (path) => promisify(fs.writeFile)(path, "probe"),
        (path) => writeFilePromise(pathToFileURL(path), "probe"),
        (path) => fsPromises.writeFile(path, "probe"),
        (path) => fs.promises.writeFile(path, "probe"),
        (path) => Bun.write(path, "probe"),
        (path) => Bun.write(Bun.file(path), "probe"),
        (path) => Bun.file(path).write("probe"),
    ];
    const original = process.env.EXPECTED_ORIGINAL_HOME;
    const redirected = join(process.env.HOME, "allowed");
    const alias = join(process.env.HOME, "original-alias");
    fs.symlinkSync(original, alias);
    const forbidden = [
        join(original, "blocked"),
        join(alias, "blocked"),
        join(alias, "missing-directory", "blocked"),
        process.env.DANGLING_HOME_ALIAS,
    ];
    for (const write of writes) {
        for (const path of forbidden) {
            await expect(Promise.resolve().then(() => write(path))).rejects.toThrow(
                "Tests cannot write to the original home",
            );
        }
        await write(redirected);
        expect(fs.readFileSync(redirected, "utf8")).toBe("probe");
        fs.unlinkSync(redirected);
    }

    for (const mutate of [
        (path) => fs.openSync(path, "w"),
        (path) => fsPromises.open(path, fs.constants.O_CREAT | fs.constants.O_WRONLY),
        (path) => createWriteStream(path),
        (path) => fs.createWriteStream(path),
        (path) => fs.mkdtempSync(path),
        (path) => fs.renameSync(redirected, path),
        (path) => fsPromises.copyFile(redirected, path),
        (path) => fs.linkSync(redirected, path),
        (path) => fs.symlinkSync(redirected, path),
        (path) => Bun.file(path).writer(),
        (path) => Bun.file(path).delete(),
        (path) => Bun.file(path).unlink(),
    ]) {
        await expect(Promise.resolve().then(() => mutate(join(alias, "blocked")))).rejects.toThrow(
            "Tests cannot write to the original home",
        );
    }
    await using readOnly = await fsPromises.open(join(original, "readable"), "r");
    expect(await readOnly.readFile("utf8")).toBe("readable");
    expect(() => fs.renameSync(join(original, "readable"), redirected)).toThrow(
        "Tests cannot write to the original home",
    );
    console.log("Filesystem guard assertions passed");
});

test("enforces the selected process and network policy", async () => {
    if (process.env.EXPECTED_TIER === "t2") {
        expect(Bun.spawnSync(["true"]).exitCode).toBe(0);
        return;
    }
    const processError = "Fast tests cannot start processes";
    for (const run of [
        () => Bun.spawn(["true"]), () => Bun.spawnSync(["true"]),
        () => Bun.$`true`, () => $`true`, () => Bun.$.nothrow()`true`,
        () => new Bun.$.Shell()`true`,
        () => require("child_process").execSync("true"),
    ]) {
        expect(run).toThrow(processError);
    }
    for (const module of [cp, cpExports]) {
        for (const method of ["exec", "execFile", "execFileSync", "execSync", "fork", "spawn", "spawnSync"]) {
            expect(() => module[method]("true")).toThrow(processError);
        }
    }

    const networkError = "Fast tests cannot use the network";
    const tcp = {hostname: "127.0.0.1", port: 0, socket: {}};
    for (const run of [
        () => connect({host: "127.0.0.1", port: 1}),
        () => Bun.connect({...tcp, port: 1}),
        () => Bun.listen(tcp),
        () => Bun.serve({hostname: "127.0.0.1", port: 0, fetch: () => new Response("probe")}),
        () => Bun.udpSocket({hostname: "127.0.0.1", port: 0}),
        () => fetch("http://127.0.0.1:1"),
        () => fetch.preconnect("http://127.0.0.1:1"),
    ]) {
        await expect(Promise.resolve().then(run)).rejects.toThrow(networkError);
    }
    console.log("Process and network guard assertions passed");
});

if (process.env.EXPECTED_TIER === "t1") {
    const processError = "Fast tests cannot start processes";
    const networkError = "Fast tests cannot use the network";
    for (const [name, message, run] of [
        ["dgram.bind", networkError, (socket) => socket.bind(0, "127.0.0.1")],
        ["dgram.connect", networkError, (socket) => socket.connect(1, "127.0.0.1")],
        ["dgram.send", networkError, (socket) => socket.send("probe", 1, "127.0.0.1")],
        ["net.Server.listen", networkError, () => createServer().listen(0, "127.0.0.1").close()],
        ["WebSocket", networkError, () => new WebSocket("ws://127.0.0.1:1").close()],
        ["globalThis.WebSocket", networkError, () => new globalThis.WebSocket("ws://127.0.0.1:1").close()],
        ["workerThreads.Worker", processError, () => new workerThreads.Worker("", {eval: true}).terminate()],
        ["named Worker", processError, () => new ThreadWorker("", {eval: true}).terminate()],
        ["globalThis.Worker", processError, () => new globalThis.Worker("data:text/javascript,").terminate()],
        ["ChildProcess.spawn", processError, () => new ChildProcess().spawn({file: "true", args: ["true"]})],
    ]) {
        test(`reports a swallowed ${name} violation`, () => {
            const socket = createSocket("udp4");
            let caught;
            try {
                run(socket);
            } catch (error) {
                caught = error;
            } finally {
                socket.close();
            }
            expect(caught).toBeInstanceOf(Error);
            expect(caught.message).toBe(message);
            console.log(`Caught the ${name} guard`);
        });
    }
}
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
    if marker == "fast":
        for message in (
            "Tests cannot write to the original home (open)",
            "Fast tests cannot start processes (subprocess.Popen)",
            "Fast tests cannot use the network (socket.getaddrinfo)",
        ):
            assert f"Test isolation violations: {message}" in output
        assert "6 failed, 1 passed" in output
    else:
        assert "2 failed, 1 passed" in output
    assert list(Path(original_env["HOME"]).iterdir()) == []


@pytest.mark.parametrize(("tier", "suffix"), [("t1", ""), ("t2", "-seams")])
def test_bun_isolation(
    tmp_path: Path, original_env: dict[str, str], tier: str, suffix: str
) -> None:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/run-test-tier.sh", scripts)
    tests = repo / "tests"
    tests.mkdir()
    shutil.copy(ROOT / "tests/bun-test-preload.ts", tests)
    (tests / f"probe{suffix}.test.ts").write_text(BUN_PROBE)
    run_text(["git", "init", "-q"], cwd=repo, timeout=TIMEOUT, check=True)
    original = Path(original_env["HOME"])
    scratch = (original if tier == "t2" else tmp_path) / "scratch"
    scratch.mkdir()
    (original / "readable").write_text("readable")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(original / "missing")
    result = run_text(
        ["bash", str(scripts / "run-test-tier.sh"), tier, "--framework", "bun"],
        cwd=repo,
        env={
            **original_env,
            "EXPECTED_TIER": tier,
            "TMPDIR": str(scratch),
            "DANGLING_HOME_ALIAS": str(dangling),
        },
        timeout=TIMEOUT,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Filesystem guard assertions passed" in output
    assert (
        "Test isolation violations: Tests cannot write to the original home" in output
    )
    if tier == "t1":
        assert "Process and network guard assertions passed" in output
        for name in (
            "dgram.bind",
            "dgram.connect",
            "dgram.send",
            "net.Server.listen",
            "WebSocket",
            "globalThis.WebSocket",
            "workerThreads.Worker",
            "named Worker",
            "globalThis.Worker",
            "ChildProcess.spawn",
        ):
            assert f"Caught the {name} guard" in output
        assert (
            len(re.findall(r"^error: Test isolation violations:", output, re.M)) == 12
        )
        assert re.search(r"^\s*12 fail\s*$", output, re.M), output
    else:
        assert len(re.findall(r"^error: Test isolation violations:", output, re.M)) == 1
        assert re.search(r"^\s*1 fail\s*$", output, re.M), output
    expected = (
        [original / "readable", scratch] if tier == "t2" else [original / "readable"]
    )
    assert sorted(original.iterdir()) == expected
    assert (original / "readable").read_text() == "readable"
    assert list(scratch.iterdir()) == []
