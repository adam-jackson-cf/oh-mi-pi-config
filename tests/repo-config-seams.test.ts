import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative, resolve } from "node:path";
import { afterAll, beforeAll, describe, test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { engineEnvironment } from "../agent/extensions/agent-rails/lib/engine-run.ts";
import { ensureExcluded, repoSlug, type ExecApi } from "../agent/extensions/agent-rails/lib/git-paths.ts";
import { CONFIG_EXCLUDE, configPathFor, QUESTIONNAIRE_VERSION, resolveConfig, type ConfigState } from "../agent/extensions/agent-rails/lib/repo-config.ts";

const ENGINE = resolve(import.meta.dir, "../agent/extensions/agent-rails/engine");
const FIXTURES = resolve(import.meta.dir, "fixtures/agentrails");
const expected: Record<string, string[]> = JSON.parse(readFileSync(join(FIXTURES, "expected-problems.json"), "utf8"));
const TIMEOUT_MS = 30_000;

const execFailure = z.object({ code: z.number().nullable().optional(), killed: z.boolean().optional() });
const git = (...args: string[]) => execFileSync("git", args, { stdio: "pipe", timeout: TIMEOUT_MS, encoding: "utf8" });

function realExec(): ExecApi {
	return {
		exec(command: string, args: string[], options?: { cwd?: string; timeout?: number }) {
			return new Promise(done => {
				execFile(command, args, { cwd: options?.cwd, timeout: options?.timeout || TIMEOUT_MS, encoding: "utf8" }, (error, stdout, stderr) => {
					const failure = error === null ? { code: 0 } : execFailure.parse(error);
					done({ code: failure.code ?? 1, killed: failure.killed ?? false, stdout, stderr });
				});
			});
		},
	};
}

type Repos = { temp: string; main: string; worktree: string; config: string };
let repos: Repos;

function repository(path: string, origin?: string): string {
	git("init", "-q", "-b", "main", path);
	if (origin !== undefined) git("-C", path, "remote", "add", "origin", origin);
	return path;
}

beforeAll(() => {
	const temp = realpathSync(mkdtempSync(join(tmpdir(), "repo-config-")));
	const main = repository(join(temp, "main"), "https://github.com/example-owner/ledger.git");
	mkdirSync(join(main, "src/ledger"), { recursive: true });
	writeFileSync(join(main, "src/ledger/__init__.py"), "");
	git("-C", main, "add", "src/ledger/__init__.py");
	git("-C", main, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "init");
	const worktree = join(temp, "worktree");
	git("-C", main, "worktree", "add", "-q", "-b", "agent/x", worktree);
	repos = { temp, main, worktree, config: configPathFor(main) };
	mkdirSync(join(main, ".agentrails"));
});
afterAll(() => rmSync(repos.temp, { recursive: true, force: true }));

const fixture = (kind: "valid" | "invalid", name: string) => readFileSync(join(FIXTURES, kind, name), "utf8");
const slugOf = (text: string) => /"slug":\s*"([^"]+)"/.exec(text)?.[1] ?? "example-owner/ledger";

function place(text: string): void {
	writeFileSync(repos.config, text);
	git("-C", repos.main, "remote", "set-url", "origin", `https://github.com/${slugOf(text)}.git`);
}

function problems(state: ConfigState): string[] {
	assert.equal(state.kind, "invalid", JSON.stringify(state));
	return state.kind === "invalid" ? state.problems : [];
}

describe("repo config from a real repository", () => {
	test("a valid config resolves from the main checkout and the linked worktree", async () => {
		const text = fixture("valid", "minimal.json");
		place(text);
		for (const cwd of [repos.main, repos.worktree]) {
			const state = await resolveConfig(realExec(), ENGINE, cwd);
			assert.equal(state.kind, "ok", JSON.stringify(state));
			if (state.kind !== "ok") return;
			assert.equal(state.main, repos.main);
			assert.equal(state.path, repos.config);
			assert.deepEqual(state.config, JSON.parse(text));
			assert.match(state.sha, /^[0-9a-f]{64}$/);
		}
	}, TIMEOUT_MS);

	test.each(["empty-argv.json", "malformed-json.json"])("invalid fixture %s gives the engine's problems", async name => {
		place(fixture("invalid", name));
		const found = problems(await resolveConfig(realExec(), ENGINE, repos.worktree));
		const want = expected[name] ?? [];
		assert.ok(want.length > 0, name);
		assert.equal(found.length, want.length, JSON.stringify(found));
		want.forEach((problem, index) => assert.ok(found[index]?.startsWith(problem), `${found[index]} starts with ${problem}`));
	}, TIMEOUT_MS);

	test("QUESTIONNAIRE_VERSION equals the engine's questionnaire version", async () => {
		const config = JSON.parse(fixture("valid", "minimal.json"));
		place(JSON.stringify({ ...config, onboarding: { ...config.onboarding, questionnaireVersion: QUESTIONNAIRE_VERSION } }));
		assert.equal((await resolveConfig(realExec(), ENGINE, repos.main)).kind, "ok");
		place(JSON.stringify({ ...config, onboarding: { ...config.onboarding, questionnaireVersion: QUESTIONNAIRE_VERSION + 1 } }));
		assert.deepEqual(problems(await resolveConfig(realExec(), ENGINE, repos.main)), [
			`onboarding.questionnaireVersion: is ${QUESTIONNAIRE_VERSION + 1} but the extension's questionnaire is version ${QUESTIONNAIRE_VERSION}; ask the owner to run /agentrails onboard`,
		]);
	}, TIMEOUT_MS);

	test("the engine runs in the checkout's .venv-engine, outside the extension's source folders", async () => {
		// Content no other test places, so the verdict cache never answers for it.
		place(`${fixture("valid", "minimal.json")}\n\n`);
		assert.equal((await resolveConfig(realExec(), ENGINE, repos.main)).kind, "ok");
		unlinkSync(repos.config);
		const environment = engineEnvironment(ENGINE);
		assert.equal(environment, resolve(realpathSync(ENGINE), "../../../../.venv-engine"));
		assert.ok(relative(resolve(ENGINE, ".."), environment).startsWith(".."), "the environment is outside the extension");
		assert.ok(existsSync(join(environment, "pyvenv.cfg")), "uv ran the engine in that environment");
	}, TIMEOUT_MS);
});

describe("ensureExcluded", () => {
	test("writes the config exclude once to the common-dir exclude from a linked worktree", async () => {
		const pi = realExec();
		await ensureExcluded(pi, repos.worktree, CONFIG_EXCLUDE);
		await ensureExcluded(pi, repos.main, CONFIG_EXCLUDE);
		const exclude = readFileSync(join(repos.main, ".git", "info", "exclude"), "utf8");
		assert.equal(exclude.split("\n").filter(line => line === CONFIG_EXCLUDE).length, 1, exclude);
		writeFileSync(repos.config, "{}\n");
		assert.equal(git("-C", repos.main, "status", "--porcelain", "--untracked-files=all"), "");
		unlinkSync(repos.config);
	}, TIMEOUT_MS);
});

test("repoSlug reads the same normalized remote from the clone and worktree, and detects an absent origin", async () => {
	git("-C", repos.main, "remote", "set-url", "origin", "git@github.com:Owner/Name.git");
	for (const cwd of [repos.main, repos.worktree]) assert.equal(await repoSlug(cwd), "owner/name", cwd);
	git("-C", repos.main, "remote", "remove", "origin");
	try {
		assert.equal(await repoSlug(repos.main), null);
	} finally {
		git("-C", repos.main, "remote", "add", "origin", "https://github.com/example-owner/ledger.git");
	}
}, TIMEOUT_MS);
