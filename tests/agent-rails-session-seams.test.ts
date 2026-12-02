import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { harness, execute, reasonOf, isBlocked, askAutonomy, ciGate, harnessConfig, ciHead, greenCi, mockPrCi, restoreEnvironment } from "./agent-rails-seams.harness.ts";
import { extensionDiff, extensionRevision } from "../agent/extensions/agent-rails/lib/restart-review.ts";
import { MAX_FOLLOW_UPS } from "../agent/extensions/agent-rails/lib/obligations.ts";

type Harness = ReturnType<typeof harness>;
const reviewsSchema = z.object({ schemaVersion: z.literal(1), repos: z.record(z.string(), z.string()) });

const bashResult = (h: Harness, command: string, isError = false, stdout = "") =>
	h.emit("tool_result", { toolName: "bash", toolCallId: `result-${command}`, input: { command }, isError, content: [{ type: "text", text: stdout }] });
const prompt = (h: Harness, text: string) => h.emit("before_agent_start", { reason: "prompt", prompt: text });
type Reply = Awaited<ReturnType<Harness["emit"]>>;
const messageText = (result: Reply) => JSON.stringify(result ?? "");
const reviews = (h: Harness) => reviewsSchema.parse(JSON.parse(readFileSync(join(h.machine, "reviews.json"), "utf8"))).repos;

type ToolArguments = { command: string };
const toolCallEntry = (id: string, name: string, args: ToolArguments) =>
	({ type: "message", message: { role: "assistant", content: [{ type: "toolCall", id, name, arguments: args }] } });
const toolResultEntry = (id: string, isError = false) => ({ type: "message", message: { role: "toolResult", toolCallId: id, isError, content: [] } });

async function exhaust(h: Harness, id: string): Promise<void> {
	for (let turn = 1; turn <= MAX_FOLLOW_UPS; turn++) {
		const stop = await h.emit("session_stop");
		assert.equal(stop?.decision, "block", `follow-up ${turn}`);
		assert.ok(reasonOf(stop).includes(`[${id}]`), reasonOf(stop));
	}
	assert.equal(await h.emit("session_stop"), undefined, "the rails stop asking after the cap");
	assert.ok(h.errors.some(error => error.includes(`obligation [${id}] is still unmet after ${MAX_FOLLOW_UPS} follow-ups`)), h.errors.join("; "));
	assert.equal(await h.emit("session_stop"), undefined);
	assert.equal(h.errors.filter(error => error.includes(`[${id}]`)).length, 1, "the owner is told once");
}

async function withLander(run: (h: Harness, client: string) => Promise<void>): Promise<void> {
	const h = harness();
	const worker = process.env["PR_LANDER_WORKER"];
	const bin = join(homedir(), ".local/bin");
	const client = join(bin, "pr-lander");
	let installed = false;
	try {
		assert.equal(existsSync(client), false, "run this fixture with an isolated home");
		mkdirSync(bin, { recursive: true });
		writeFileSync(client, "#!/bin/sh\nexit 0\n", { mode: 0o755, flag: "wx" });
		installed = true;
		delete process.env["PR_LANDER_WORKER"];
		await run(h, client);
	} finally {
		restoreEnvironment("PR_LANDER_WORKER", worker);
		if (installed) rmSync(client);
		h.cleanup();
	}
}

const job = (state = "queued", pr = 3, repo = "owner/repo") => JSON.stringify({ repo, pr, state });
const headResult = (headRefName: string, headRefOid: string) =>
	({ code: 0, killed: false, stdout: JSON.stringify({ headRefName, headRefOid }), stderr: "" });

function mockLanderHead(h: Harness, heads: Record<string, () => ReturnType<typeof headResult>>) {
	const exec = h.api.exec.bind(h.api);
	h.api.exec = async (command, args, options) => {
		if (command !== "gh" || !args.includes("--repo")) return exec(command, args, options);
		const pr = args[2] ?? "";
		assert.deepEqual(args, ["pr", "view", pr, "--repo", "github.com/owner/repo", "--json", "headRefName,headRefOid"]);
		return heads[pr]?.() ?? { code: 1, killed: false, stdout: "", stderr: "PR not found" };
	};
}

function landerOutput(client: string, output: string) {
	writeFileSync(client, `#!/bin/sh\nprintf '%s\\n' '${output}'\n`);
}

describe("PR landing mode at session stop", () => {
	const remote = { ...ciGate, landing: { mode: "remote" } } as const;
	const pending = [{ __typename: "StatusContext", context: "gate", state: "PENDING" }];
	const handoffGuidance = /\[pr:agent\/test\].*pr-lander submit.*\/land/;

	test("a verified submit releases the foreground until a new head is pushed", async () => {
		await withLander(async (h, client) => {
			h.config(remote);
			const git = async (...args: string[]) => (await execute("git", args, { cwd: h.root })).stdout.trim();
			const bare = join(h.machine, "origin.git");
			await git("init", "--bare", "-q", bare);
			await git("remote", "set-url", "--push", "origin", bare);
			const commit = () => git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "x");
			await commit();
			const push = "git push origin HEAD";
			await git("push", "origin", "HEAD");
			const oldHead = await git("rev-parse", "HEAD");
			mockPrCi(h, pending, { selector: "agent/test", head: oldHead, body: "" });
			let head = oldHead;
			mockLanderHead(h, { "3": () => headResult("agent/test", head) });
			const before = reasonOf(await h.emit("session_stop"));
			assert.match(before, handoffGuidance);
			assert.doesNotMatch(before, /ci-gate wait|\[review:|\[evidence:/);

			const untrusted = join(h.root, "pr-lander");
			writeFileSync(untrusted, "#!/bin/sh\nexit 0\n", { mode: 0o755 });
			await bashResult(h, `"${client}" submit`, true, job());
			for (const command of [`echo "${client}" submit`, `"${client}" submit || true`, `"${untrusted}" submit`, `"${client}" submit --approve-merge`]) {
				await bashResult(h, command, false, job());
			}
			for (const output of [job("blocked"), job("failed"), job("cancelled"), job("queued", 3, "other/repo"),
				job("queued", 4), job("queued", 0), "unparseable"]) {
				await bashResult(h, `"${client}" submit`, false, output);
			}
			assert.deepEqual(h.branch, []);
			assert.match(reasonOf(await h.emit("session_stop")), handoffGuidance);

			await bashResult(h, `"${client}" submit --caller-session first owner/repo 3`, false, job("running") + "\n\nWall time: 1.25 seconds");
			assert.equal(await h.emit("session_stop"), undefined);
			h.setSession("other");
			assert.match(reasonOf(await h.emit("session_stop")), handoffGuidance);
			h.setSession("first");
			await commit();
			await bashResult(h, push, true);
			assert.equal(await h.emit("session_stop"), undefined, "a local commit and failed push keep the handoff");
			await bashResult(h, push);
			assert.equal(await h.emit("session_stop"), undefined, "a push result with an unchanged remote ref keeps the handoff");
			await git("push", "origin", "HEAD");
			await bashResult(h, push);
			assert.match(reasonOf(await h.emit("session_stop")), handoffGuidance);
			head = await git("rev-parse", "HEAD");
			await bashResult(h, `"${client}" submit --force`, false, job());
			assert.equal(await h.emit("session_stop"), undefined);
		});
	});

	test("/land releases the matching PR after a successful enqueue", async () => {
		await withLander(async (h, client) => {
			h.config(remote);
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, pending, { selector: "agent/test" });
			mockLanderHead(h, { "3": () => headResult("agent/test", ciHead) });
			writeFileSync(client, "#!/bin/sh\nexit 1\n");
			await h.land("");
			assert.match(reasonOf(await h.emit("session_stop")), handoffGuidance);
			landerOutput(client, job("blocked"));
			await h.land("owner/repo 3");
			assert.match(reasonOf(await h.emit("session_stop")), handoffGuidance);
			assert.ok(h.notes.some(note => /is blocked.*--force/.test(note)));
			landerOutput(client, job("merged"));
			await h.land("owner/repo 3");
			assert.ok(h.notes.some(note => note.includes("handoff accepted for owner/repo#3")));
			assert.equal(await h.emit("session_stop"), undefined);
			await bashResult(h, `"${client}" submit owner/repo 3`, false, job("cancelled"));
			assert.match(reasonOf(await h.emit("session_stop")), handoffGuidance);
			await h.land("owner/repo 3 --force");
			assert.equal(await h.emit("session_stop"), undefined);
			h.config({ ...ciGate, landing: { mode: "local" } });
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/test\].*ci-gate wait/);
		});
	});

	test("a submit follows the returned PR to its own branch and revalidates its handoff after restart", async () => {
		await withLander(async (h, client) => {
			h.config(remote);
			// The submitted PR is on another branch while agent/test stays checked out.
			await bashResult(h, "gh pr create --fill --head agent/other");
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, pending, { selector: "agent/test" });
			mockLanderHead(h, { "4": () => headResult("agent/other", ciHead) });
			const tracking = "refs/remotes/origin/agent/other";
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "start"], { cwd: h.root });
			await execute("git", ["update-ref", tracking, "HEAD"], { cwd: h.root });
			await execute("git", ["update-ref", "refs/remotes/origin/agent/test", "HEAD"], { cwd: h.root });
			landerOutput(client, job("running", 4));
			await h.land("owner/repo 4");
			const stop = reasonOf(await h.emit("session_stop"));
			assert.match(stop, handoffGuidance);
			assert.doesNotMatch(stop, /\[pr:agent\/other\]/);
			assert.ok(h.branch.some(entry => JSON.stringify(entry).includes("agent/other")));
			h.restart();
			await h.emit("session_switch");
			const resumed = reasonOf(await h.emit("session_stop"));
			assert.match(resumed, handoffGuidance);
			assert.doesNotMatch(resumed, /\[pr:agent\/other\]/);

			landerOutput(client, job("failed", 4));
			h.restart();
			await h.emit("session_switch");
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/other\].*pr-lander submit/);

			landerOutput(client, job("running", 4));
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "x"], { cwd: h.root });
			await execute("git", ["update-ref", tracking, "HEAD"], { cwd: h.root });
			h.restart();
			await h.emit("session_switch");
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/other\].*pr-lander submit/);
		});
	});

	test("/land --local keeps the foreground CI obligation after a session restart", async () => {
		const h = harness();
		try {
			h.config(remote);
			mockPrCi(h, pending, { selector: "agent/test" });
			mockLanderHead(h, { "3": () => headResult("agent/test", ciHead) });
			await bashResult(h, "gh pr create --fill");
			await h.land("--local 3");
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/test\].*ci-gate wait/);
			h.restart();
			await h.emit("session_switch");
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/test\].*ci-gate wait/);
		} finally { h.cleanup(); }
	});

	test("local mode and workers keep the foreground CI obligation with pr-lander installed", async () => {
		await withLander(async (h, client) => {
			h.config({ ...ciGate, landing: { mode: "local" } });
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, pending, { selector: "agent/test" });
			await bashResult(h, `"${client}" submit`);
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/test\].*ci-gate wait/);
			h.config(remote);
			process.env["PR_LANDER_WORKER"] = "1";
			assert.match(reasonOf(await h.call("bash", { command: `"${client}" submit` })), /worker lands in its own session/);
			await h.land("");
			assert.ok(h.notes.some(note => note.includes("worker lands in its own session")));
			assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/test\].*ci-gate wait/);
		});
	});
});

describe("end-of-turn obligations", () => {
	test("an open PR with green CI must be merged before the turn ends, at most three follow-ups", async () => {
		const h = harness();
		try {
			h.govern();
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, greenCi, { selector: "agent/test" });
			await exhaust(h, "pr:agent/test");
		} finally { h.cleanup(); }
	});

	test("a restarted session keeps the follow-ups its transcript already sent", async () => {
		const h = harness();
		try {
			h.govern();
			mockPrCi(h, greenCi, { selector: "agent/test" });
			h.branch.push(toolCallEntry("c1", "bash", { command: "gh pr create --fill" }), toolResultEntry("c1"));
			await h.emit("session_start");
			for (let turn = 1; turn < MAX_FOLLOW_UPS; turn++) {
				const reason = reasonOf(await h.emit("session_stop"));
				assert.ok(reason.includes("[pr:agent/test]"), reason);
				h.branch.push({ type: "custom_message", customType: "session-stop-continuation", content: reason, display: false });
			}
			await h.emit("session_start");
			assert.ok(reasonOf(await h.emit("session_stop")).includes("[pr:agent/test]"), "the restart leaves one follow-up of the cap");
			assert.equal(await h.emit("session_stop"), undefined, "the cap counts follow-ups sent before the restart");
		} finally { h.cleanup(); }
	});

	test("the PR obligation waits on pending CI, ends at merge and never applies when agents may not merge", async () => {
		const h = harness();
		try {
			h.config({ ci: { enabled: true, runner: "github-actions", requiredContext: "test" } });
			h.govern();
			await bashResult(h, "gh pr create --head agent/other --fill");
			mockPrCi(h, [{ __typename: "CheckRun", name: "test", status: "IN_PROGRESS", conclusion: null }], { selector: "agent/other" });
			const pending = reasonOf(await h.emit("session_stop"));
			assert.ok(pending.includes("[pr:agent/other]") && pending.includes('required CI context "test" is IN_PROGRESS') && pending.includes("gh pr ready 3") && pending.includes("gh pr checks 3 --watch"),
				`running CI holds the turn with the wait command: ${pending}`);
			mockPrCi(h, greenCi, { selector: "agent/other" });
			assert.ok(reasonOf(await h.emit("session_stop")).includes("finish babysitting, then ship the qualified head"), "green CI asks for the merge");
			h.config(askAutonomy);
			assert.equal(await h.emit("session_stop"), undefined, "autonomy.merge ask leaves the merge to the owner");
			h.config();
			await bashResult(h, "gh pr create --head agent/other --fill");
			mockPrCi(h, greenCi, { selector: "agent/other", state: "MERGED" });
			assert.equal(await h.emit("session_stop"), undefined, "a merged PR meets the obligation");
			await bashResult(h, "gh pr create --head agent/failed --fill", true);
			assert.equal(await h.emit("session_stop"), undefined, "a failed gh pr create adds nothing");
		} finally { h.cleanup(); }
	});

	test("pending required CI holds the turn end with the ci-gate submit and wait commands", async () => {
		const h = harness();
		try {
			h.govern();
			h.config(ciGate);
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, [{ __typename: "StatusContext", context: "gate", state: "PENDING" }], { selector: "agent/test" });
			const reason = reasonOf(await h.emit("session_stop"));
			assert.ok(reason.includes("[pr:agent/test]") && reason.includes(`ci-gate submit owner/repo ${ciHead}`) && reason.includes(`ci-gate wait owner/repo ${ciHead}`), reason);
		} finally { h.cleanup(); }
	});

	test("an open PR this session did not create is found at the turn end once its branch is pushed", async () => {
		const h = harness();
		try {
			h.govern();
			mockPrCi(h, greenCi, { selector: "agent/test" });
			let views = 0;
			const exec = h.api.exec.bind(h.api);
			h.api.exec = async (command, args, options) => { if (command === "gh") views++; return exec(command, args, options); };
			assert.equal(await h.emit("session_stop"), undefined, "an unpushed branch has no PR to look for");
			assert.equal(views, 0, "no gh call before the branch is pushed");
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "x"], { cwd: h.root });
			await execute("git", ["update-ref", "refs/remotes/origin/agent/test", "HEAD"], { cwd: h.root });
			assert.ok(reasonOf(await h.emit("session_stop")).includes("[pr:agent/test]"), "a pushed branch's open PR is tracked");
			mockPrCi(h, greenCi, { selector: "agent/test", state: "MERGED" });
			assert.equal(await h.emit("session_stop"), undefined);
		} finally { h.cleanup(); }
	});

	test("a resumed session rebuilds PR, afterMerge and rollout obligations from its branch", async () => {
		const h = harness();
		try {
			h.govern();
			h.config({ afterMerge: { argv: ["make", "sync"] } });
			h.branch.push(
				{ type: "message", message: { role: "user", content: "fix it\n$rollout" } },
				toolCallEntry("c1", "bash", { command: "gh pr create --head agent/resumed --fill" }), toolResultEntry("c1"),
				toolCallEntry("c2", "bash", { command: `gh pr merge 4 --merge --match-head-commit ${ciHead}` }), toolResultEntry("c2"),
				toolCallEntry("c3", "bash", { command: "gh pr create --head agent/failed --fill" }), toolResultEntry("c3", true),
			);
			mockPrCi(h, greenCi, { selector: "agent/resumed" });
			h.setSession("resumed");
			await h.emit("session_start");
			const due = reasonOf(await h.emit("session_stop"));
			for (const id of ["[rollout]", "[pr:agent/resumed]", `[afterMerge:${h.root}]`]) assert.ok(due.includes(id), `${id}: ${due}`);
			assert.ok(!due.includes("agent/failed"), due);
			h.branch.push(toolCallEntry("c4", "bash", { command: "make sync" }), toolResultEntry("c4"));
			await h.emit("session_switch");
			assert.ok(!reasonOf(await h.emit("session_stop")).includes("afterMerge"), "a later exit-0 run in the branch meets it");
		} finally { h.cleanup(); }
	});

	test("a worktree removed after its PR and edits keeps the PR obligation on the repository and never blocks on the missing directory", async () => {
		const h = harness();
		try {
			h.govern();
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "x"], { cwd: h.root });
			const linked = join(h.machine, "linked");
			await execute("git", ["worktree", "add", "-qb", "agent/linked", linked], { cwd: h.root });
			h.pathFailure("bad path");
			writeFileSync(join(linked, "added.ts"), "export const added = 1;\n");
			await h.call("edit", { path: join(linked, "added.ts") });
			await h.emit("tool_result", { toolName: "bash", toolCallId: "linked-pr", input: { command: "gh pr create --fill", cwd: linked }, isError: false });
			await execute("git", ["worktree", "remove", "--force", linked], { cwd: h.root });
			mockPrCi(h, greenCi, { selector: "agent/linked" });
			const reason = reasonOf(await h.emit("session_stop"));
			assert.ok(reason.includes("[pr:agent/linked]") && !reason.includes("could not resolve") && !reason.includes("path check"), reason);
			h.unconfigure();
			assert.equal(await h.emit("session_stop"), undefined, "a repository without a config holds nothing");
		} finally { h.cleanup(); }
	});

	test("a repository that is onboarding adds no obligations", async () => {
		const h = harness();
		try {
			await h.onboard();
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, greenCi, { selector: "agent/test" });
			assert.equal(await h.emit("session_stop"), undefined);
			assert.ok(messageText(await prompt(h, "$rollout")).includes("need an onboarded repository (a valid .agentrails/config.json)"));
			assert.equal(await h.emit("session_stop"), undefined);
		} finally { h.cleanup(); }
	});

	test("a merge whose files match afterMerge.paths needs the step to exit 0", async () => {
		const h = harness();
		try {
			h.govern();
			h.config({ afterMerge: { argv: ["make", "sync"], paths: ["agent/**"] } });
			let files = ["readme.md"];
			const exec = h.api.exec.bind(h.api);
			h.api.exec = async (command, args, options) => {
				if (command !== "gh") return exec(command, args, options);
				assert.deepEqual(args, ["pr", "view", "3", "--json", "files"]);
				return { code: 0, killed: false, stdout: JSON.stringify({ files: files.map(path => ({ path })) }), stderr: "" };
			};
			const merge = `gh pr merge 3 --rebase --match-head-commit ${ciHead}`;
			await bashResult(h, merge);
			assert.equal(await h.emit("session_stop"), undefined, "no file under agent/**");
			files = ["agent/config.yml"];
			await bashResult(h, merge, true);
			assert.equal(await h.emit("session_stop"), undefined, "a failed merge needs no step");
			await bashResult(h, merge);
			const due = await h.emit("session_stop");
			assert.ok(reasonOf(due).includes(`[afterMerge:${h.root}]`) && reasonOf(due).includes("make sync"), reasonOf(due));
			await bashResult(h, "make sync", true);
			assert.equal((await h.emit("session_stop"))?.decision, "block", "a failing run does not count");
			await bashResult(h, "make sync | tail -1");
			assert.equal((await h.emit("session_stop"))?.decision, "block", "a piped run hides the exit status");
			await bashResult(h, "make sync");
			assert.equal(await h.emit("session_stop"), undefined);
		} finally { h.cleanup(); }
	});

	test("afterMerge without paths follows every merge", async () => {
		const h = harness();
		try {
			h.govern();
			h.config({ afterMerge: { argv: ["./sync", "--all"] } });
			await bashResult(h, "gh pr merge 3 --merge --match-head-commit x");
			assert.ok(reasonOf(await h.emit("session_stop")).includes("./sync --all"));
			await bashResult(h, "cd . && ./sync --all");
			assert.equal(await h.emit("session_stop"), undefined);
		} finally { h.cleanup(); }
	});

	test("device rollout is opt-in by directive or tool option and met only by an exit 0 run", async () => {
		const h = harness();
		const rollout = `python3 ${h.configDir}/scripts/device_rollout.py`;
		try {
			h.govern();
			await prompt(h, "ship it");
			assert.equal(await h.emit("session_stop"), undefined, "rollout is never automatic");
			assert.ok(messageText(await prompt(h, "fix the rails\n$rollout")).includes(rollout));
			assert.ok(reasonOf(await h.emit("session_stop")).includes("[rollout]"));
			await bashResult(h, `${rollout} --dry-run`);
			await bashResult(h, rollout, true);
			assert.ok(reasonOf(await h.emit("session_stop")).includes("[rollout]"));
			await bashResult(h, rollout);
			assert.equal(await h.emit("session_stop"), undefined);
			assert.ok((await h.tool("agentrails", { rollout: true })).includes(rollout));
			await bashResult(h, `cd ${h.configDir} && python3 scripts/device_rollout.py 2>&1`);
			assert.equal(await h.emit("session_stop"), undefined, "any spelling that resolves to the config root's script counts");
			await h.tool("agentrails", { rollout: true });
			await bashResult(h, "python3 ~/.omp/scripts/device_rollout.py");
			assert.ok(reasonOf(await h.emit("session_stop")).includes("[rollout]"), "the rails hold no ~/.omp literal: another root's script does not count");
		} finally { h.cleanup(); }
	});

	test("an obligation source added by later judgments is checked at each turn end", async () => {
		let status: "met" | "unmet" | "waiting" = "unmet";
		let root = "/";
		const source = async () => [{ id: "evidence", root, text: "attach completion evidence", status: async () => status }];
		const h = harness({ extra: { obligationSources: [source] } });
		try {
			h.govern();
			assert.equal(await h.emit("session_stop"), undefined, "an obligation outside a governed repo does not apply");
			root = h.root;
			assert.ok(reasonOf(await h.emit("session_stop")).includes("[evidence] attach completion evidence"));
			status = "waiting";
			assert.equal(await h.emit("session_stop"), undefined);
			status = "unmet";
			assert.equal((await h.emit("session_stop"))?.decision, "block");
			status = "met";
			assert.equal(await h.emit("session_stop"), undefined);
		} finally { h.cleanup(); }
	});

});

const commit = (h: Harness) => h.call("bash", { command: "git commit --allow-empty -m x" });
async function changedExtension(h: Harness): Promise<void> {
	await h.emit("session_start");
	assert.match(reviews(h)["owner/repo"] ?? "", /^sha256:[0-9a-f]{64}$/, "the first session stores the revision silently");
	assert.ok(!messageText(await prompt(h, "work")).includes("First task"));
	writeFileSync(join(h.machine, "extension", "index.ts"), "export const changed = true;\n");
	h.setSession("restarted");
}

describe("review on restart", () => {
	test("a governed repository gets a review task and refuses Git writes until acknowledged", async () => {
		const h = harness();
		try {
			h.govern();
			await changedExtension(h);
			const before = reviews(h)["owner/repo"];
			await h.emit("session_start");
			const task = messageText(await prompt(h, "work"));
			assert.ok(task.includes("First task: the agent-rails extension changed") && task.includes("Config checks") &&
				task.includes("guardrails config-check: exit 0") && task.includes("guardrails check: exit 0"), task);
			assert.ok(task.includes("unavailable (not a Git revision pair)"), task);
			assert.ok(reasonOf(await commit(h)).includes("acknowledge: true"));
			assert.equal(await h.call("bash", { command: "git status" }), undefined, "reads stay open");
			assert.equal(reviews(h)["owner/repo"], before, "nothing is stored before acknowledgement");
			assert.ok((await h.tool("agentrails", { acknowledge: true })).includes("acknowledged agent-rails extension revision sha256:"));
			assert.notEqual(reviews(h)["owner/repo"], before);
			assert.equal(await commit(h), undefined);
			assert.ok((await h.tool("agentrails", { acknowledge: true })).includes("no extension change is waiting"));
			h.setSession("third");
			await h.emit("session_start");
			assert.ok(!messageText(await prompt(h, "work")).includes("First task"), "an acknowledged revision is not reviewed again");
		} finally { h.cleanup(); }
	});

	test("Git writes in another worktree of the reviewed repository are refused until acknowledged", async () => {
		const h = harness();
		const worktree = join(realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-review-wt-"))), "wt");
		try {
			h.govern();
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "base"], { cwd: h.root });
			await execute("git", ["worktree", "add", "-q", "-b", "agent/wt", worktree], { cwd: h.root });
			await changedExtension(h);
			await h.emit("session_start");
			await prompt(h, "work");
			for (const command of [`git -C '${worktree}' commit --allow-empty -m x`, `cd '${worktree}' && git commit --allow-empty -m x`]) {
				assert.ok(reasonOf(await h.call("bash", { command })).includes("acknowledge: true"), command);
			}
			const other = harness();
			try {
				assert.equal(await other.call("bash", { command: "git status" }), undefined);
				assert.equal(reasonOf(await h.call("bash", { command: `git -C '${other.root}' commit --allow-empty -m x` })).includes("acknowledge"), false,
					"another repository is not held by this review");
			} finally { other.cleanup(); }
			await h.tool("agentrails", { acknowledge: true });
			assert.equal(await h.call("bash", { command: `git -C '${worktree}' commit --allow-empty -m x` }), undefined);
		} finally { h.cleanup(); rmSync(join(worktree, ".."), { recursive: true, force: true }); }
	});

	test("failing config checks are in the task; an acknowledged revision asks for no second review", async () => {
		const h = harness({ guardrailsCommand: ["sh", "-c", "echo 'CONFIG.complete missing'; exit 1", "check"] });
		try {
			h.govern();
			await changedExtension(h);
			await h.emit("session_start");
			const task = messageText(await prompt(h, "work"));
			assert.ok(task.includes("guardrails check: exit 1") && task.includes("CONFIG.complete missing"), task);
			await h.tool("agentrails", { acknowledge: true });
			h.setSession("acknowledged");
			await h.emit("session_start");
			assert.ok(!messageText(await prompt(h, "work")).includes("First task"));
		} finally { h.cleanup(); }
	});

	test("extension-impact judges a Git revision pair in shadow: every outcome keeps the review task and is logged", async () => {
		const configDir = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-impact-")));
		const extension = join(configDir, "agent/extensions/agent-rails");
		const h = harness({ configRoot: configDir, extra: { extensionDir: extension } });
		const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", ...args], { cwd: configDir, timeout: 30_000 });
		const change = (subject: string) => {
			writeFileSync(join(extension, "index.ts"), `export const subject = ${JSON.stringify(subject)};\n`);
			git("add", "agent"); git("commit", "-qm", subject);
		};
		try {
			mkdirSync(extension, { recursive: true });
			git("init", "-q");
			writeFileSync(join(configDir, ".gitignore"), "node_modules/\n");
			git("add", ".gitignore");
			change("feat: first rails");
			h.config({ afterMerge: { argv: ["make", "sync"] } });
			h.govern();
			await h.emit("session_start");
			assert.match(reviews(h)["owner/repo"] ?? "", /^git:[0-9a-f]{40}$/);
			change("refactor: rename an internal helper");
			h.setSession("no-impact");
			await h.emit("session_start");
			const shadowed = messageText(await prompt(h, "work"));
			assert.ok(shadowed.includes("First task") && shadowed.includes("Extension impact: extension-impact/impact no"),
				`a shadow no keeps the review task: ${shadowed}`);
			await h.tool("agentrails", { acknowledge: true });
			assert.equal(reviews(h)["owner/repo"], `git:${git("rev-parse", "HEAD").toString().trim()}`);
			assert.equal(await commit(h), undefined);
			const judged = z.object({ config: z.record(z.string(), z.unknown()),
				change: z.object({ commit_subjects: z.array(z.string()), files: z.array(z.object({ path: z.string(), status: z.string() })), patch_excerpts: z.array(z.object({ path: z.string(), patch: z.string() })) }).passthrough() })
				.strict().parse(h.judged.calls.at(-1)?.state);
			const config = harnessConfig("owner/repo", { afterMerge: { argv: ["make", "sync"] } });
			assert.deepEqual(judged.config, {
				autonomy: config.autonomy, ci: config.ci, gates: config.gates, judgments: config.judgments, mergePolicies: config.mergePolicies,
				afterMerge: config.afterMerge, commands: config.commands,
			}, "extension-impact judges the config's rail sections, never its setup-owned sections");
			assert.deepEqual(judged.change.commit_subjects, ["refactor: rename an internal helper"]);
			assert.deepEqual(judged.change.files.map(file => `${file.status} ${file.path}`), ["M agent/extensions/agent-rails/index.ts"]);
			assert.ok(judged.change.patch_excerpts[0]?.patch.startsWith("--- a/agent/extensions/agent-rails/index.ts"));
			h.judged.scores["impact"] = 1;
			change("feat: affecting the rails");
			h.setSession("impact-yes");
			await h.emit("session_start");
			const task = messageText(await prompt(h, "work"));
			assert.ok(task.includes("First task") && task.includes("Extension impact: extension-impact/impact yes, P=1.00"), task);
			await h.tool("agentrails", { acknowledge: true });
			const { readJudgmentCalls } = await import("../agent/extensions/agent-rails/lib/judgment-calls.ts");
			assert.deepEqual(readJudgmentCalls(join(h.machine, "agent-rails", "agent-rails.db")).map(call => call.outcomes["impact"]), ["no", "yes"]);
			h.judged.model = "openrouter/typesafe/jev-1.14";
			change("feat: judged by another model");
			h.setSession("other-model");
			await h.emit("session_start");
			const refused = messageText(await prompt(h, "work"));
			assert.ok(refused.includes("Extension impact: not judged") && refused.includes("thresholds are tuned on typesafe/jev-1.14.0"), refused);
		} finally { h.cleanup(); rmSync(configDir, { recursive: true, force: true }); }
	});

	test("an extension-impact the repo config turns off is never judged and keeps the review task", async () => {
		const configDir = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-impact-off-")));
		const extension = join(configDir, "agent/extensions/agent-rails");
		const h = harness({ configRoot: configDir, extra: { extensionDir: extension } });
		const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", ...args], { cwd: configDir, timeout: 30_000 });
		const change = (subject: string) => {
			writeFileSync(join(extension, "index.ts"), `export const subject = ${JSON.stringify(subject)};\n`);
			git("add", "agent"); git("commit", "-qm", subject);
		};
		try {
			mkdirSync(extension, { recursive: true });
			git("init", "-q");
			writeFileSync(join(configDir, ".gitignore"), "node_modules/\n");
			git("add", ".gitignore");
			change("feat: first rails");
			h.govern();
			h.config({ judgments: { "extension-impact/impact": { enabled: false } } });
			await h.emit("session_start");
			change("refactor: rename an internal helper");
			h.setSession("impact-off");
			await h.emit("session_start");
			const task = messageText(await prompt(h, "work"));
			assert.ok(task.includes("First task") && task.includes("Extension impact: extension-impact/impact is off in this repository's config (not judged)"),
				`an off extension-impact keeps the review task: ${task}`);
			assert.equal(h.judged.calls.length, 0, "an off question makes no judge call");
			const { readJudgmentCalls } = await import("../agent/extensions/agent-rails/lib/judgment-calls.ts");
			assert.deepEqual(readJudgmentCalls(join(h.machine, "agent-rails", "agent-rails.db")), [], "an off question writes no decision store row");
		} finally { h.cleanup(); rmSync(configDir, { recursive: true, force: true }); }
	});

	test("a repository being onboarded only notifies and stores the new revision", async () => {
		const h = harness();
		try {
			await h.onboard();
			await changedExtension(h);
			await h.onboard();
			await h.emit("session_start");
			assert.ok(h.notes.some(note => note.includes("the agent-rails extension changed")), h.notes.join("; "));
			assert.equal(await prompt(h, "work"), undefined);
			assert.equal(await h.call("bash", { command: "git switch -c agent/next" }), undefined, "no review holds Git writes");
			h.setSession("again");
			await h.onboard();
			h.notes.length = 0;
			await h.emit("session_start");
			assert.ok(!h.notes.some(note => note.includes("the agent-rails extension changed")));
		} finally { h.cleanup(); }
	});

	test("a repository with no config gets no review: nothing is stored, notified or held", async () => {
		const h = harness();
		try {
			await h.emit("session_start");
			assert.equal(existsSync(join(h.machine, "reviews.json")), false);
			writeFileSync(join(h.machine, "extension", "index.ts"), "export const changed = true;\n");
			h.setSession("restarted");
			await h.emit("session_start");
			assert.equal(await prompt(h, "work"), undefined);
			assert.ok(!h.notes.some(note => note.includes("the agent-rails extension changed")), h.notes.join("; "));
		} finally { h.cleanup(); }
	});

	test("a Git config root uses the last commit touching the extension and diffs the extension path", async () => {
		const root = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-review-")));
		const exec = { exec: async (command: string, args: string[], options: { cwd: string }) => {
			try { return { code: 0, killed: false, stdout: (await execute(command, args, options)).stdout, stderr: "" }; }
			catch { return { code: 1, killed: false, stdout: "", stderr: "" }; }
		} };
		try {
			const extension = join(root, "agent/extensions/agent-rails");
			mkdirSync(extension, { recursive: true });
			const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", ...args], { cwd: root, timeout: 30_000 });
			git("init", "-q");
			writeFileSync(join(extension, "index.ts"), "export {};\n");
			git("add", "."); git("commit", "-qm", "one");
			const from = await extensionRevision(exec, root, extension);
			writeFileSync(join(root, "other.md"), "x\n");
			git("add", "."); git("commit", "-qm", "other");
			assert.equal(await extensionRevision(exec, root, extension), from, "paths outside the extension do not move the revision");
			writeFileSync(join(extension, "index.ts"), "export const x = 1;\n");
			mkdirSync(join(extension, "lib"));
			for (let file = 0; file < 30; file++) writeFileSync(join(extension, "lib", `part${file}.ts`), `export const part = ${file};\n`);
			writeFileSync(join(extension, "rails.yml"), "gitCommand: x\n");
			git("add", "."); git("commit", "-qm", "two");
			const to = await extensionRevision(exec, root, extension);
			assert.match(to, /^git:[0-9a-f]{40}$/);
			assert.notEqual(to, from);
			const diff = await extensionDiff(exec, root, extension, { from, to }) ?? "";
			assert.ok(diff.includes("agent/extensions/agent-rails/rails.yml") && !diff.includes("other.md"), diff);
			assert.ok(!diff.includes("part1.ts") && !diff.includes("index.ts"), `only paths that change setup are listed: ${diff}`);
			assert.ok(diff.includes("31 other files changed"), `the rest is one count: ${diff}`);
			assert.equal(await extensionDiff(exec, root, extension, { from: "sha256:x", to }), undefined);
		} finally { rmSync(root, { recursive: true, force: true }); }
	});
});

describe("handoffs", () => {
	test("the handoff tool writes HANDOFF.md at the worktree root and excludes it locally", async () => {
		const h = harness();
		try {
			h.govern();
			const reply = await h.tool("handoff", { content: "next: wire the judge" });
			assert.ok(reply.includes(join(h.root, "HANDOFF.md")), reply);
			assert.equal(readFileSync(join(h.root, "HANDOFF.md"), "utf8"), "next: wire the judge\n");
			await h.tool("handoff", { content: "next: second\n" });
			const exclude = readFileSync(join(h.root, ".git/info/exclude"), "utf8");
			assert.equal(exclude.split("\n").filter(line => line === "/HANDOFF.md").length, 1, exclude);
			assert.equal((await execute("git", ["status", "--porcelain", "--", "HANDOFF.md"], { cwd: h.root })).stdout, "");
		} finally { h.cleanup(); }
	});

	test.each(["onboarding", "governed"])("a staged HANDOFF.md refuses the commit (%s)", async name => {
		const h = harness();
		try {
			if (name === "governed") h.govern(); else await h.onboard();
			await h.tool("handoff", { content: "state" });
			await execute("git", ["add", "-f", "HANDOFF.md"], { cwd: h.root });
			const refused = await h.call("bash", { command: "git commit -m x" });
			assert.equal(isBlocked(refused), true);
			assert.ok(reasonOf(refused).includes("HANDOFF.md is staged"), reasonOf(refused));
			await execute("git", ["rm", "-q", "--cached", "HANDOFF.md"], { cwd: h.root });
			assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined);
		} finally { h.cleanup(); }
	});

	test("a new session receives the handoff and deletes it when its first turn ends", async () => {
		const h = harness();
		try {
			h.govern();
			await h.tool("handoff", { content: "carry on with step 3" });
			h.setSession("next");
			await h.emit("session_start");
			assert.ok(messageText(await prompt(h, "continue")).includes("carry on with step 3"));
			assert.equal(await prompt(h, "again"), undefined, "the handoff is given once");
			await h.emit("agent_end", { willContinue: true });
			assert.equal(existsSync(join(h.root, "HANDOFF.md")), true, "a continuing turn keeps it");
			await h.emit("agent_end");
			assert.equal(existsSync(join(h.root, "HANDOFF.md")), false);
			await h.tool("handoff", { content: "written in this session" });
			await h.emit("agent_end");
			assert.equal(existsSync(join(h.root, "HANDOFF.md")), true, "a handoff written by this session stays");
		} finally { h.cleanup(); }
	});

	test("a handoff rewritten before the turn ends is kept", async () => {
		const h = harness();
		try {
			h.govern();
			await h.tool("handoff", { content: "old" });
			h.setSession("next");
			await h.emit("session_start");
			await prompt(h, "continue");
			await h.tool("handoff", { content: "new" });
			await h.emit("agent_end");
			assert.equal(readFileSync(join(h.root, "HANDOFF.md"), "utf8"), "new\n");
		} finally { h.cleanup(); }
	});
});
