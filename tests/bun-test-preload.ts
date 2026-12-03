import { afterEach, beforeEach, spyOn } from "bun:test";
import childProcess, * as childProcessExports from "node:child_process";
import { Socket as DatagramSocket } from "node:dgram";
import fs, * as fsExports from "node:fs";
import fsPromises, * as fsPromisesExports from "node:fs/promises";
import { Server, Socket } from "node:net";
import { homedir, tmpdir, userInfo } from "node:os";
import { basename, dirname, isAbsolute, join, sep } from "node:path";
import { fileURLToPath } from "node:url";
import workerThreads, * as workerThreadExports from "node:worker_threads";

const violations: string[] = [];

beforeEach(() => {
	violations.length = 0;
});

afterEach(() => {
	if (violations.length === 0) return;
	const entries = violations.splice(0);
	throw new Error(`Test isolation violations: ${entries.join("; ")}`);
});

function isolationError(message: string): Error {
	violations.push(message);
	return new Error(message);
}

const originalHome = process.env["OMP_TEST_ORIGINAL_HOME"] ?? homedir();
const runnerHome = process.env["OMP_TEST_HOME"];
const home = runnerHome ?? fs.mkdtempSync(join(tmpdir(), "omp-bun-"));
if (runnerHome === undefined) {
	process.once("exit", () => fs.rmSync(home, { recursive: true, force: true }));
}
process.env["HOME"] = home;
for (const name of ["CONFIG", "DATA", "CACHE", "STATE"]) {
	const directory = join(home, name.toLowerCase());
	fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
	process.env[`XDG_${name}_HOME`] = directory;
}

function missing(error: Error): boolean {
	return "code" in error && error.code === "ENOENT";
}

function absolute(path: string, directory = process.cwd()): string {
	return isAbsolute(path) ? path : `${directory}${sep}${path}`;
}

function canonical(path: string, links = new Set<string>()): string {
	try {
		return fs.realpathSync.native(path);
	} catch (error) {
		if (!(error instanceof Error) || !missing(error)) throw error;
	}

	const parent = canonical(dirname(path), links);
	const entry = join(parent, basename(path));
	const stat = fs.lstatSync(entry, { throwIfNoEntry: false });
	if (!stat?.isSymbolicLink()) return entry;
	if (links.has(entry)) throw new Error("Cannot resolve a symbolic link loop");
	links.add(entry);
	try {
		return canonical(absolute(fs.readlinkSync(entry), parent), links);
	} finally {
		links.delete(entry);
	}
}

const protectedHomes = [originalHome, userInfo().homedir].map((path) => canonical(absolute(path)));
const isolatedHome = canonical(absolute(home));

function inside(path: string, root: string): boolean {
	return path === root || path.startsWith(root.endsWith(sep) ? root : root + sep);
}

type PathValue = string | URL | ArrayBufferLike | ArrayBufferView | number | Blob;

function pathText(value: PathValue | undefined): string | undefined {
	// These APIs accept several native path representations plus file descriptors.
	// oxlint-disable-next-line anti-slop/no-runtime-typeof
	if (typeof value === "string") return value;
	if (value instanceof URL) return fileURLToPath(value);
	if (ArrayBuffer.isView(value)) return new TextDecoder().decode(value);
	if (value instanceof ArrayBuffer || value instanceof SharedArrayBuffer) {
		return new TextDecoder().decode(value);
	}
	if (value instanceof Blob && "name" in value) return String(value.name ?? "");
	return undefined;
}

function checkPath(value: PathValue | undefined, suffix = ""): void {
	const text = pathText(value);
	if (!text) return;
	const path = absolute(text + suffix).replace(/\/+$/, "") || sep;
	const target = canonical(path);
	const entry = join(canonical(dirname(path)), basename(path));
	for (const candidate of [target, entry]) {
		if (!inside(candidate, isolatedHome) && protectedHomes.some((root) => inside(candidate, root))) {
			throw isolationError(`Tests cannot write to the original home (${candidate})`);
		}
	}
}

const writeFlags = fs.constants.O_WRONLY | fs.constants.O_RDWR | fs.constants.O_CREAT |
	fs.constants.O_TRUNC | fs.constants.O_APPEND;

function opensForWrite(flags: PathValue | undefined): boolean {
	// oxlint-disable-next-line anti-slop/no-runtime-typeof
	if (typeof flags === "number") return (flags & writeFlags) !== 0;
	// oxlint-disable-next-line anti-slop/no-runtime-typeof
	return typeof flags === "string" && /[wa+]/.test(flags);
}

type WriteCheck = (path?: PathValue, second?: PathValue) => void;

function guard<Operation extends (...args: never[]) => void>(
	operation: Operation,
	check: WriteCheck,
	reject = false,
): Operation {
	return new Proxy(operation, {
		apply(target, receiver, args: [PathValue?, PathValue?]) {
			try {
				check(args[0], args[1]);
			} catch (error) {
				if (reject) return Promise.reject(error);
				throw error;
			}
			return Function.prototype.apply.call(target, receiver, args);
		},
	});
}

const checkFirst: WriteCheck = (path) => checkPath(path);
const checkDestination: WriteCheck = (_, destination) => checkPath(destination);
const checkBoth: WriteCheck = (source, destination) => {
	checkPath(source);
	checkPath(destination);
};
const checkOpen: WriteCheck = (path, flags) => {
	if (opensForWrite(flags)) checkPath(path);
};
const checkTempPrefix: WriteCheck = (prefix) => checkPath(prefix, "XXXXXX");

function installFsGuards(): void {
	const paths = [
		"writeFile", "appendFile", "truncate", "mkdir", "rm", "rmdir", "unlink",
		"chmod", "chown", "utimes", "lchmod", "lchown", "lutimes",
	] as const;
	const operations = [
		...paths.map((name) => [name, checkFirst] as const),
		["mkdtemp", checkTempPrefix],
		["rename", checkBoth],
		["link", checkBoth],
		["copyFile", checkDestination],
		["cp", checkDestination],
		["symlink", checkDestination],
		["open", checkOpen],
	] as const;
	for (const [name, check] of operations) {
		const syncName = `${name}Sync` as const;
		// Some fs methods are absent at runtime on platforms that do not support them.
		// oxlint-disable-next-line anti-slop/no-runtime-typeof
		if (typeof fs[name] === "function") {
			const asyncGuard = guard(fs[name], check);
			spyOn(fsExports, name).mockImplementation(asyncGuard);
			Object.assign(fs, { [name]: asyncGuard });
		}
		// oxlint-disable-next-line anti-slop/no-runtime-typeof
		if (typeof fs[syncName] === "function") {
			const syncGuard = guard(fs[syncName], check);
			spyOn(fsExports, syncName).mockImplementation(syncGuard);
			Object.assign(fs, { [syncName]: syncGuard });
		}
		// oxlint-disable-next-line anti-slop/no-runtime-typeof
		if (typeof fsPromises[name] === "function") {
			const promiseGuard = guard(fsPromises[name], check, true);
			spyOn(fsPromisesExports, name).mockImplementation(promiseGuard);
			Object.assign(fsPromises, { [name]: promiseGuard });
		}
	}
	const streamGuard = guard(fs.createWriteStream, checkFirst);
	spyOn(fsExports, "createWriteStream").mockImplementation(streamGuard);
	fs.createWriteStream = streamGuard;
}

function installBunFileGuards(): void {
	Bun.write = guard(Bun.write, checkFirst, true);
	const file = Bun.file(home);
	const { write, writer, delete: deleteFile, unlink } = file;
	// BunFile methods live on Blob.prototype, including for files returned by slice().
	Object.assign(Blob.prototype, {
		async write(this: Bun.BunFile, ...args: Parameters<typeof write>) {
			checkPath(this.name);
			return write.apply(this, args);
		},
		writer(this: Bun.BunFile, ...args: Parameters<typeof writer>) {
			checkPath(this.name);
			return writer.apply(this, args);
		},
		async delete(this: Bun.BunFile) {
			checkPath(this.name);
			return deleteFile.call(this);
		},
		async unlink(this: Bun.BunFile) {
			checkPath(this.name);
			return unlink.call(this);
		},
	});
}

function blockProcess(): never {
	throw isolationError("Fast tests cannot start processes");
}

function blockNetwork(): never {
	throw isolationError("Fast tests cannot use the network");
}

function installFastGuards(): void {
	Bun.spawn = blockProcess;
	Bun.spawnSync = blockProcess;
	const shell = Bun.$;
	const blockedShell = Object.assign(() => blockProcess(), shell, {
		Shell: new Proxy(shell.Shell, { construct: blockProcess }),
		cwd: () => blockedShell,
		env: () => blockedShell,
		nothrow: () => blockedShell,
		throws: () => blockedShell,
	});
	Bun.$ = blockedShell;
	Bun.connect = blockNetwork;
	Bun.listen = blockNetwork;
	Bun.serve = blockNetwork;
	Bun.udpSocket = blockNetwork;
	Socket.prototype.connect = blockNetwork;
	Server.prototype.listen = blockNetwork;
	DatagramSocket.prototype.bind = blockNetwork;
	DatagramSocket.prototype.connect = blockNetwork;
	DatagramSocket.prototype.send = blockNetwork;
	globalThis.WebSocket = new Proxy(globalThis.WebSocket, { construct: blockNetwork });
	globalThis.fetch = Object.assign(async () => blockNetwork(), { preconnect: blockNetwork });

	const childPrototype = childProcess.ChildProcess.prototype;
	// The low-level spawn method is available at runtime but absent from the Node types.
	// oxlint-disable-next-line anti-slop/no-runtime-typeof
	if ("spawn" in childPrototype && typeof childPrototype.spawn === "function") {
		Object.assign(childPrototype, { spawn: blockProcess });
	}
	for (const name of ["exec", "execFile", "execFileSync", "execSync", "fork", "spawn", "spawnSync"] as const) {
		Object.assign(childProcess, { [name]: blockProcess });
		spyOn(childProcessExports, name).mockImplementation(blockProcess);
	}
	const blockedWorker = new Proxy(workerThreads.Worker, { construct: blockProcess });
	// Bun's spy typing extracts only call signatures, including for constructor spies.
	const workerExports: { Worker: typeof workerThreads.Worker | typeof blockProcess } = workerThreadExports;
	spyOn(workerExports, "Worker").mockImplementation(blockProcess);
	workerThreads.Worker = blockedWorker;
	globalThis.Worker = new Proxy(globalThis.Worker, { construct: blockProcess });
}

installFsGuards();
installBunFileGuards();
if (process.env["TEST_TIER"] === "t1") installFastGuards();
