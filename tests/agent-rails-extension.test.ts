import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { discoverRuleFromMarkdown } from "@oh-my-pi/pi-coding-agent/discovery/helpers";
import { prChecks } from "../agent/extensions/agent-rails/lib/pr-checks.ts";
import type { AgentRailsConfig, Ci } from "../agent/extensions/agent-rails/lib/repo-config.ts";
import { CI_RUNNER } from "../agent/extensions/agent-rails/lib/rails-runtime.ts";

const ciRunner = resolve(import.meta.dir, "../scripts/ci_runner.py");

test("ci-runner commands come from the extension's own location, never a host literal", async () => {
	const source = readFileSync(join(import.meta.dir, "../agent/extensions/agent-rails/index.ts"), "utf8");
	assert.equal(CI_RUNNER, ciRunner, "the rails name the checkout's own scripts/ci_runner.py");
	for (const literal of [homedir(), "/Users/", "ssh ", "BatchMode", "--timeout", "ci_gate.py"]) {
		assert.equal(source.includes(literal), false, `rails source must not hold ${literal}`);
	}
});

test("native rules carry self-contained guidance for main agents and tasks", () => {
	const directory = join(import.meta.dir, "../agent/extensions/agent-rails/rules");
	const files = [...new Bun.Glob("*.md").scanSync(directory)].map(name => name.slice(0, -3));
	assert.ok(files.length > 0);
	for (const name of files) {
		const text = readFileSync(join(directory, `${name}.md`), "utf8");
		const frontmatter = /^---\n([\s\S]*?)\n---/.exec(text);
		assert.ok(frontmatter);
		const rule = z.object({
			agents: z.array(z.string()), repeatMode: z.string(), question: z.string().min(1),
		}).parse(Bun.YAML.parse(frontmatter[1] ?? ""));
		assert.deepEqual(rule.agents, ["main", "task"]);
		assert.equal(rule.repeatMode, "once");
		const body = text.slice(frontmatter[0].length);
		assert.equal(body.includes("skill://"), false, `${name} carries its guidance instead of pointing at a skill`);
		assert.ok(body.split("\n").length <= 60, `${name} stays short`);
	}
});


test("OMP parses repo rules and scopes their triggers to the intended edits and deployment terms", () => {
	const root = resolve(import.meta.dir, "..");
	const directory = join(root, ".omp/rules");
	const files = [...new Bun.Glob("*.md").scanSync(directory)].toSorted();
	assert.deepEqual(files, ["agent-rails-design.md", "nuc-deployment.md", "omp-extensions.md"]);
	for (const name of files) {
		const path = join(directory, name);
		const rule = discoverRuleFromMarkdown(name, readFileSync(path, "utf8"), path, {
			provider: "native", providerName: "Native", path, level: "project",
		});
		assert.ok(rule, name);
		assert.ok(rule.content.trim(), name);
		assert.deepEqual(rule.agents, ["main", "task"], name);
		assert.equal(rule.repeatMode, "once", name);
		assert.equal(rule.alwaysApply, false, name);
		assert.equal(rule.condition?.length, 1, name);
		const [pattern] = rule.condition ?? [];
		assert.ok(pattern, name);
		if (name === "nuc-deployment.md") {
			assert.deepEqual(rule.scope, ["text", "tool:bash"]);
			// OMP translates a leading PCRE-style (?i) into the JavaScript i flag.
			assert.ok(pattern.startsWith("(?i)"));
			const condition = new RegExp(pattern.slice(4), "i");
			for (const subject of ["NUC-CONFIG", "device_rollout.py", "omp-config-pull.service", "codex-omarchy-nuc", "~/.omp"]) {
				assert.ok(condition.test(subject), subject);
			}
			assert.equal(condition.test("~/.agents"), false);
			continue;
		}
		const subtree = name === "agent-rails-design.md" ? "agent/extensions/agent-rails" : "agent/extensions";
		assert.equal(pattern, ".*", name);
		assert.deepEqual(rule.scope, [`tool:edit(**/${subtree}/**)`, `tool:write(**/${subtree}/**)`], name);
		for (const scope of rule.scope ?? []) {
			const glob = new Bun.Glob(scope.slice(scope.indexOf("(") + 1, -1));
			const target = `${subtree}/index.ts`;
			assert.ok(glob.match(target), target);
			assert.ok(glob.match(join(root, target)), target);
			assert.equal(glob.match("agent/skills/index.ts"), false, scope);
		}
	}
});

test("OMP discovers canonical instructions and skills and disables its eval commit prelude", () => {
	const config = z.object({
		commit: z.object({ enabled: z.boolean() }),
		disabledProviders: z.array(z.string()),
		skills: z.object({ customDirectories: z.array(z.string()) }),
	}).parse(Bun.YAML.parse(readFileSync(join(import.meta.dir, "../agent/config.yml"), "utf8")));
	assert.equal(config.commit.enabled, false);
	assert.ok(config.disabledProviders.includes("claude-md"));
	assert.equal(config.disabledProviders.includes("agents-md"), false);
	assert.deepEqual(config.skills.customDirectories, ["~/.agents/by-request"]);
});

test("visible OMP optimisation and Jev skill descriptions fit within 100 characters", () => {
	for (const skill of [
		"../agent/skills/omp-config-optimise",
		"../agent/extensions/agent-rails/skills/jev-actions",
	]) {
		const text = readFileSync(join(import.meta.dir, skill, "SKILL.md"), "utf8");
		const frontmatter = /^---\n([\s\S]*?)\n---/.exec(text);
		assert.ok(frontmatter, skill);
		const { description } = z.object({ description: z.string().min(1) }).parse(Bun.YAML.parse(frontmatter[1] ?? ""));
		assert.ok(description.length <= 100, `${skill}: ${description.length} characters`);
	}
});


const ciHead = "a".repeat(40);
const greenCi = [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "SUCCESS" }];
const minimal: AgentRailsConfig = JSON.parse(readFileSync(join(import.meta.dir, "fixtures/agentrails/valid/minimal.json"), "utf8"));

async function ciRefusal(statusCheckRollup: readonly object[], ci: Ci) {
	const root = mkdtempSync(join(tmpdir(), "agent-rails-pr-ci-"));
	try {
		mkdirSync(join(root, ".git"));
		const pr = {
			number: 3, title: "Fix the checkout", body: "", state: "OPEN", files: [],
			baseRefName: "main", headRefName: "agent/test", headRefOid: ciHead, baseRefOid: "b".repeat(40),
			url: "https://github.com/base-owner/base-repo/pull/3", statusCheckRollup,
		};
		const checks = prChecks({
			async exec(command, args) {
				assert.deepEqual([command, ...args.slice(0, 2)], command === "gh" ? ["gh", "pr", "view"] : ["git", "remote", "get-url"]);
				const stdout = command === "gh" ? JSON.stringify(pr) : "git@github.com:base-owner/base-repo.git";
				return { code: 0, killed: false, stdout, stderr: "" };
			},
		}, { configOf: async () => ({ ...minimal, ci }), storePath: join(root, "unused.db"), reviewTransport: undefined });
		const state = await checks.read(root, "3");
		assert.ok("ciReason" in state, JSON.stringify(state));
		return state.ciReason;
	} finally { rmSync(root, { recursive: true, force: true }); }
}

test.each([
	{ name: "failed CheckRun", rollup: [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "FAILURE" }] },
	{ name: "pending StatusContext", rollup: [{ __typename: "StatusContext", context: "external", state: "PENDING" }] },
	{ name: "no checks", rollup: [] },
	{ name: "green", rollup: greenCi },
])("CI disabled ignores $name", async ({ rollup }) => {
	assert.equal(await ciRefusal(rollup, { enabled: false }), undefined);
});

const requiredRefusal = (state: string) => `Agent rails: required CI context "gate" is ${state} for ${ciHead} in base-owner/base-repo (runner ci-gate). After babysitting is clean, submit once if no run exists: python3 ${ciRunner} submit ci-gate base-owner/base-repo ${ciHead}. Wait with python3 ${ciRunner} wait ci-gate base-owner/base-repo ${ciHead} --context gate. see skill://git-tool/references/merge-and-recover.md for failures.`;
test.each([
	{ name: "missing among other green checks", rollup: [{ __typename: "CheckRun", name: "audit-packages", status: "COMPLETED", conclusion: "SUCCESS" }], state: "missing" },
	{ name: "missing with no checks", rollup: [], state: "missing" },
	{ name: "pending StatusContext", rollup: [{ __typename: "StatusContext", context: "gate", state: "PENDING" }], state: "PENDING" },
	{ name: "failed context beside a passing check of the same name", rollup: [
		{ __typename: "StatusContext", context: "gate", state: "FAILURE" },
		{ __typename: "CheckRun", name: "gate", status: "COMPLETED", conclusion: "SUCCESS" },
	], state: "FAILURE" },
	{ name: "failed CheckRun", rollup: [{ __typename: "CheckRun", name: "gate", status: "COMPLETED", conclusion: "FAILURE" }], state: "FAILURE" },
	{ name: "pending CheckRun", rollup: [{ __typename: "CheckRun", name: "gate", status: "QUEUED", conclusion: null }], state: "QUEUED" },
	{ name: "success as StatusContext", rollup: [
		{ __typename: "StatusContext", context: "gate", state: "SUCCESS" },
		{ __typename: "CheckRun", name: "audit-packages", status: "COMPLETED", conclusion: "SUCCESS" },
	] },
	{ name: "success as CheckRun", rollup: [{ __typename: "CheckRun", name: "gate", status: "COMPLETED", conclusion: "SUCCESS" }] },
	{ name: "success while other checks are red or pending", rollup: [
		{ __typename: "StatusContext", context: "gate", state: "SUCCESS" },
		{ __typename: "CheckRun", name: "lint", status: "COMPLETED", conclusion: "FAILURE" },
		{ __typename: "StatusContext", context: "docs-preview", state: "PENDING" },
	] },
])("required context: $name", async scenario => {
	const result = await ciRefusal(scenario.rollup, { enabled: true, requiredContext: "gate", runner: "ci-gate" });
	if ("state" in scenario) {
		assert.equal(result?.code, "merge-ci");
		assert.equal(result?.reason, requiredRefusal(scenario.state));
	} else assert.equal(result, undefined);
});
