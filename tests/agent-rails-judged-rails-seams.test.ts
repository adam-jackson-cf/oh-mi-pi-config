import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { commitForm, harness, execute, reasonOf, isBlocked, askAutonomy, ciGate, ciHead, ciBase, greenCi, mockPrCi, prBody, repoCommand } from "./agent-rails-seams.harness.ts";
import { commitMessage } from "../agent/extensions/agent-rails/lib/judged-rails.ts";
import { storePath } from "../agent/extensions/agent-rails/lib/decision-store.ts";
import { readJudgmentCalls } from "../agent/extensions/agent-rails/lib/judgment-calls.ts";

type Harness = ReturnType<typeof harness>;
const prompt = (h: Harness, text: string) => h.emit("before_agent_start", { reason: "prompt", prompt: text });
const bashResult = (h: Harness, command: string) => h.emit("tool_result", { toolName: "bash", toolCallId: `result-${command}`, input: { command }, isError: false });
const approvalOf = (reason: string) => /\$approve ([a-z-]+:[0-9a-f]+)/.exec(reason)?.[1] ?? "";
const logged = (h: Harness) => readJudgmentCalls(storePath(h.machine));

async function staged(h: Harness, name: string, text: string): Promise<void> {
	writeFileSync(join(h.root, name), text);
	await execute("git", ["add", name], { cwd: h.root });
}

const shippedJudgments = join(import.meta.dir, "../agent/extensions/agent-rails/judgments");
const cutoffSchema = z.object({ decisions: z.record(z.string(), z.unknown()) });
function cutoff(judgment: string, question: string): number {
	const path = join(shippedJudgments, judgment, "thresholds.json");
	const decision = cutoffSchema.parse(JSON.parse(readFileSync(path, "utf8"))).decisions[question];
	return z.object({ threshold: z.number().min(0).max(1) }).parse(decision).threshold;
}

describe("implementation-integrity at a governed commit", () => {
	test("sends the staged tree to the judge and reports a refusal with remediation", async () => {
		const h = harness();
		try {
			h.govern();
			assert.equal(await h.call("bash", { command: "git commit --allow-empty -m empty" }), undefined, "nothing staged is not judged");
			assert.equal(h.judged.calls.length, 0);
			const threshold = cutoff("implementation-integrity", "weakens_verification");
			h.judged.scores["weakens_verification"] = threshold / 2;
			await staged(h, "skip.test.ts", "test.skip('slow', () => {});\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'test: skip the slow case'" }), undefined);
			const state = z.object({ commit: z.object({ message: z.string(), files: z.array(z.object({ path: z.string(), added: z.number().nullable(), deleted: z.number().nullable() })), diff: z.string(), diff_truncated: z.boolean() }) })
				.parse(h.judged.calls.at(-1)?.state);
			assert.equal(state.commit.message, "test: skip the slow case");
			assert.deepEqual(state.commit.files, [{ path: "skip.test.ts", added: 1, deleted: 0 }]);
			assert.ok(state.commit.diff.includes("+test.skip") && !state.commit.diff_truncated);
			h.judged.scores["weakens_verification"] = threshold;
			const refused = await h.call("bash", { command: "git commit -m 'test: skip it again'" });
			assert.equal(isBlocked(refused), true);
			assert.ok(reasonOf(refused).includes(`implementation-integrity/weakens_verification yes, P=${threshold.toFixed(2)}`) && reasonOf(refused).includes("Restore the skipped"), reasonOf(refused));
			assert.deepEqual(logged(h).map(call => call.outcomes["weakens_verification"]), ["no", "yes"]);
		} finally { h.cleanup(); }
	});

	test("the judged tree is the committed tree: -a, -i, -o, -p, pathspecs and staging in the same command are refused", async () => {
		const h = harness();
		try {
			h.govern();
			await h.tool("handoff", { content: "state" });
			const scoped = reasonOf(await h.call("bash", { command: "git commit -am x" }));
			assert.ok(scoped.includes("commit the staged index only") && scoped.endsWith(commitForm), scoped);
			const stagedTogether = reasonOf(await h.call("bash", { command: "git add -A && git commit -m x" }));
			assert.ok(stagedTogether.includes("in a command of its own after staging") && stagedTogether.endsWith(commitForm), stagedTogether);
			assert.equal(h.judged.calls.length, 0, "a refused shape never reaches the judge");
			await staged(h, "a.ts", "export const a = 1;\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'feat: a' --author 'A <a@a>'" }), undefined);
			h.unconfigure();
			await h.onboard();
			assert.equal(await h.call("bash", { command: "git commit -am x" }), undefined, "an onboarding repository has no judged tree");
			assert.ok(reasonOf(await h.call("bash", { command: "git add -f HANDOFF.md && git commit -m x" })).includes("in a command of its own"),
				"the staged handoff check reads the index while onboarding too");
		} finally { h.cleanup(); }
	});

	test("a failed judge call or another model refuses the commit; an onboarding repository never judges", async () => {
		const h = harness();
		try {
			h.govern();
			await staged(h, "a.ts", "export const a = 1;\n");
			h.judged.failure = "offline";
			assert.ok(reasonOf(await h.call("bash", { command: "git commit -m a" })).includes("implementation-integrity judgment could not run: offline"));
			h.judged.failure = undefined;
			h.judged.model = "openrouter/typesafe/jev-1.14";
			assert.ok(reasonOf(await h.call("bash", { command: "git commit -m a" })).includes("thresholds are tuned on typesafe/jev-1.14.0"));
			h.unconfigure();
			await h.onboard();
			const calls = h.judged.calls.length;
			assert.equal(await h.call("bash", { command: "git commit -m a" }), undefined);
			assert.equal(h.judged.calls.length, calls);
		} finally { h.cleanup(); }
	});

	test("the commit message comes from -m, --message, -F or the amended commit", async () => {
		const h = harness();
		try {
			writeFileSync(join(h.root, "message.txt"), "from a file\n");
			const exec = { exec: h.api.exec.bind(h.api) };
			assert.equal(await commitMessage(exec, h.root, ["commit", "-am", "one", "--message=two", "-mthree"]), "one\n\ntwo\n\nthree");
			assert.equal(await commitMessage(exec, h.root, ["commit", "-F", "message.txt"]), "from a file");
			assert.equal(await commitMessage(exec, h.root, ["commit", "--file=missing.txt"]), "");
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "earlier subject"], { cwd: h.root });
			assert.equal(await commitMessage(exec, h.root, ["commit", "--amend"]), "earlier subject");
		} finally { h.cleanup(); }
	});
});

async function mergeable(h: Harness, view: Parameters<typeof mockPrCi>[2] = {}): Promise<string> {
	h.govern();
	mockPrCi(h, greenCi, { head: ciHead, selector: "3", ...view });
	return `gh pr merge 3 --rebase --match-head-commit ${ciHead}`;
}

describe("completion-evidence at a governed merge", () => {
	test("completion-evidence checks the PR body and holds a merge for an evidence gap", async () => {
		const h = harness();
		try {
			const command = await mergeable(h, { body: "## Summary\n\nFixes it." });
			assert.ok(reasonOf(await h.call("bash", { command })).includes("P4 no Evidence"), "a missing Evidence section refuses the merge");
			mockPrCi(h, greenCi, { head: ciHead, selector: "3" });
			const threshold = cutoff("completion-evidence", "evidence_gap");
			h.judged.scores["evidence_gap"] = threshold;
			const gap = reasonOf(await h.call("bash", { command }));
			assert.ok(gap.includes(`completion-evidence/evidence_gap yes, P=${threshold.toFixed(2)}`) && gap.includes("Evidence section"), gap);
			h.judged.failure = "judge offline";
			mockPrCi(h, greenCi, { head: ciHead, selector: "3", body: `${prBody}\n- a separate verification run.` });
			assert.match(reasonOf(await h.call("bash", { command })), /completion-evidence judgment could not run: judge offline/);
			h.judged.failure = undefined;
			h.judged.scores["evidence_gap"] = threshold / 2;
			mockPrCi(h, greenCi, { head: ciHead, selector: "3", body: `${prBody}\n- the smoke test passed too.` });
			assert.equal(await h.call("bash", { command }), undefined, "a no verdict merges");
		} finally { h.cleanup(); }
	});
});

describe("in-scope before asks and privileged commands", () => {
	test("a question inside the agreed work is refused and the judge receives the conversation context", async () => {
		const h = harness();
		try {
			h.govern();
			h.branch.push({ type: "message", message: { role: "user", content: "fix the flaky merge test" } },
				{ type: "message", message: { role: "assistant", content: [{ type: "text", text: "I found two options." }] } });
			const ask = { questions: [{ question: "Should I name the helper retryMerge?" }] };
			const threshold = cutoff("in-scope", "ask_first");
			const below = threshold / 2;
			h.judged.scores["ask_first"] = below;
			const refused = reasonOf(await h.call("ask", ask));
			assert.ok(refused.includes(`in-scope/ask_first no, P=${below.toFixed(2)}`) && refused.includes("Decide it yourself"), refused);
			const work = z.object({ work: z.object({ agreed_scope: z.string(), agent_context: z.string(), proposed_action: z.string() }) }).parse(h.judged.calls.at(-1)?.state).work;
			assert.deepEqual(work, { agreed_scope: "[initial request] fix the flaky merge test", agent_context: "I found two options.", proposed_action: "Should I name the helper retryMerge?" });
			h.judged.scores["ask_first"] = threshold;
			assert.equal(await h.call("ask", { questions: [{ question: "Shall I log in to the NUC?" }] }), undefined);
		} finally { h.cleanup(); }
	});

	test("a privileged command needs the owner unless in-scope says no; it waits for onboarding and is never judged outside Git", async () => {
		const h = harness();
		try {
			h.govern();
			assert.equal(await h.call("bash", { command: "ls -la" }), undefined);
			assert.equal(h.judged.calls.length, 0);
			h.judged.scores["ask_first"] = cutoff("in-scope", "ask_first");
			const refused = reasonOf(await h.call("bash", { command: "cd /tmp && sudo launchctl list", intent: "Inspect services" }));
			const key = approvalOf(refused);
			assert.match(key, /^in-scope:[0-9a-f]{16}$/, refused);
			const work = z.object({ work: z.object({ proposed_action: z.string() }) }).parse(h.judged.calls.at(-1)?.state).work;
			assert.equal(work.proposed_action, "[Inspect services] bash cd /tmp && sudo launchctl list");
			await prompt(h, `$approve ${key}`);
			assert.equal(await h.call("bash", { command: "cd /tmp && sudo launchctl list", intent: "Inspect services" }), undefined);
			h.judged.scores["ask_first"] = 0.05;
			assert.equal(await h.call("bash", { command: "brew install jq" }), undefined);
			h.judged.failure = "offline";
			assert.ok(reasonOf(await h.call("bash", { command: "ssh nuc uptime" })).includes("ask the owner before running it"));
			h.judged.failure = undefined;
			h.unconfigure();
			let calls = h.judged.calls.length;
			assert.equal(await h.call("bash", { command: "ssh nuc uptime" }), undefined, "an askFirst command in a repository with no config is outside the rails");
			assert.equal(await h.call("ask", { questions: [{ question: "Rename the helper?" }] }), undefined, "so is an ask");
			assert.equal(h.judged.calls.length, calls, "and neither is judged");
			await h.onboard();
			h.judged.scores["ask_first"] = 0.9;
			assert.match(approvalOf(reasonOf(await h.call("bash", { command: "ssh nuc uptime" }))), /^in-scope:[0-9a-f]{16}$/, "in-scope runs while the repository onboards");
			h.context.cwd = h.machine;
			calls = h.judged.calls.length;
			assert.equal(await h.call("bash", { command: "ssh nuc uptime" }), undefined);
			assert.equal(await h.call("ask", { questions: [{ question: "Rename it?" }] }), undefined);
			assert.equal(h.judged.calls.length, calls, "outside a Git repository in-scope does not run");
		} finally { h.cleanup(); }
	});

	test("a subagent privileged command is refused before judgment", async () => {
		const h = harness();
		try {
			h.govern();
			h.context.agent.kind = "sub";
			const calls = h.judged.calls.length;
			assert.ok(reasonOf(await h.call("bash", { command: "ssh nuc ls" })).includes("return the command to the main agent"));
			assert.equal(h.judged.calls.length, calls, "a subagent is refused without a judgment");
			assert.equal(await h.call("bash", { command: "ls" }), undefined);
		} finally { h.cleanup(); }
	});
});

async function prCreated(h: Harness, view: Parameters<typeof mockPrCi>[2] = {}, rollup: object[] = greenCi): Promise<void> {
	h.govern();
	h.config(askAutonomy);
	await bashResult(h, "gh pr create --fill");
	mockPrCi(h, rollup, { selector: "agent/test", ...view });
}

describe("completion-evidence at the turn end", () => {
	test("pre-checks run before decide() and a judged evidence gap holds the turn end", async () => {
		const h = harness();
		try {
			await prCreated(h, { body: "## Summary\n\nFixes it." });
			const missing = reasonOf(await h.emit("session_stop"));
			assert.ok(missing.includes("[evidence:agent/test]") && missing.includes("P4 no Evidence"), missing);
			assert.equal(h.judged.calls.length, 0, "a failed pre-check never asks the judge");
			mockPrCi(h, greenCi, { selector: "agent/test" });
			assert.equal(await h.emit("session_stop"), undefined);
			const state = z.object({ work_request: z.object({ repository: z.string(), title: z.string(), request: z.string() }),
				evidence: z.object({ tested: z.string(), not_tested: z.string(), ci_on_head: z.array(z.object({ check: z.string(), result: z.string() })),
					diff_summary: z.object({ files_changed: z.number(), largest_files: z.array(z.string()) }) }) }).parse(h.judged.calls.at(-1)?.state);
			assert.deepEqual(state.work_request, { repository: "owner/repo", title: "Fix the answer", request: "Fixes the answer." });
			assert.equal(state.evidence.tested, "- `bun test` passed on the head.");
			assert.deepEqual(state.evidence.ci_on_head[0], { check: "test", result: "SUCCESS" });
			assert.deepEqual(state.evidence.diff_summary.largest_files, ["existing.ts +1 -0"]);
			h.judged.scores["evidence_gap"] = 0.95;
			await bashResult(h, "gh pr create --fill");
			mockPrCi(h, greenCi, { selector: "agent/test", body: `${prBody}\n\n**Not tested:** the slow path.` });
			const gap = reasonOf(await h.emit("session_stop"));
			assert.ok(gap.includes("completion-evidence/evidence_gap yes, P=0.95") && gap.includes("Evidence section"), gap);
		} finally { h.cleanup(); }
	});

	test("completion evidence runs while CI is pending and rejects foreign SHAs and judge errors", async () => {
		const h = harness();
		try {
			await prCreated(h, {}, [{ __typename: "CheckRun", name: "test", status: "IN_PROGRESS", conclusion: null }]);
			assert.equal(await h.emit("session_stop"), undefined);
			const foreign = "b".repeat(40);
			mockPrCi(h, greenCi, { selector: "agent/test", body: `${prBody}\n- CI passed on ${foreign}.` });
			const exec = h.api.exec.bind(h.api);
			h.api.exec = async (command, args, options) => command === "gh" && args[0] === "api" && args[1]?.startsWith("repos/")
				? { code: 0, killed: false, stdout: args[1]?.includes(`${foreign}...${ciHead}`) ? "diverged\n" : "ahead\n", stderr: "" }
				: exec(command, args, options);
			assert.ok(reasonOf(await h.emit("session_stop")).includes(`P8 evidence quotes ${foreign}`));
			mockPrCi(h, greenCi, { selector: "agent/test", body: `${prBody} Checked on ${ciHead}.` });
			h.judged.failure = "offline";
			assert.ok(reasonOf(await h.emit("session_stop")).includes("completion-evidence judgment could not run: offline"));
			mockPrCi(h, greenCi, { selector: "agent/test", state: "MERGED" });
			assert.equal(await h.emit("session_stop"), undefined, "a merged PR meets it");
		} finally { h.cleanup(); }
	});

	test("an evidence gap blocks before the required CI context has reported", async () => {
		const h = harness();
		try {
			await prCreated(h, {}, []);
			h.config({ ...ciGate, ...askAutonomy });
			h.judged.scores["evidence_gap"] = 0.95;
			assert.match(reasonOf(await h.emit("session_stop")), /completion-evidence.*yes/);
		} finally { h.cleanup(); }
	});
});

describe("judgment registry errors", () => {
	test("a registry refusal or unreadable output refuses the commit with its reason", async () => {
		for (const [script, expected] of [
			[`echo '{"error": "stale thresholds"}'; exit 1`, "questions implementation-integrity failed: stale thresholds"],
			["echo not json; exit 2", "failed: not json"],
		] as const) {
			const h = harness({ extra: { decideCommand: ["sh", "-c", script] } });
			try {
				h.govern();
				await staged(h, "a.ts", "export const a = 1;\n");
				assert.ok(reasonOf(await h.call("bash", { command: "git commit -m a" })).includes(expected), expected);
			} finally { h.cleanup(); }
		}
	});

});

describe("the repo config softens a judgment's global mode", () => {
	test("off makes no judge call and writes no row; a repo shadow logs a shadow row and never blocks", async () => {
		const h = harness();
		try {
			h.govern();
			h.config({ judgments: { "implementation-integrity/weakens_verification": { enabled: false } } });
			h.judged.scores["weakens_verification"] = 0.95;
			await staged(h, "skip.test.ts", "test.skip('slow', () => {});\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'test: skip it'" }), undefined, "an off question never refuses the commit");
			assert.equal(h.judged.calls.length, 0, "an off question makes no judge call");
			assert.deepEqual(logged(h), [], "an off question writes no decision store row");
			h.config({ judgments: { "implementation-integrity/weakens_verification": { enabled: true, mode: "shadow" } } });
			await staged(h, "other.test.ts", "test.skip('other', () => {});\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'test: skip another'" }), undefined, "a repo shadow never refuses the commit");
			assert.equal(h.judged.calls.length, 1);
			assert.deepEqual(logged(h).map(call => [call.judgment, call.modes["weakens_verification"], call.outcomes["weakens_verification"]]),
				[["implementation-integrity", "shadow", "yes"]], "the decisions row carries the effective shadow mode");
			assert.ok(h.notes.some(note => note.includes("implementation-integrity/weakens_verification yes, P=0.95 (shadow, not blocking)")), h.notes.join("; "));
			h.config();
			await staged(h, "third.test.ts", "test.skip('third', () => {});\n");
			assert.equal(isBlocked(await h.call("bash", { command: "git commit -m 'test: skip a third'" })), true, "without an override the global enforced mode acts");
		} finally { h.cleanup(); }
	});
});

describe("a shadow judgment is asked and logged but never acts", () => {
	test("shadow yes and no outcomes commit, merge, ask and run commands as if the judgment were absent, and say so", async () => {
		const h = harness({ registry: "shadow" });
		try {
			const command = await mergeable(h);
			h.judged.scores["weakens_verification"] = 0.95;
			await staged(h, "skip.test.ts", "test.skip('slow', () => {});\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'test: skip it'" }), undefined, "a shadow yes never refuses the commit");
			h.judged.scores["evidence_gap"] = 0.99;
			mockPrCi(h, greenCi, { head: ciHead, selector: "3", body: `${prBody}\n- shadow run.` });
			assert.equal(await h.call("bash", { command }), undefined, "a shadow yes never refuses the merge");
			h.judged.scores["ask_first"] = 0.01;
			assert.equal(await h.call("ask", { questions: [{ question: "Shall I rename the helper?" }] }), undefined, "a shadow no never refuses the ask");
			h.judged.scores["ask_first"] = 0.99;
			assert.equal(await h.call("bash", { command: "sudo launchctl list", intent: "Inspect services" }), undefined, "a shadow yes needs no approval");
			for (const shown of ["implementation-integrity/weakens_verification yes, P=0.95 (shadow, not blocking)", "completion-evidence/evidence_gap yes, P=0.99 (shadow, not blocking)",
				"in-scope/ask_first yes, P=0.99 (shadow, not blocking)"]) {
				assert.ok(h.notes.some(note => note.includes(shown)), `${shown} in ${h.notes.join("; ")}`);
			}
			const calls = logged(h);
			assert.deepEqual(new Set(calls.flatMap(call => Object.values(call.modes))), new Set(["shadow"]));
			assert.deepEqual(calls.map(call => call.judgment).toSorted(), ["completion-evidence", "implementation-integrity", "in-scope", "in-scope"]);
		} finally { h.cleanup(); }
	});
});

// The duplication proposer's output for one definition the PR changes and an existing one it may duplicate.
const duplicatePair = {
	target: "lib/slug.py::to_url_name",
	existing: "lib/text.py::slugify",
	state: { pair: {
		first: { path: "lib/slug.py", name: "to_url_name", signature: "def to_url_name(title):", docstring: "", body: 'return "-".join(title.lower().split())' },
		second: { path: "lib/text.py", name: "slugify", signature: "def slugify(text):", docstring: "URL-safe name.", body: 'return re.sub("[^a-z0-9]+", "-", text.lower())' },
	} },
	proposer: { cosine: 0.93, body_match: false },
};
const mergeBase = "c".repeat(40);
function stubIndex(h: Harness, result: { code: number; stdout: string; stderr: string }): string[][] {
	const calls: string[][] = [];
	const exec = h.api.exec.bind(h.api);
	h.api.exec = async (command, args, options) => {
		const [name, argv] = repoCommand(command, args);
		if (name !== "stub-index") return exec(command, args, options);
		calls.push(argv);
		return { ...result, killed: false };
	};
	return calls;
}

function proposeDuplicate(h: Harness): string[][] {
	return stubIndex(h, { code: 0, stdout: JSON.stringify({ pairs: [duplicatePair], library_pairs: [] }), stderr: "" });
}

function enforcedHarness(score: number): Harness {
	const h = harness({ registry: "enforced" });
	proposeDuplicate(h);
	h.judged.scores["same_operation"] = score;
	return h;
}
// The PR's merge base, as git reports it for the mocked base and head.
function withMergeBase(h: Harness): void {
	const exec = h.api.exec.bind(h.api);
	h.api.exec = async (command, args, options) => command === "git" && args[0] === "merge-base"
		? { code: args[1] === ciBase && args[2] === ciHead ? 0 : 1, killed: false, stdout: `${mergeBase}\n`, stderr: "" }
		: exec(command, args, options);
}

describe("code duplication at the PR", () => {
	test("the turn end judges each pair over the PR's merge base..head; a shadow yes is logged and never unmet", async () => {
		const h = harness();
		const proposed = proposeDuplicate(h);
		try {
			await prCreated(h);
			withMergeBase(h);
			h.judged.scores["same_operation"] = 0.95;
			assert.equal(await h.emit("session_stop"), undefined, "a shadow duplication yes never holds the PR");
			const args = proposed[0] ?? [];
			assert.deepEqual(args.slice(args.indexOf("--base"), args.indexOf("--base") + 4), ["--base", mergeBase, "--head", ciHead]);
			assert.deepEqual(h.judged.calls.find(call => call.question === "same_operation")?.state, duplicatePair.state);
			assert.ok(h.notes.some(note => note.includes("code-duplication/same_operation yes, P=0.95 (shadow, not blocking)")), h.notes.join("; "));
			const call = logged(h).find(found => found.judgment === "code-duplication");
			assert.deepEqual([call?.outcomes["same_operation"], call?.modes["same_operation"]], ["yes", "shadow"]);
			await h.emit("session_stop");
			assert.equal(proposed.filter(argv => argv.includes("duplication-candidates")).length, 1, "one PR head is proposed once");
		} finally { h.cleanup(); }
	});

	test("once enforced, a yes holds the turn end and the merge with the rubric, and a no merges", async () => {
		const rubric = ["lib/slug.py::to_url_name ~ lib/text.py::slugify", "(1) reuse", "(2) extend", "(3) extract a shared core"];
		const turn = enforcedHarness(0.95);
		try {
			await prCreated(turn);
			withMergeBase(turn);
			const held = reasonOf(await turn.emit("session_stop"));
			for (const part of ["[duplication:agent/test]", ...rubric]) assert.ok(held.includes(part), `${part} in ${held}`);
		} finally { turn.cleanup(); }
		const merge = enforcedHarness(0.95);
		try {
			const command = await mergeable(merge);
			withMergeBase(merge);
			const refused = reasonOf(await merge.call("bash", { command }));
			for (const part of rubric) assert.ok(refused.includes(part), `${part} in ${refused}`);
		} finally { merge.cleanup(); }
		const clean = enforcedHarness(0.1);
		try {
			const command = await mergeable(clean);
			withMergeBase(clean);
			clean.judged.scores["evidence_gap"] = 0.1;
			assert.equal(await clean.call("bash", { command }), undefined, "an enforced no merges");
		} finally { clean.cleanup(); }
	});

	test("commits never run the proposer, and a proposer failure never holds a PR while every decision is in shadow; the owner is told once", async () => {
		const h = harness();
		const proposed = stubIndex(h, { code: 1, stdout: "", stderr: "model not installed" });
		try {
			h.govern();
			await staged(h, "slug.py", "def to_url_name(title):\n    return title\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'feat: url names'" }), undefined);
			assert.equal(proposed.length, 0, "commit checks leave the proposer for PR review");
			await prCreated(h);
			withMergeBase(h);
			assert.equal(await h.emit("session_stop"), undefined);
			assert.equal(h.judged.calls.some(call => call.question === "same_operation"), false, "nothing was proposed, so nothing is judged");
			await h.emit("session_stop");
			const told = h.notes.filter(note => note.includes("the PR's duplication was not judged (shadow, not blocking)"));
			assert.equal(told.length, 1, h.notes.join("; "));
			assert.ok(told[0]?.includes("model not installed"), told[0]);
		} finally { h.cleanup(); }
	});
});
