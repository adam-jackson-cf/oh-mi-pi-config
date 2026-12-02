import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, spyOn, test } from "bun:test";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { registerLand, type Job } from "../agent/extensions/agent-rails/lib/land.ts";
import { gitActions } from "../agent/extensions/agent-rails/lib/rails-runtime.ts";

type Run = Awaited<ReturnType<ExtensionAPI["exec"]>>;
type Call = Parameters<ExtensionAPI["exec"]>;
const installed = join(homedir(), ".local/bin/pr-lander");
const stub = "#!/bin/sh\nexit 0\n";
const ok = (stdout = ""): Run => ({ code: 0, stdout, stderr: "", killed: false });
const drain = () => new Promise<void>(resolve => setImmediate(resolve));

const cleanups: (() => void)[] = [];
afterEach(() => {
	for (const cleanup of cleanups.splice(0).toReversed()) cleanup();
});

function scratch(): string {
	const root = mkdtempSync(join(tmpdir(), "agent-rails-land-"));
	cleanups.push(() => rmSync(root, { recursive: true, force: true }));
	return root;
}

function client(): string {
	assert.equal(existsSync(installed), false, "run this fixture with an isolated home");
	const executable = join(scratch(), "pr-lander");
	writeFileSync(executable, stub, { mode: 0o755 });
	mkdirSync(dirname(installed), { recursive: true });
	symlinkSync(executable, installed);
	cleanups.push(() => rmSync(installed));
	return realpathSync(executable);
}

function env(name: string, value?: string): void {
	const previous = process.env[name];
	const set = (next?: string) => {
		if (next === undefined) delete process.env[name];
		else process.env[name] = next;
	};
	set(value);
	cleanups.push(() => set(previous));
}

function harness(run: (...call: Call) => Run | Promise<Run> = () => ok()) {
	const cwd = scratch();
	const calls: Call[] = [];
	const notices: [string, string | undefined][] = [];
	const prompts: string[] = [];
	const submissions: Job[] = [];
	const handlers = new Map<string, Function>();
	const commands = new Map<string, { handler: Function }>();
	const ctx = {
		hasUI: true, cwd, sessionManager: { getSessionId: () => "one" },
		ui: { notify: (line: string, level?: string) => { notices.push([line, level]); } },
	};
	registerLand({
		async exec(...call: Call) { calls.push(call); return run(...call); },
		async sendUserMessage(prompt: string) { prompts.push(prompt); },
		on(name: string, handler: Function) { handlers.set(name, handler); },
		registerCommand(name: string, command: { handler: Function }) { commands.set(name, command); },
	}, async (_ctx, _cwd, job) => { submissions.push(job); });
	const command = commands.get("land");
	assert.ok(command);
	return {
		ctx, calls, notices, prompts, submissions,
		run: async (args: string) => { await command.handler(args, ctx); },
		emit(name: string, at = ctx) {
			const handler = handlers.get(name);
			assert.ok(handler);
			return handler({ type: name }, at);
		},
	};
}

test("the shell rail only allows known verbs on the trusted pr-lander client", async () => {
	const root = scratch();
	const outside = join(root, "pr-lander");
	writeFileSync(outside, stub, { mode: 0o755 });
	env("PATH", root);
	const blocked = /pr-lander runs git.*where the rails cannot check it/;
	await assert.rejects(gitActions("pr-lander health", root), blocked);
	const canonical = client();
	env("PATH", dirname(installed));
	for (const verb of ["health", "submit", "wait", "status", "logs", "cancel", "jobs", "inbox", "ack"]) {
		for (const command of ["pr-lander", "~/.local/bin/pr-lander", '"' + installed + '"']) {
			assert.deepEqual(await gitActions(command + " " + verb, root), []);
		}
	}
	assert.deepEqual(await gitActions('"' + canonical + '" health', root), []);
	for (const command of [
		"./pr-lander health", "pr-lander exec", "pr-lander --version", "pr-lander",
		"PATH=. pr-lander status", "export PATH=.; pr-lander health", "env -u PATH pr-lander jobs",
		"alias pr-lander=./pr-lander; pr-lander status", "hash -p ./pr-lander pr-lander; pr-lander health",
		"pr-lander() { ./pr-lander health; }; pr-lander jobs",
	]) await assert.rejects(gitActions(command, root), blocked, command);
	writeFileSync(join(root, "env.sh"), "export PATH=.\n");
	await assert.rejects(gitActions("source ./env.sh; pr-lander health", root), blocked);
	env("PATH", root + ":" + dirname(installed));
	await assert.rejects(gitActions("pr-lander health", root), blocked);
	assert.deepEqual(await gitActions("~/.local/bin/pr-lander health", root), []);
});

test("only the owner command can approve a remote merge", async () => {
	const path = client();
	for (const args of ["--approve-merge", "--approve-merge=true", "--approve", '--approve"-merge"', "--appro''ve-merge",
		"--approve-\\\nmerge", '"--approve-\\\nmerge"']) {
		await assert.rejects(gitActions(`"${path}" submit owner/repo 3 ${args}`, dirname(path)),
			/owner-only.*\/land --approve-merge.*\$approve/);
	}
	await assert.rejects(gitActions(`"${path}" submit "$opts"`, dirname(path)), /shell expansions/);
	assert.deepEqual(await gitActions(`"${path}" submit owner/repo 3 --force`, dirname(path)), []);
	assert.deepEqual(await gitActions(`"${path}" submit --note 'Docs [draft] $5'`, dirname(path)), []);
});

test("/land submits argv literally and reports the enqueue result", async () => {
	const path = client();
	const job = { repo: "owner/repo", pr: 17, state: "queued" };
	const h = harness(() => ok(JSON.stringify(job)));
	await h.run('owner/repo 17 --approve-merge --max-rounds 3 --max-time=90m --max-cost .75 --model provider/model --force --note "trial; $(literal)"');
	assert.deepEqual(h.calls, [[path, ["submit", "owner/repo", "17", "--approve-merge", "--max-rounds", "3",
		"--max-time", "90m", "--max-cost", ".75", "--model", "provider/model", "--force", "--note", "trial; $(literal)"],
	{ cwd: h.ctx.cwd, timeout: 15_000 }]]);
	assert.match(h.notices[0]?.[0] ?? "", /accepted for owner\/repo#17 \(queued\).*\n.*\/land status.*\/land jobs/);
	assert.deepEqual(h.submissions, [job]);
	await h.run("");
	await h.run("17 --note='--literal note'");
	assert.deepEqual(h.calls.slice(1).map(call => call[1]), [["submit"], ["submit", "17", "--note=--literal note"]]);
});

test("/land reports unsuccessful existing jobs and rejects invalid handoff responses", async () => {
	client();
	for (const state of ["blocked", "failed", "cancelled"]) {
		const h = harness(() => ok(JSON.stringify({ repo: "owner/repo", pr: 17, state })));
		await h.run("17");
		assert.deepEqual(h.submissions, [{ repo: "owner/repo", pr: 17, state }]);
		assert.equal(h.notices[0]?.[0], `The existing pr-lander job for owner/repo#17 is ${state}. Retry with /land --force for the same PR.`);
	}
	for (const stdout of ["", "unparseable", '{"repo":"owner/repo","pr":0,"state":"queued"}',
		'{"repo":"owner/..","pr":17,"state":"running"}', '{"repo":"owner/repo","pr":17,"state":"unknown"}']) {
		const h = harness(() => ok(stdout));
		await h.run("17");
		assert.deepEqual(h.submissions, []);
		assert.match(h.notices[0]?.[0] ?? "", /Could not verify.*--force/);
	}
});

test("/land passes management commands and their permitted options", async () => {
	const path = client();
	const h = harness((_bin, args) => ok(args.join(" ")));
	const commands = [
		["status"], ["status", "owner/repo.name"], ["status", "owner/repo", "17"], ["jobs"],
		["inbox", "--all", "--ack"], ["cancel", "17"], ["logs", "owner/repo", "17", "--tail", "40"],
	];
	for (const argv of commands) await h.run(argv.join(" "));
	assert.deepEqual(h.calls.map(call => [call[0], call[1]]), commands.map(argv => [path, argv]));
	assert.deepEqual(h.notices, commands.map(args => [args.join(" "), "info"]));
});

test("/land rejects malformed targets, unsupported flags and invalid values without executing", async () => {
	const h = harness();
	const invalid = [
		"owner/repo; 17", "owner/.. 17", "owner/repo 0", "owner/repo 2 3", "jobs 17", "inbox owner/repo", "logs --tail",
		"logs --tail -1", "cancel --force", "status --model x", "--max-rounds 0", "--max-time tomorrow", "--max-cost NaN",
		"--max-time 1h30m", "--max-time 2m30s", "--max-time 0s", "--max-time 01m", "--max-time 1.5h", "--max-time 30",
		"--note --force", "--note ''", '--note "unterminated', "--note bad\\", "--force=true", "--force --force", "--local owner/repo 17",
		"--local --force", "17\n--force",
	];
	for (const args of invalid) {
		await h.run(args);
		assert.equal(h.notices.at(-1)?.[1], "error", args);
	}
	assert.equal(h.notices.length, invalid.length);
	assert.deepEqual(h.calls, []);
	assert.deepEqual(h.prompts, []);
});

test("/land --local dispatches the canonical prompt even without the standalone client", async () => {
	const h = harness();
	await h.run("--local 17");
	await h.run("--local");
	assert.match(h.prompts[0] ?? "", /Land PR #17.*skill:\/\/git-tool\/references\/land-pr.md.*skill:\/\/git-tool\/references\/merge-and-recover.md/);
	assert.match(h.prompts[1] ?? "", /Land the open PR for the current branch/);
	await h.run("jobs");
	assert.match(h.notices[0]?.[0] ?? "", /unavailable.*\/land --local or install pr-lander/);
	assert.deepEqual(h.calls, []);
	assert.equal(h.emit("before_agent_start"), undefined);
});

test("/land reports command failures and timeouts", async () => {
	client();
	const failed = harness(() => ({ ...ok(), code: 1, stderr: "job not found\n" }));
	await failed.run("status");
	assert.deepEqual(failed.notices, [["pr-lander status failed: job not found", "error"]]);
	const timedOut = harness(() => ({ ...ok(), code: -1, killed: true }));
	await timedOut.run("");
	assert.deepEqual(timedOut.notices, [["pr-lander submit failed: timed out", "error"]]);
});

const notifications = [
	{ id: 41, repo: "owner/repo", pr: 17, state: "merged", summary: "Merged\nsuccessfully", blocker: null, read: false, caller_session: "one" },
	{ id: 42, repo: "owner/repo", pr: 18, state: "blocked", summary: "Waiting for review", blocker: "Owner\r\nreview", read: false, caller_session: "other" },
	{ id: 43, repo: "owner/repo", pr: 19, state: "cancelled", summary: "Already seen", read: true },
	{ id: 44, repo: "owner/repo", pr: 20, state: "unknown", summary: "invalid", read: false },
	{ id: "--all", repo: "owner/repo", pr: 21, state: "failed", summary: "invalid ID", read: false },
	{ id: Number.MAX_SAFE_INTEGER + 1, repo: "owner/repo", pr: 22, state: "failed", summary: "unsafe ID", read: false },
];
const lines = [
	"[pr-lander] owner/repo#17 [merged] Merged successfully (pull the base branch locally when ready)",
	"[pr-lander] owner/repo#18 [blocked] Waiting for review (Owner review)",
];

test("inbox toasts precede acknowledgement and their prose stays out of prompts", async () => {
	const path = client();
	env("PR_LANDER_WORKER");
	const result = Promise.withResolvers<Run>();
	const h = harness((_bin, args) => {
		if (args[0] === "inbox") return result.promise;
		assert.deepEqual(h.notices, lines.map(line => [line, "info"]));
		return ok();
	});
	assert.equal(h.emit("session_start"), undefined);
	assert.equal(h.emit("before_agent_start"), undefined);
	const options = { cwd: h.ctx.cwd, timeout: 600 };
	assert.deepEqual(h.calls, [[path, ["inbox", "--json"], options]]);
	result.resolve(ok(JSON.stringify({ notifications })));
	await drain();
	assert.deepEqual(h.notices, lines.map(line => [line, "info"]));
	assert.equal(h.emit("before_agent_start"), undefined);
	assert.deepEqual(h.calls, [[path, ["inbox", "--json"], options], [path, ["ack", "41", "42"], options]]);
});

test("inbox acknowledges only the toasts delivered before a UI failure", async () => {
	client();
	env("PR_LANDER_WORKER");
	const h = harness((_bin, args) => {
		if (args[0] === "ack") throw new Error("unavailable");
		return ok(JSON.stringify({ notifications }));
	});
	const notify = h.ctx.ui.notify;
	h.ctx.ui.notify = (line, level) => {
		if (line === lines[1]) throw new Error("UI unavailable");
		notify(line, level);
	};
	h.emit("session_start");
	await drain();
	assert.deepEqual(h.notices, [[lines[0], "info"]]);
	assert.deepEqual(h.calls.map(call => call[1]), [["inbox", "--json"], ["ack", "41"]]);
});

test("before_agent_start polls independently per session and retries after the throttle window", async () => {
	client();
	env("PR_LANDER_WORKER");
	const clock = spyOn(Date, "now").mockReturnValue(0);
	cleanups.push(() => { clock.mockRestore(); });
	const h = harness(() => ok('{"notifications":[]}'));
	const another = { ...h.ctx, sessionManager: { getSessionId: () => "two" } };
	assert.equal(h.emit("before_agent_start"), undefined);
	h.emit("before_agent_start", another);
	clock.mockReturnValue(14_999);
	h.emit("session_start");
	assert.equal(h.calls.length, 2);
	clock.mockReturnValue(15_000);
	h.emit("before_agent_start");
	assert.equal(h.calls.length, 3);
	await drain();
	assert.deepEqual(h.notices, []);
});

test("the inbox hooks suppress headless and worker polling", () => {
	client();
	env("PR_LANDER_WORKER");
	const h = harness();
	assert.equal(h.emit("session_start", { ...h.ctx, hasUI: false }), undefined);
	assert.equal(h.emit("before_agent_start", { ...h.ctx, hasUI: false }), undefined);
	env("PR_LANDER_WORKER", "1");
	assert.equal(h.emit("session_start"), undefined);
	assert.equal(h.emit("before_agent_start"), undefined);
	assert.deepEqual(h.calls, []);
});

test("the automatic inbox silently ignores client errors, timeouts and invalid JSON", async () => {
	client();
	env("PR_LANDER_WORKER");
	const h = harness(() => { throw new Error("connection refused"); });
	const failed = harness(() => ({ ...ok(), code: 1 }));
	const killed = harness(() => ({ ...ok(), killed: true }));
	const malformed = harness(() => ok("invalid JSON"));
	for (const fixture of [h, failed, killed, malformed]) fixture.emit("session_start");
	await drain();
	for (const fixture of [h, failed, killed, malformed]) {
		assert.deepEqual(fixture.notices, []);
		assert.equal(fixture.emit("before_agent_start"), undefined);
	}
});
