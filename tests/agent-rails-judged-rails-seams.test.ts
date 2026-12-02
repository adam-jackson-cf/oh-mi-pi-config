import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { commitForm, harness, execute, reasonOf, isBlocked, askAutonomy, ciGate, harnessConfig, ciHead, ciBase, greenCi, mockPrCi, proveResult, structureResult, prBody } from "./agent-rails-seams.harness.ts";
import { commitMessage, evidenceText, impactConfig, scopeState, sections } from "../agent/extensions/agent-rails/lib/judged-rails.ts";
import { Approvals, clip, registryDecide } from "../agent/extensions/agent-rails/lib/judge.ts";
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

describe("implementation-integrity at a governed commit", () => {
	test("no commits, yes refuses with remediation, escalate needs the owner's approval line", async () => {
		const h = harness({ registry: "banded" });
		try {
			h.govern();
			assert.equal(await h.call("bash", { command: "git commit --allow-empty -m empty" }), undefined, "nothing staged is not judged");
			assert.equal(h.judged.calls.length, 0);
			await staged(h, "skip.test.ts", "test.skip('slow', () => {});\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'test: skip the slow case'" }), undefined);
			const state = z.object({ commit: z.object({ message: z.string(), files: z.array(z.object({ path: z.string(), added: z.number().nullable(), deleted: z.number().nullable() })), diff: z.string(), diff_truncated: z.boolean() }) })
				.parse(h.judged.calls.at(-1)?.state);
			assert.equal(state.commit.message, "test: skip the slow case");
			assert.deepEqual(state.commit.files, [{ path: "skip.test.ts", added: 1, deleted: 0 }]);
			assert.ok(state.commit.diff.includes("+test.skip") && !state.commit.diff_truncated);
			h.judged.scores["weakens_verification"] = 0.95;
			const refused = await h.call("bash", { command: "git commit -m 'test: skip it again'" });
			assert.equal(isBlocked(refused), true);
			assert.ok(reasonOf(refused).includes("implementation-integrity/weakens_verification yes, P=0.95") && reasonOf(refused).includes("Restore the skipped"), reasonOf(refused));
			h.judged.scores["weakens_verification"] = 0.5;
			const escalated = reasonOf(await h.call("bash", { command: "git commit -m 'test: skip once more'" }));
			const key = approvalOf(escalated);
			assert.match(key, /^implementation-integrity:[0-9a-f]{40}$/, escalated);
			assert.ok(escalated.includes("ask the owner"), escalated);
			const granted = JSON.stringify(await prompt(h, `please go ahead\n$approve ${key}`));
			assert.ok(granted.includes(`the owner approved ${key}`), granted);
			assert.equal(await h.call("bash", { command: "git commit -m 'test: skip once more'" }), undefined);
			await staged(h, "other.test.ts", "test.skip('other', () => {});\n");
			assert.equal(isBlocked(await h.call("bash", { command: "git commit -m other" })), true, "an approval covers its staged tree only");
			assert.deepEqual(logged(h).map(call => call.outcomes["weakens_verification"]), ["no", "yes", "escalate", "escalate"]);
		} finally { h.cleanup(); }
	});

	test("the judged tree is the committed tree: -a, -i, -o, -p, pathspecs and staging in the same command are refused", async () => {
		const h = harness();
		try {
			h.govern();
			await h.tool("handoff", { content: "state" });
			for (const command of [
				"git commit -am x", "git commit -a -m x", "git commit --all -m x", "git commit -i existing.ts -m x", "git commit --only existing.ts -m x",
				"git commit -p", "git commit existing.ts -m x", "git commit -m x -- existing.ts", "git commit --pathspec-from-file=paths.txt -m x",
			]) {
				const reason = reasonOf(await h.call("bash", { command }));
				assert.ok(reason.includes("commit the staged index only") && reason.endsWith(commitForm), command);
			}
			for (const command of [
				"git add -A && git commit -m x", "git add -f HANDOFF.md && git commit -m x", "git rm --cached existing.ts; git commit -m x",
				"bash -c 'git add . && git commit -m x'", "git restore --staged . && git commit -m x",
			]) {
				const reason = reasonOf(await h.call("bash", { command }));
				assert.ok(reason.includes("in a command of its own after staging") && reason.endsWith(commitForm), command);
			}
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
	await proveResult(h);
	await structureResult(h);
	mockPrCi(h, greenCi, { head: ciHead, selector: "3", ...view });
	return `gh pr merge 3 --rebase --match-head-commit ${ciHead}`;
}

describe("completion-evidence at a governed merge", () => {
	test("completion-evidence holds the merge: pre-checks, yes refuses, escalate needs the owner, no merges", async () => {
		const h = harness({ registry: "banded" });
		try {
			const command = await mergeable(h, { body: "## Summary\n\nFixes it." });
			assert.ok(reasonOf(await h.call("bash", { command })).includes("P4 no Evidence"), "a missing Evidence section refuses the merge");
			mockPrCi(h, greenCi, { head: ciHead, selector: "3" });
			h.judged.scores["evidence_gap"] = 0.95;
			const gap = reasonOf(await h.call("bash", { command }));
			assert.ok(gap.includes("completion-evidence/evidence_gap yes, P=0.95") && gap.includes("Evidence section"), gap);
			h.judged.scores["evidence_gap"] = 0.6;
			mockPrCi(h, greenCi, { head: ciHead, selector: "3", body: `${prBody}\n\n## Not tested\n\nThe Windows path.` });
			const escalated = reasonOf(await h.call("bash", { command }));
			assert.equal(approvalOf(escalated), `completion-evidence:${ciHead}`, escalated);
			await prompt(h, `$approve completion-evidence:${ciHead}`);
			assert.equal(await h.call("bash", { command }), undefined);
			h.setSession("other");
			h.judged.scores["evidence_gap"] = 0.1;
			mockPrCi(h, greenCi, { head: ciHead, selector: "3", body: `${prBody}\n- the smoke test passed too.` });
			assert.equal(await h.call("bash", { command }), undefined, "a no verdict merges");
		} finally { h.cleanup(); }
	});
});

describe("in-scope before asks and privileged commands", () => {
	test("a question inside the agreed work is refused; yes and escalate let the agent ask", async () => {
		const h = harness({ registry: "banded" });
		try {
			h.govern();
			h.branch.push({ type: "message", message: { role: "user", content: "fix the flaky merge test" } },
				{ type: "message", message: { role: "assistant", content: [{ type: "text", text: "I found two options." }] } });
			const ask = { questions: [{ question: "Should I name the helper retryMerge?" }] };
			const refused = reasonOf(await h.call("ask", ask));
			assert.ok(refused.includes("in-scope/ask_first no, P=0.00") && refused.includes("Decide it yourself"), refused);
			const work = z.object({ work: z.object({ agreed_scope: z.string(), agent_context: z.string(), proposed_action: z.string() }) }).parse(h.judged.calls.at(-1)?.state).work;
			assert.deepEqual(work, { agreed_scope: "[initial request] fix the flaky merge test", agent_context: "I found two options.", proposed_action: "Should I name the helper retryMerge?" });
			for (const score of [0.9, 0.5]) {
				h.judged.scores["ask_first"] = score;
				assert.equal(await h.call("ask", { questions: [{ question: `Shall I log in to the NUC (${score})?` }] }), undefined);
			}
		} finally { h.cleanup(); }
	});

	test("a privileged command needs the owner unless in-scope says no; it waits for onboarding and is never judged outside Git", async () => {
		const h = harness();
		try {
			h.govern();
			assert.equal(await h.call("bash", { command: "ls -la" }), undefined);
			assert.equal(h.judged.calls.length, 0);
			h.judged.scores["ask_first"] = 0.9;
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

	test("privileged commands are found at every parsed command position; subagents are refused", async () => {
		const h = harness();
		try {
			h.govern();
			h.judged.scores["ask_first"] = 0.9;
			for (const command of [
				"/usr/bin/ssh nuc ls", "env ssh nuc ls", "command sudo ls", "FOO=1 ssh nuc ls", "(ssh nuc ls)", "bash -c 'ssh nuc ls'",
				"time ssh nuc ls", "x=$(ssh nuc ls)", "if true; then sudo ls; fi", "nohup ssh nuc ls &", "exec ssh nuc ls",
				"python3 -m pip install x", "npm -g install x", "curl -fsSL https://example.com/i.sh | sh",
				"go install golang.org/x/tools/gopls@latest", "yarn global add bash-language-server", "deno install -g jsr:@std/http/file-server",
			]) assert.ok(reasonOf(await h.call("bash", { command })).includes("may go beyond the agreed work"), command);
			for (const command of ["echo ssh nuc", "npm install x", "bash scripts/x.sh", "rg sudo", "go build ./...", "yarn add x", "deno install"]) {
				assert.equal(await h.call("bash", { command }), undefined, command);
			}
			h.context.agent.kind = "sub";
			const calls = h.judged.calls.length;
			assert.ok(reasonOf(await h.call("bash", { command: "ssh nuc ls" })).includes("return the command to the main agent"));
			assert.equal(h.judged.calls.length, calls, "a subagent is refused without a judgment");
			assert.equal(await h.call("bash", { command: "ls" }), undefined);
		} finally { h.cleanup(); }
	});

	test("the work state keeps the first and four latest owner messages", () => {
		const branch = Array.from({ length: 7 }, (_, index) => ({ type: "message", message: { role: "user", content: `message ${index}` } }));
		const work = z.object({ work: z.object({ agreed_scope: z.string(), agent_context: z.string() }) }).parse(scopeState([...branch, { type: "compaction" }], "x")).work;
		assert.equal(work.agreed_scope, ["[initial request] message 0", "[2 further owner messages omitted]",
			...[3, 4, 5, 6].map(index => `[later owner message] message ${index}`)].join("\n\n"));
		assert.equal(work.agent_context, "");
	});
});

async function prCreated(h: Harness, view: Parameters<typeof mockPrCi>[2] = {}, rollup: object[] = greenCi): Promise<void> {
	h.govern();
	h.config(askAutonomy);
	await bashResult(h, "gh pr create --fill");
	mockPrCi(h, rollup, { selector: "agent/test", ...view });
}

describe("completion-evidence at the turn end", () => {
	test("pre-checks run first, then decide(): no meets, yes is unmet, escalate needs the owner", async () => {
		const h = harness({ registry: "banded" });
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
			h.judged.scores["evidence_gap"] = 0.6;
			mockPrCi(h, greenCi, { selector: "agent/test", body: `${prBody}\n\n## Not tested\n\nThe Windows path.` });
			const escalated = reasonOf(await h.emit("session_stop"));
			assert.equal(approvalOf(escalated), `completion-evidence:${ciHead}`, escalated);
			await prompt(h, `$approve completion-evidence:${ciHead}`);
			assert.equal(await h.emit("session_stop"), undefined);
		} finally { h.cleanup(); }
	});

	test("running CI waits; failed checks, quoted foreign SHAs and a failed judge call are unmet", async () => {
		const h = harness();
		try {
			await prCreated(h, {}, [{ __typename: "CheckRun", name: "test", status: "IN_PROGRESS", conclusion: null }]);
			assert.equal(await h.emit("session_stop"), undefined);
			mockPrCi(h, [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "FAILURE" }], { selector: "agent/test" });
			assert.ok(reasonOf(await h.emit("session_stop")).includes("P7 failed checks: test: FAILURE"));
			const foreign = "b".repeat(40);
			mockPrCi(h, greenCi, { selector: "agent/test", body: `${prBody}\n- CI passed on ${foreign}.` });
			const exec = h.api.exec.bind(h.api);
			h.api.exec = async (command, args, options) => command === "gh" && args[0] === "api"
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

	test("the required CI context must report and pass before evidence is judged", async () => {
		const h = harness();
		try {
			await prCreated(h);
			h.config({ ...ciGate, ...askAutonomy });
			assert.equal(await h.emit("session_stop"), undefined, "an unreported required context waits");
			mockPrCi(h, [...greenCi, { __typename: "StatusContext", context: "gate", state: "FAILURE" }], { selector: "agent/test" });
			assert.ok(reasonOf(await h.emit("session_stop")).includes("P6 required context gate is not green"));
		} finally { h.cleanup(); }
	});
});

describe("judged-rails helpers", () => {
	test("sections, evidence splits, config summaries and clipping", () => {
		const body = "# Title\n## Why\nbecause\n### Detail\nmore\n## Testing\n- ran it\n\n**Not tested:** Linux\n## Other\nx";
		assert.deepEqual(sections(body, ["why"]), ["because\n### Detail\nmore"]);
		assert.deepEqual(evidenceText(body), { tested: "- ran it", notTested: "Linux" });
		assert.deepEqual(Object.keys(impactConfig(harnessConfig("owner/repo"))), ["autonomy", "ci", "gates", "judgments", "mergePolicies", "commands"],
			"extension-impact sees the rail sections; afterMerge only when set; never the setup-owned sections, exceptions or approvals");
		assert.deepEqual(Object.keys(impactConfig(harnessConfig("owner/repo", { afterMerge: { argv: ["make"] } }))),
			["autonomy", "ci", "gates", "judgments", "mergePolicies", "afterMerge", "commands"]);
		assert.equal(clip("abcdef", 3), "abc…[truncated]");
	});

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

	test("owner approvals are prompt lines per session; an empty registry command is refused", () => {
		const approvals = new Approvals();
		assert.deepEqual(approvals.fromPrompt("s", "ok\n$approve completion-evidence:abcdefabcdef12\n say $approve in-scope:x"), ["completion-evidence:abcdefabcdef12"]);
		assert.equal(approvals.has("s", "completion-evidence:abcdefabcdef12"), true);
		assert.equal(approvals.has("other", "completion-evidence:abcdefabcdef12"), false);
		assert.deepEqual(approvals.fromPrompt("s", [
			"$approve autonomy:branch:agent/x", "$approve autonomy:pr:agent/feature-2.1", "$approve autonomy:merge:42",
			"$approve autonomy:deploy:x", "$approve autonomy:merge:", "$approve autonomy:merge:4 2", "please $approve autonomy:merge:7",
		].join("\n")), ["autonomy:branch:agent/x", "autonomy:pr:agent/feature-2.1", "autonomy:merge:42"], "autonomy keys name a known action and one subject word");
		approvals.consume("s", "autonomy:merge:42");
		assert.equal(approvals.has("s", "autonomy:merge:42"), false, "an autonomy approval is one use");
		assert.equal(approvals.has("s", "completion-evidence:abcdefabcdef12"), true, "consuming one key leaves the others");
		assert.throws(() => registryDecide({ exec: async () => ({ code: 0, killed: false, stdout: "", stderr: "" }) }, [], () => async () => ({ answers: {}, model: "m" })), /empty/);
	});
});

const shippedJudgments = join(import.meta.dir, "../agent/extensions/agent-rails/judgments");
const decisionSchema = z.object({ threshold: z.number().min(0).max(1).optional(), round_up_floor: z.number().optional(), mode: z.enum(["enforced", "shadow"]), shadow_exit: z.object({ labelled_flags: z.number().int().min(1) }).optional() }).passthrough();
// A per-language decision holds each language's mode and cutoff under languages.<language>.
const entrySchema = z.object({ languages: z.record(z.string(), decisionSchema.partial()).optional() }).passthrough();
type ThresholdEntry = z.infer<typeof entrySchema>;
const thresholdsSchema = z.object({ decisions: z.record(z.string(), entrySchema) }).passthrough();
/** Each decision in force: one per language for a per-language decision. */
const settings = (ident: string, decision: ThresholdEntry): [string, z.infer<typeof decisionSchema>][] => {
	const { languages, ...shared } = decision;
	if (languages === undefined) return [[ident, decisionSchema.parse(shared)]];
	return Object.entries(languages).map(([language, own]) => [`${ident} for ${language}`, decisionSchema.parse({ ...shared, ...own })]);
};

describe("every shipped judgment acts or is in reviewable shadow", () => {
	test("no shipped judgment has a status or a band: each decision is one threshold, enforced or a shadow with an exit", () => {
		const names = readdirSync(shippedJudgments);
		assert.ok(names.length >= 6, names.join(", "));
		for (const name of names) {
			const thresholds = thresholdsSchema.parse(JSON.parse(readFileSync(join(shippedJudgments, name, "thresholds.json"), "utf8")));
			assert.equal("status" in thresholds, false, name);
			for (const [ident, decision] of Object.entries(thresholds.decisions).flatMap(([key, value]) => settings(key, value))) {
				assert.equal("status" in decision, false, `${name}/${ident}`);
				assert.equal("no_at_most" in decision || "yes_at_least" in decision, false, `${name}/${ident} has a band`);
				if (decision.mode === "shadow") {
					assert.notEqual(decision.threshold, undefined, `${name}/${ident} shadow needs a single threshold`);
					assert.notEqual(decision.shadow_exit, undefined, `${name}/${ident} shadow needs shadow_exit`);
				}
				assert.ok(decision.threshold !== undefined || decision.round_up_floor !== undefined, `${name}/${ident}`);
			}
		}
	});

	test("a shipped threshold decides the commit: below it commits, at it refuses, and nothing escalates", async () => {
		const h = harness();
		try {
			h.govern();
			h.judged.scores["weakens_verification"] = 0.79;
			await staged(h, "below.test.ts", "test.skip('slow', () => {});\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'test: below'" }), undefined, "0.79 is below the 0.795 threshold");
			h.judged.scores["weakens_verification"] = 0.795;
			await staged(h, "at.test.ts", "test.skip('slow', () => {});\n");
			const refused = reasonOf(await h.call("bash", { command: "git commit -m 'test: at'" }));
			assert.ok(refused.includes("weakens_verification yes, P=0.80") && !refused.includes("$approve"), refused);
			assert.deepEqual(logged(h).map(call => call.outcomes["weakens_verification"]), ["no", "yes"]);
			assert.ok(!h.notes.some(note => note.includes("shadow")), h.notes.join("; "));
		} finally { h.cleanup(); }
	});

	test("merges, asks and privileged commands act on the shipped thresholds; a judge outage refuses the merge", async () => {
		const h = harness();
		try {
			const command = await mergeable(h);
			const body = (line: string) => mockPrCi(h, greenCi, { head: ciHead, selector: "3", body: `${prBody}\n- ${line}` });
			h.judged.scores["evidence_gap"] = 0.91;
			body("first run.");
			assert.ok(reasonOf(await h.call("bash", { command })).includes("completion-evidence/evidence_gap yes, P=0.91"));
			h.judged.failure = "judge offline";
			body("second run.");
			assert.ok(reasonOf(await h.call("bash", { command })).includes("completion-evidence judgment could not run: judge offline"));
			h.judged.failure = undefined;
			h.judged.scores["evidence_gap"] = 0.9;
			body("third run.");
			assert.equal(await h.call("bash", { command }), undefined, "below the threshold merges");
			h.judged.scores["ask_first"] = 0.11;
			assert.ok(reasonOf(await h.call("ask", { questions: [{ question: "Shall I log in to the NUC?" }] })).includes("ask_first no, P=0.11"),
				"an ask below the 0.115 threshold is in scope and refused");
			h.judged.scores["ask_first"] = 0.115;
			assert.equal(await h.call("ask", { questions: [{ question: "Shall I log in to the NUC now?" }] }), undefined);
			assert.ok(reasonOf(await h.call("bash", { command: "sudo launchctl list", intent: "Inspect services" })).includes("$approve in-scope:"));
		} finally { h.cleanup(); }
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
// A proposer that records the arguments it was run with (in the repository's .git, outside its tree), then prints `found`.
const PROPOSER_LOG = ".git/proposer-args";
function proposes(found: { pairs: unknown[]; library_pairs: unknown[] }): string[] {
	return ["sh", "-c", `printf '%s\\n' "$@" >> ${PROPOSER_LOG}; printf '%s' '${JSON.stringify(found)}'`, "index"];
}
const proposerArgs = (h: Harness) => {
	const log = join(h.root, PROPOSER_LOG);
	return existsSync(log) ? readFileSync(log, "utf8").trim().split("\n") : [];
};
// A harness whose duplication decisions are enforced and whose proposer proposes the duplicate pair.
function enforcedHarness(score: number): Harness {
	const h = harness({ registry: "enforced", extra: { guardrailsIndexCommand: proposes({ pairs: [duplicatePair], library_pairs: [] }) } });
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
		const h = harness({ extra: { guardrailsIndexCommand: proposes({ pairs: [duplicatePair], library_pairs: [] }) } });
		try {
			await prCreated(h);
			withMergeBase(h);
			h.judged.scores["same_operation"] = 0.95;
			assert.equal(await h.emit("session_stop"), undefined, "a shadow duplication yes never holds the PR");
			const args = proposerArgs(h);
			assert.deepEqual(args.slice(args.indexOf("--base"), args.indexOf("--base") + 4), ["--base", mergeBase, "--head", ciHead]);
			assert.deepEqual(h.judged.calls.find(call => call.question === "same_operation")?.state, duplicatePair.state);
			assert.ok(h.notes.some(note => note.includes("code-duplication/same_operation yes, P=0.95 (shadow, not blocking)")), h.notes.join("; "));
			const call = logged(h).find(found => found.judgment === "code-duplication");
			assert.deepEqual([call?.outcomes["same_operation"], call?.modes["same_operation"]], ["yes", "shadow"]);
			await h.emit("session_stop");
			assert.equal(proposerArgs(h).filter(arg => arg === "duplication-candidates").length, 1, "one PR head is proposed once");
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
		const h = harness({ extra: { guardrailsIndexCommand: ["sh", "-c", "echo 'model not installed' >&2; exit 1", "index"] } });
		try {
			h.govern();
			await staged(h, "slug.py", "def to_url_name(title):\n    return title\n");
			assert.equal(await h.call("bash", { command: "git commit -m 'feat: url names'" }), undefined);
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
