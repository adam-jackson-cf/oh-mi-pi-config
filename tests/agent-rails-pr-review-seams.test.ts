import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { test } from "bun:test";
import { withStore } from "../agent/extensions/agent-rails/lib/decision-store.ts";
import { ciHead, execute, greenCi, harness, mockPrCi, reasonOf, type ConfigPatch, type Harness } from "./agent-rails-seams.harness.ts";

const branch = "agent/test";
const command = `gh pr merge 3 --rebase --match-head-commit ${ciHead}`;
const finding = { file: "src/checkout.ts", line: 18, journey_impact: "Customers lose the basket", problem: "Cancellation empties the basket", fix: "Keep it until payment succeeds" };
const pass = { status: "pass", summary: "The checkout journeys work", findings: [] };
const thread = { isResolved: false, isOutdated: false, path: finding.file, line: finding.line, comments: { nodes: [{ author: { login: "reviewer" }, body: "Keep items after cancellation" }] } };
const noMerge = { autonomy: { merge: "ask" } } satisfies ConfigPatch;

async function track(h: Harness, view: Parameters<typeof mockPrCi>[2] = {}) {
	mockPrCi(h, [], { selector: branch, ...view });
	await h.emit("tool_result", { toolName: "bash", toolCallId: "create", input: { command: `gh pr create --head ${branch} --draft` } });
}
function merge(h: Harness, view: Parameters<typeof mockPrCi>[2] = {}, checks = greenCi) {
	mockPrCi(h, checks, { selector: "3", ...view });
	return h.call("bash", { command });
}
function codes(h: Harness) {
	return withStore(db => db.query<{ code: string }, []>("SELECT code FROM rail_events").all().map(row => row.code), h.options.storePath);
}

test("babysitting and merging report active GitHub threads, including later pages", async () => {
	const h = harness({ extra: { reviewTransport: async () => { throw new Error("the merge should first check GitHub"); } } });
	try {
		h.config(noMerge);
		const view = { reviewPages: [[{ ...thread, isResolved: true }], [thread]] };
		await track(h, view);
		const obligation = reasonOf(await h.emit("session_stop"));
		assert.match(obligation, /\[pr:agent\/test\].*GitHub review blockers/);
		assert.match(obligation, /src\/checkout\.ts:18 \(@reviewer\): Keep items after cancellation/);
		const blocked = reasonOf(await merge(h, view));
		assert.match(blocked, /src\/checkout\.ts:18 \(@reviewer\)/);
		assert.doesNotMatch(blocked, /local gpt/);
		assert.ok(codes(h).includes("merge-unresolved-comments"));
	} finally { h.cleanup(); }
});

test("changes requested and unreadable GitHub reviews fail closed, resolved and outdated threads allow merge", async () => {
	const h = harness();
	try {
		h.govern();
		assert.match(reasonOf(await merge(h, { state: "CLOSED" })), /only an open PR can merge/);
		assert.match(reasonOf(await merge(h, { reviewFailure: true })), /cannot verify GitHub review threads/);
		assert.match(reasonOf(await merge(h, { reviewDecision: "CHANGES_REQUESTED" })), /CHANGES_REQUESTED/);
		await track(h, { reviewDecision: "CHANGES_REQUESTED" });
		assert.match(reasonOf(await h.emit("session_stop")), /\[pr:agent\/test\].*review blockers[\s\S]*CHANGES_REQUESTED/);
		assert.equal(await merge(h, { reviewPages: [[{ ...thread, isResolved: true }, { ...thread, isOutdated: true }]] }), undefined);
	} finally { h.cleanup(); }
});

test("a review thread opened during Sol qualification blocks the merge", async () => {
	let reviewed = false;
	let queries = 0;
	const h = harness({ extra: { reviewTransport: async () => {
		assert.equal(queries, 1);
		reviewed = true;
		return JSON.stringify(pass);
	} } });
	try {
		h.govern();
		const blocked = await merge(h, { reviewPagesNow: () => {
			queries++;
			return reviewed ? [[thread]] : [[]];
		} });
		assert.match(reasonOf(blocked), /GitHub review blockers.*\n- .*Keep items after cancellation/);
		assert.equal(queries, 2);
	} finally { h.cleanup(); }
});

test("extension decision-store writes are refused from an ungoverned repository", async () => {
	const h = harness({ remote: "https://example.invalid/owner/repo.git" });
	try {
		const path = h.options.storePath;
		assert.ok(path);
		assert.match(reasonOf(await h.call("edit", { path })), /is rail state/);
		assert.match(reasonOf(await h.call("bash", { command: `printf x > '${path}'` })), /writes near rail state/);
		assert.equal(await h.call("bash", { command: `cat '${path}'` }), undefined);
	} finally { h.cleanup(); }
});

test("Sol findings arrive during draft babysitting and hold merge before judgments, CI and autonomy", async () => {
	const review = { status: "findings", summary: "Repair cancellation first", findings: [finding] };
	const h = harness({ extra: { reviewTransport: async () => JSON.stringify(review) } });
	try {
		h.config({ ...noMerge, ci: { enabled: true, runner: "github-actions", requiredContext: "test" } });
		await track(h);
		assert.match(reasonOf(await h.emit("session_stop")), /\[review:agent\/test\].*found material issues/);
		const blocked = reasonOf(await merge(h, { body: "Missing evidence" }, []));
		assert.match(blocked, /Fix: Keep it until payment succeeds/);
		assert.doesNotMatch(blocked, /completion pre-checks|required CI context|autonomy\.merge/);
		assert.ok(codes(h).includes("merge-local-review"));
	} finally { h.cleanup(); }
});

test("local reviewer errors hold the merge, and disabling the gate skips it", async () => {
	const h = harness({ extra: { reviewTransport: async () => { throw new Error("Codex is offline"); } } });
	try {
		h.govern();
		assert.match(reasonOf(await merge(h)), /review.*failed: Codex is offline/);
		h.config({ gates: { localReview: false } });
		assert.equal(await merge(h), undefined);
		const statuses = withStore(db => db.query("SELECT status FROM pr_reviews").all(), h.options.storePath);
		assert.deepEqual(statuses, [{ status: "error" }]);
	} finally { h.cleanup(); }
});

function structureHarness() {
	const candidate = { path: "src/models/order.py", language: "python", state: { file: { path: "src/models/order.py" } } };
	const pair = { id: "get_order ~ fetch_order", language: "python", proposer_score: 0.8,
		state: { first: { name: "get_order" }, second: { name: "fetch_order" } } };
	const output = JSON.stringify({ pairs: [pair], candidates: [candidate] });
	return harness({ extra: {
		guardrailsStructureCommand: ["sh", "-c", 'printf "%s" "$0"', output],
		guardrailsIndexCommand: ["sh", "-c", 'printf "%s" "$0"', JSON.stringify({ candidates: [candidate], pairs: [], library_pairs: [] })],
	} });
}

function structureRows(h: Harness) {
	return withStore(db => db.query<{ question: string; mode: string; outcome: string; combined_score: number }, [string]>(
		"SELECT question, mode, outcome, combined_score FROM decisions WHERE judgment = 'structure-naming' AND source = 'jev' AND repo = 'owner/repo' AND trigger = 'pr' AND commit_sha = ? ORDER BY rowid",
	).all(ciHead), h.options.storePath);
}

test("structure-naming judges all proposer families, records debiased scores and reuses a pass after restart", async () => {
	const h = structureHarness();
	try {
		h.config(noMerge);
		h.judged.scores["home_folder_fits"] = 1;
		await track(h);
		assert.equal(await h.emit("session_stop"), undefined);
		const rows = structureRows(h);
		assert.deepEqual(rows.map(row => row.question), ["technical_kind_grouping", "same_thing", "consumer_placement", "home_folder_fits", "home_folder"]);
		assert.equal(rows.find(row => row.question === "home_folder")?.combined_score, 0.5, "opposite first options average to 0.5");
		assert.equal(rows.find(row => row.question === "same_thing")?.outcome, "pass");
		h.restart();
		h.judged.scores["same_thing"] = 1;
		h.config();
		assert.equal(await merge(h), undefined);
		assert.deepEqual(structureRows(h), rows);
		assert.match(reasonOf(await merge(h, { baseHead: "c".repeat(40) })), /structure-naming findings.*get_order ~ fetch_order/);
		h.restart();
		assert.equal(await merge(h), undefined, "retargeting back to the first base reuses only its own pass");
	} finally { h.cleanup(); }
});

test("the enforced name-pair flag blocks babysitting and merge, while shadow logs and off skips", async () => {
	const h = structureHarness();
	try {
		h.govern();
		h.judged.scores["same_thing"] = 1;
		await track(h);
		assert.match(reasonOf(await h.emit("session_stop")), /\[structure:agent\/test\].*get_order ~ fetch_order/);
		assert.match(reasonOf(await merge(h)), /structure-naming findings.*get_order ~ fetch_order/);
		assert.ok(codes(h).includes("merge-structure"));
		h.config({ judgments: { "structure-naming/same_thing": { enabled: true, mode: "shadow" } } });
		assert.equal(await merge(h), undefined);
		h.config({ judgments: { "structure-naming/same_thing": { enabled: false } } });
		assert.equal(await merge(h), undefined);
		assert.deepEqual(structureRows(h).filter(row => row.question === "same_thing"), [
			{ question: "same_thing", mode: "enforced", outcome: "flag", combined_score: 0.8 },
			{ question: "same_thing", mode: "shadow", outcome: "flag", combined_score: 0.8 },
		]);
	} finally { h.cleanup(); }
});

test("a turn-end Sol pass admits the stored exact head after the extension restarts", async () => {
	let result = JSON.stringify(pass);
	const h = harness({ extra: { reviewTransport: async () => result } });
	try {
		h.config(noMerge);
		await track(h);
		assert.equal(await h.emit("session_stop"), undefined);
		h.restart();
		h.config();
		result = JSON.stringify({ status: "findings", summary: "Checkout is broken", findings: [finding] });
		assert.equal(await merge(h), undefined);
		const stored = withStore(db => db.query("SELECT head_sha, model, status FROM pr_reviews").all(), h.options.storePath);
		assert.deepEqual(stored, [{ head_sha: ciHead, model: "gpt-6.1-sol", status: "pass" }]);
		assert.match(reasonOf(await merge(h, { baseHead: "c".repeat(40) })), /found material issues/);
		assert.equal(await merge(h), undefined);
	} finally { h.cleanup(); }
});

test("the default local review calls Codex with the pinned model and sends the exact diff on stdin", async () => {
	const h = harness();
	try {
		const bin = join(h.machine, "bin");
		mkdirSync(bin);
		const git = (args: string[]) => execute("git", ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", ...args], { cwd: h.root });
		await git(["commit", "--allow-empty", "-qm", "base"]);
		const base = (await git(["rev-parse", "HEAD"])).stdout.trim();
		const tree = (await git(["rev-parse", "HEAD^{tree}"])).stdout.trim();
		const baseTip = (await git(["commit-tree", tree, "-p", base, "-m", "advance base"])).stdout.trim();
		await git(["add", "existing.ts"]);
		await git(["commit", "-qm", "fix checkout"]);
		const head = (await git(["rev-parse", "HEAD"])).stdout.trim();
		writeFileSync(join(bin, "codex"), [
			"#!/bin/sh", "set -eu", 'test "$1 $2 $3" = "exec -m gpt-6.1-sol"',
			'test "$4" = "-c" && test "$5" = \'model_reasoning_effort="medium"\' && test "$6 $7" = "-s read-only"',
			"shift 7", "output=", "schema=", "stdin=",
			'while [ "$#" -gt 0 ]; do',
			'  case "$1" in',
			'    --base) exit 40 ;;',
			'    --ephemeral) shift ;;',
			'    --output-schema) schema="$2"; shift 2 ;;',
			'    -o) output="$2"; shift 2 ;;',
			'    -) stdin=1; shift ;;',
			'    *) exit 41 ;;',
			"  esac",
			"done",
			'test -f "$schema" && test "$stdin" = 1 && test -n "$output"',
			`grep -F 'git diff ${base}..${head} --' >/dev/null`,
			`printf '%s' '${JSON.stringify(pass)}' > "$output"`,
		].join("\n"), { mode: 0o755 });
		const runner = join(h.machine, "review.ts");
		const reviewModule = resolve(import.meta.dir, "../agent/extensions/agent-rails/lib/local-review.ts");
		const target = { cwd: h.root, repo: "owner/repo", pr: 3, base: baseTip, head, title: "Fix checkout", body: "Keep the basket" };
		writeFileSync(runner, [
			`import { localReview } from ${JSON.stringify(reviewModule)};`,
			`const reason = await localReview(${JSON.stringify(h.options.storePath)})(${JSON.stringify(target)});`,
			"if (reason) throw new Error(reason);",
		].join("\n"));
		const child = Bun.spawn({
			cmd: [process.execPath, runner], cwd: h.root, timeout: 10_000, stdout: "ignore", stderr: "pipe",
			env: { PATH: `${bin}:${process.env["PATH"] ?? ""}`, HOME: h.machine },
		});
		const [exit, stderr] = await Promise.all([child.exited, new Response(child.stderr).text()]);
		assert.equal(exit, 0, stderr);
		const saved = withStore(db => db.query("SELECT head_sha, base_sha, model, status FROM pr_reviews").all(), h.options.storePath);
		assert.deepEqual(saved, [{ head_sha: head, base_sha: base, model: "gpt-6.1-sol", status: "pass" }]);
	} finally { h.cleanup(); }
});
