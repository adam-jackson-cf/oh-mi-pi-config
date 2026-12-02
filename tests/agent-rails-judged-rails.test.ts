import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { evidenceText, impactConfig, scopeState, sections } from "../agent/extensions/agent-rails/lib/judged-rails.ts";
import { commitScopeArgument, gitActions, INDEX_WRITES } from "../agent/extensions/agent-rails/lib/rails-runtime.ts";
import { clip } from "../agent/extensions/agent-rails/lib/judge.ts";
import type { AgentRailsConfig } from "../agent/extensions/agent-rails/lib/repo-config.ts";

const config: AgentRailsConfig = JSON.parse(readFileSync(join(import.meta.dir, "fixtures/agentrails/valid/minimal.json"), "utf8"));

test("the work state keeps the first and four latest owner messages", () => {
	const branch = Array.from({ length: 7 }, (_, index) => ({ type: "message", message: { role: "user", content: `message ${index}` } }));
	const work = z.object({ work: z.object({ agreed_scope: z.string(), agent_context: z.string() }) }).parse(scopeState([...branch, { type: "compaction" }], "x")).work;
	assert.equal(work.agreed_scope, ["[initial request] message 0", "[2 further owner messages omitted]",
		...[3, 4, 5, 6].map(index => `[later owner message] message ${index}`)].join("\n\n"));
	assert.equal(work.agent_context, "");
});

test("sections, evidence splits, config summaries and clipping", () => {
	const body = "# Title\n## Why\nbecause\n### Detail\nmore\n## Testing\n- ran it\n\n**Not tested:** Linux\n## Other\nx";
	assert.deepEqual(sections(body, ["why"]), ["because\n### Detail\nmore"]);
	assert.deepEqual(evidenceText(body), { tested: "- ran it", notTested: "Linux" });
	assert.deepEqual(Object.keys(impactConfig(config)), ["autonomy", "ci", "gates", "judgments", "mergePolicies", "commands"],
		"extension-impact sees the rail sections; afterMerge only when set; never the setup-owned sections, exceptions or approvals");
	assert.deepEqual(Object.keys(impactConfig({ ...config, afterMerge: { argv: ["make"] } })),
		["autonomy", "ci", "gates", "judgments", "mergePolicies", "afterMerge", "commands"]);
	assert.equal(clip("abcdef", 3), "abc…[truncated]");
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


test("commit options that select a different tree are identified before judgment", async () => {
	for (const command of [
		"git commit -am x", "git commit -a -m x", "git commit --all -m x", "git commit -i existing.ts -m x", "git commit --only existing.ts -m x",
		"git commit -p", "git commit existing.ts -m x", "git commit -m x -- existing.ts", "git commit --pathspec-from-file=paths.txt -m x",
	]) {
		const [action] = await gitActions(command, import.meta.dir);
		assert.ok(action && commitScopeArgument(action.args), command);
	}
});

test("index writes are detected before a commit in the same parsed command", async () => {
	for (const command of [
		"git add -A && git commit -m x", "git add -f HANDOFF.md && git commit -m x", "git rm --cached existing.ts; git commit -m x",
		"bash -c 'git add . && git commit -m x'", "git restore --staged . && git commit -m x",
	]) {
		const actions = await gitActions(command, import.meta.dir);
		assert.match(actions[0]?.command ?? "", INDEX_WRITES, command);
		assert.equal(actions[1]?.args[0], "commit", command);
	}
});
