import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { describe, test } from "bun:test";
import { engineEnvironment, engineRun } from "../agent/extensions/agent-rails/lib/engine-run.ts";
import { RailError } from "../agent/extensions/agent-rails/lib/rails-ledger.ts";
import { commonDir, configRoot, mainCheckout, originSlug, OutsideRepository, parseOrigin, type ExecApi } from "../agent/extensions/agent-rails/lib/git-paths.ts";
import { CONFIG_DIR, CONFIG_EXCLUDE, configPathFor, effectiveLandingMode, resolveConfig } from "../agent/extensions/agent-rails/lib/repo-config.ts";

type Reply = { code: number; stdout?: string; stderr?: string; killed?: boolean };
type Call = { command: string; args: string[] };

// An exec double: each git subcommand answers from the table; every call is recorded.
function execDouble(replies: Record<string, Reply>): ExecApi & { calls: Call[] } {
	const calls: Call[] = [];
	return {
		calls,
		async exec(command: string, args: string[]) {
			calls.push({ command, args });
			const reply = replies[[command, ...args].join(" ")];
			if (!reply) throw new Error(`unexpected exec: ${command} ${args.join(" ")}`);
			return { code: reply.code, killed: reply.killed ?? false, stdout: reply.stdout ?? "", stderr: reply.stderr ?? "" };
		},
	};
}

const COMMON = "git rev-parse --path-format=absolute --git-common-dir";
const ORIGIN = "git remote get-url origin";
const root = resolve(import.meta.dir, "..");
const ENGINE = join(root, "agent/extensions/agent-rails/engine");
const outside = { code: 128, stderr: "fatal: not a git repository (or any of the parent directories): .git\n" };

test("landing defaults to local and a pr-lander worker always lands locally", () => {
	const previous = process.env["PR_LANDER_WORKER"];
	const remote = { landing: { mode: "remote" } } as const;
	try {
		delete process.env["PR_LANDER_WORKER"];
		assert.equal(effectiveLandingMode(), "local");
		assert.equal(effectiveLandingMode({}), "local");
		assert.equal(effectiveLandingMode({ landing: { mode: "local" } }), "local");
		assert.equal(effectiveLandingMode(remote), "remote");
		for (const worker of ["1", "true"]) {
			process.env["PR_LANDER_WORKER"] = worker;
			assert.equal(effectiveLandingMode(remote), "local");
		}
		process.env["PR_LANDER_WORKER"] = "false";
		assert.equal(effectiveLandingMode(remote), "remote");
	} finally {
		if (previous === undefined) delete process.env["PR_LANDER_WORKER"];
		else process.env["PR_LANDER_WORKER"] = previous;
	}
});

describe("git paths", () => {
	test("commonDir and mainCheckout resolve a checkout's .git to its parent", async () => {
		const pi = execDouble({ [COMMON]: { code: 0, stdout: `${join(root, ".git")}\n` } });
		assert.equal(await commonDir(pi, root), join(root, ".git"));
		assert.equal(await mainCheckout(pi, root), root);
	});

	test("a common dir that is not .git has no main checkout", async () => {
		const pi = execDouble({ [COMMON]: { code: 0, stdout: import.meta.dir } });
		const error = await mainCheckout(pi, root).catch((caught: Error) => caught);
		assert.ok(error instanceof RailError, String(error));
		assert.equal(error.code, "config-unresolved");
		assert.ok(error.message.includes("bare repository"), error.message);
	});

	test("outside a repository is OutsideRepository; any other git failure is a plain error", async () => {
		const away = await commonDir(execDouble({ [COMMON]: outside }), "/nowhere").catch((caught: Error) => caught);
		assert.ok(away instanceof OutsideRepository, String(away));
		const broken = await commonDir(execDouble({ [COMMON]: { code: 128, stderr: "fatal: detected dubious ownership" } }), root).catch((caught: Error) => caught);
		assert.ok(broken instanceof Error && !(broken instanceof OutsideRepository), String(broken));
		const killed = await commonDir(execDouble({ [COMMON]: { code: 0, stdout: root, killed: true } }), root).catch((caught: Error) => caught);
		assert.ok(killed instanceof Error && !(killed instanceof OutsideRepository), String(killed));
	});

	test("originSlug reads GitHub origins, null for none or another host, and throws otherwise", async () => {
		assert.equal(await originSlug(execDouble({ [ORIGIN]: { code: 0, stdout: "git@github.com:Owner/Name.git\n" } }), root), "owner/name");
		assert.equal(await originSlug(execDouble({ [ORIGIN]: { code: 0, stdout: "https://gitlab.com/owner/name.git\n" } }), root), null);
		assert.equal(await originSlug(execDouble({ [ORIGIN]: { code: 2, stderr: "error: No such remote 'origin'\n" } }), root), null);
		await assert.rejects(originSlug(execDouble({ [ORIGIN]: { code: 128, stderr: "fatal: bad config" } }), root), /get-url origin/);
	});

	test("parseOrigin maps each GitHub form to lowercase owner/name", () => {
		const origins = {
			"https://github.com/Owner-1/Repo.Name": "owner-1/repo.name",
			"https://github.com/Owner-1/Repo.Name.git": "owner-1/repo.name",
			"git@github.com:Owner-1/Repo_Name": "owner-1/repo_name",
			"git@github.com:Owner-1/Repo_Name.git": "owner-1/repo_name",
			"ssh://git@github.com/Owner-1/repo-name": "owner-1/repo-name",
			"ssh://git@github.com/Owner-1/repo-name.git\n": "owner-1/repo-name",
		} satisfies Record<string, string>;
		for (const [url, slug] of Object.entries(origins)) assert.equal(parseOrigin(url), slug, url);
	});

	test("parseOrigin gives no slug for non-GitHub or malformed origins", () => {
		for (const url of [
			"https://gitlab.com/owner/name.git", "https://github.com/owner", "https://github.com/owner/name/extra",
			"https://github.com/../name", "git@github.com:owner/..", "file:///tmp/owner/name", "",
		]) assert.equal(parseOrigin(url), null, url);
	});

	test("configRoot is the checkout holding the extension", () => {
		assert.equal(resolve(configRoot()), root);
	});
});

describe("repo config paths", () => {
	test("the config lives in .agentrails/config.json of the main checkout and is excluded as a directory", () => {
		assert.equal(CONFIG_DIR, ".agentrails");
		assert.equal(configPathFor("/repo"), "/repo/.agentrails/config.json");
		assert.equal(CONFIG_EXCLUDE, "/.agentrails/");
	});

	test("outside, no-origin, non-GitHub and bare cases never call the engine", async () => {
		const cases: [Record<string, Reply>, string, RegExp][] = [
			[{ [COMMON]: outside }, "outside", /not in a git repository/],
			[{ [COMMON]: { code: 0, stdout: join(root, ".git") }, [ORIGIN]: { code: 2, stderr: "error: No such remote 'origin'" } }, "outside", /no GitHub origin/],
			[{ [COMMON]: { code: 0, stdout: join(root, ".git") }, [ORIGIN]: { code: 0, stdout: "https://gitlab.com/a/b.git" } }, "outside", /no GitHub origin/],
			[{ [COMMON]: { code: 0, stdout: import.meta.dir } }, "unresolved", /no main checkout/],
			[{ [COMMON]: { code: 0, stdout: join(root, ".git") }, [ORIGIN]: { code: 128, stderr: "fatal: bad config" } }, "unresolved", /get-url origin/],
		];
		for (const [replies, kind, reason] of cases) {
			const pi = execDouble(replies);
			const state = await resolveConfig(pi, "/engine", root);
			assert.equal(state.kind, kind, JSON.stringify(state));
			assert.ok("reason" in state && reason.test(state.reason), JSON.stringify(state));
			assert.ok(pi.calls.every(call => call.command === "git"), JSON.stringify(pi.calls));
		}
	});
});

test("a linked engine, as in a test home, uses the checkout's .venv-engine, not one beside the link", () => {
	const home = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-linked-engine-")));
	try {
		const linked = join(home, ".omp/agent/extensions/agent-rails/engine");
		mkdirSync(resolve(linked, ".."), { recursive: true });
		symlinkSync(ENGINE, linked);
		assert.equal(engineEnvironment(linked), engineEnvironment(ENGINE));
		assert.equal(engineEnvironment(ENGINE), resolve(realpathSync(ENGINE), "../../../../.venv-engine"));
	} finally { rmSync(home, { recursive: true, force: true }); }
});

test("the config verdict cache shares a main checkout, invalidates on edit, and drops missing files", async () => {
	const main = realpathSync(mkdtempSync(join(tmpdir(), "repo-config-cache-")));
	try {
		const path = configPathFor(main);
		mkdirSync(join(main, CONFIG_DIR));
		mkdirSync(join(main, ".git"));
		const text = readFileSync(join(import.meta.dir, "fixtures/agentrails/valid/minimal.json"), "utf8");
		const engine = engineRun(ENGINE, ["guardrails", "config-check", "--repo", main]).join(" ");
		const pi = execDouble({
			[COMMON]: { code: 0, stdout: join(main, ".git") },
			[ORIGIN]: { code: 0, stdout: "https://github.com/example-owner/ledger.git" },
			[engine]: { code: 0, stdout: JSON.stringify({ kind: "ok", ok: true, path, problems: [] }) },
		});
		const runs = () => pi.calls.filter(call => call.command === "env").length;
		const verdict = (cwd = main) => resolveConfig(pi, ENGINE, cwd);
		const worktree = join(main, "linked-worktree");
		writeFileSync(path, text);
		assert.equal((await verdict()).kind, "ok");
		assert.equal((await verdict(worktree)).kind, "ok");
		assert.equal(runs(), 1);
		writeFileSync(path, `${text}\n`);
		assert.equal((await verdict()).kind, "ok");
		assert.equal(runs(), 2);
		unlinkSync(path);
		assert.deepEqual(await verdict(worktree), { kind: "missing", main, path });
		assert.equal(runs(), 2);
		writeFileSync(path, `${text}\n`);
		assert.equal((await verdict()).kind, "ok");
		assert.equal(runs(), 3);
	} finally { rmSync(main, { recursive: true, force: true }); }
});

test("a config changed during validation retries instead of caching the old verdict", async () => {
	const main = realpathSync(mkdtempSync(join(tmpdir(), "repo-config-race-")));
	try {
		const path = configPathFor(main);
		mkdirSync(join(main, CONFIG_DIR));
		mkdirSync(join(main, ".git"));
		const text = readFileSync(join(import.meta.dir, "fixtures/agentrails/valid/minimal.json"), "utf8");
		const engine = engineRun(ENGINE, ["guardrails", "config-check", "--repo", main]).join(" ");
		const reply = { code: 0, stdout: JSON.stringify({ kind: "ok", ok: true, path, problems: [] }) };
		const pi = execDouble({
			[COMMON]: { code: 0, stdout: join(main, ".git") },
			[ORIGIN]: { code: 0, stdout: "https://github.com/example-owner/ledger.git" },
			[engine]: reply,
		});
		writeFileSync(path, text);
		const exec = pi.exec;
		pi.exec = async (command, args, options) => {
			if (command === "env") writeFileSync(path, `${text}\n`);
			return exec(command, args, options);
		};
		const interrupted = await resolveConfig(pi, ENGINE, main);
		assert.equal(interrupted.kind, "unresolved");
		assert.match("reason" in interrupted ? interrupted.reason : "", /changed while it was checked; retry/);
		pi.exec = exec;
		assert.equal((await resolveConfig(pi, ENGINE, main)).kind, "ok");
		assert.equal(pi.calls.filter(call => call.command === "env").length, 2);
	} finally { rmSync(main, { recursive: true, force: true }); }
});

test("an unreadable engine reply is unresolved and can be retried", async () => {
	const main = realpathSync(mkdtempSync(join(tmpdir(), "repo-config-engine-")));
	try {
		const path = configPathFor(main);
		mkdirSync(join(main, CONFIG_DIR));
		mkdirSync(join(main, ".git"));
		writeFileSync(path, readFileSync(join(import.meta.dir, "fixtures/agentrails/valid/minimal.json")));
		const engine = engineRun(ENGINE, ["guardrails", "config-check", "--repo", main]).join(" ");
		const replies = {
			[COMMON]: { code: 0, stdout: join(main, ".git") },
			[ORIGIN]: { code: 0, stdout: "https://github.com/example-owner/ledger.git" },
			[engine]: { code: 2, stdout: "not JSON", stderr: "engine unavailable" },
		};
		const pi = execDouble(replies);
		const unresolved = await resolveConfig(pi, ENGINE, main);
		assert.equal(unresolved.kind, "unresolved");
		assert.match("reason" in unresolved ? unresolved.reason : "", /exited 2: engine unavailable/);
		replies[engine] = { code: 0, stdout: JSON.stringify({ kind: "ok", ok: true, path, problems: [] }), stderr: "" };
		assert.equal((await resolveConfig(pi, ENGINE, main)).kind, "ok");
	} finally { rmSync(main, { recursive: true, force: true }); }
});
