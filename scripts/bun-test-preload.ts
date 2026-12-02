import { spyOn } from "bun:test";
import childProcess, * as childProcessExports from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

const runnerHome = process.env["OMP_TEST_HOME"];
const home = runnerHome ?? mkdtempSync(join(tmpdir(), "omp-bun-"));
if (runnerHome === undefined) {
	process.once("exit", () => rmSync(home, { recursive: true, force: true }));
}
process.env["HOME"] = home;
for (const name of ["CONFIG", "DATA", "CACHE", "STATE"]) {
	const directory = join(home, name.toLowerCase());
	mkdirSync(directory, { recursive: true, mode: 0o700 });
	process.env[`XDG_${name}_HOME`] = directory;
}

function blockProcess(): never {
	throw new Error("Fast tests cannot start processes");
}

function blockNetwork(): never {
	throw new Error("Fast tests cannot use the network");
}

if (process.env["TEST_TIER"] === "t1") {
	Bun.spawn = blockProcess;
	Bun.spawnSync = blockProcess;
	Bun.connect = blockNetwork;
	Socket.prototype.connect = blockNetwork;
	Object.assign(globalThis, { fetch: () => Promise.reject(new Error("Fast tests cannot use the network")) });

	// Bun exposes separate named exports and a default/CommonJS object for this builtin.
	for (const name of ["exec", "execFile", "execFileSync", "execSync", "fork", "spawn", "spawnSync"] as const) {
		Object.assign(childProcess, { [name]: blockProcess });
		spyOn(childProcessExports, name).mockImplementation(blockProcess);
	}
}
