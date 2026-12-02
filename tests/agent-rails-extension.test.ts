import assert from "node:assert/strict";
import { homedir, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "bun:test";
import { z } from "@oh-my-pi/pi-coding-agent";
import { bucketRules } from "@oh-my-pi/pi-coding-agent/capability/rule-buckets";
import { loadCapability, type Rule } from "@oh-my-pi/pi-coding-agent/discovery";
import { discoverRuleFromMarkdown } from "@oh-my-pi/pi-coding-agent/discovery/helpers";
import { TtsrManager } from "@oh-my-pi/pi-coding-agent/export/ttsr";
import { CI_GATE_CLI } from "../agent/extensions/agent-rails/lib/rails-runtime.ts";

test("CI commands use the standalone client from PATH", async () => {
	const source = await Bun.file(join(import.meta.dir, "../agent/extensions/agent-rails/lib/pr-checks.ts")).text();
	assert.equal(CI_GATE_CLI, "ci-gate");
	for (const literal of [homedir(), "/Users/", "ssh ", "BatchMode", "python3"]) {
		assert.equal(source.includes(literal), false, `rails source must not hold ${literal}`);
	}
});

test("native rules carry self-contained guidance for main agents and tasks", async () => {
	const directory = join(import.meta.dir, "../agent/extensions/agent-rails/rules");
	const files = [...new Bun.Glob("*.md").scanSync(directory)].map(name => name.slice(0, -3));
	assert.ok(files.length > 0);
	for (const name of files) {
		const text = await Bun.file(join(directory, `${name}.md`)).text();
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


const root = resolve(import.meta.dir, "..");
const agentDir = join(root, "agent");
const scopedRuleNames = ["agent-rails-design", "nuc-deployment", "omp-extensions"];

async function scopedMatcher(cwd: string, agentName: string) {
	const { items } = await loadCapability<Rule>("rules", { cwd, agentDir, providers: ["native"] });
	const rules = items.filter(rule => scopedRuleNames.includes(rule.name));
	assert.deepEqual(rules.map(rule => rule.name).toSorted(), scopedRuleNames);
	for (const rule of rules) {
		assert.equal(rule.path, join(agentDir, "rules", `${rule.name}.md`));
		assert.partialDeepStrictEqual(rule, { _source: { level: "user" } });
		assert.equal(rule.agents, undefined, rule.name);
		assert.equal(rule.repeatMode, "once", rule.name);
		assert.equal(rule.alwaysApply, false, rule.name);
		assert.ok(rule.content.trim(), rule.name);
	}
	const matcher = new TtsrManager();
	assert.deepEqual(bucketRules(rules, matcher, { agentName }), { rulebookRules: [], alwaysApplyRules: [] });
	assert.deepEqual(matcher.getRules().map(rule => rule.name).toSorted(), scopedRuleNames);
	return matcher;
}

test.each(["main", "designer"])("OMP scopes extension edits for the %s agent", async agentName => {
	const matcher = await scopedMatcher(import.meta.dir, agentName);
	const cases = [
		{ path: "agent/extensions/quota-gate.ts", expected: ["omp-extensions"] },
		{ path: "agent/extensions/agent-rails/index.ts", expected: ["agent-rails-design", "omp-extensions"] },
		{ path: "agent/skills/index.ts", expected: [] },
	];
	for (const { path, expected } of cases) {
		for (const filePath of [path, join(root, path)]) {
			for (const toolName of ["edit", "write", "ast_edit"]) {
				const context = { source: "tool" as const, toolName, filePaths: [filePath] };
				const matches = matcher.checkSnapshot("const value = 1;", context);
				assert.deepEqual(matches.map(rule => rule.name).toSorted(), expected, `${toolName}: ${filePath}`);
			}
		}
	}
	const directories = [
		{ path: "agent/extensions", expected: ["omp-extensions"] },
		{ path: "agent/extensions/agent-rails", expected: ["agent-rails-design", "omp-extensions"] },
	];
	for (const { path, expected } of directories) {
		for (const directory of [path, join(root, path)]) {
			const matches = matcher.checkSnapshot("const value = 1;", {
				source: "tool", toolName: "ast_edit", filePaths: [directory],
			});
			assert.deepEqual(matches.map(rule => rule.name).toSorted(), expected, `ast_edit: ${directory}`);
		}
	}
});

test("OMP matches only NUC deployment terms and OMP path components in text and bash", async () => {
	const matcher = await scopedMatcher(tmpdir(), "operator");
	const matches = [
		"device_rollout.py",
		"DEVICE_ROLLOUT.PY",
		"omp-config-pull.service",
		"codex-omarchy-nuc",
		"omarchy",
		'git -C "$HOME/.omp" status',
		"git -C ~/.omp status",
		'ssh omarchy "cd .omp && git pull"',
		"/home/adam-ai/.omp/",
		"/srv/omp/.omp/agent/config.yml",
	];
	const misses = ["git -C ~/.omp-experiments status", ".omp-worktrees", "/srv/.omp-worktrees/agent", "~/.agents"];
	const cases = [
		...matches.map(subject => ({ subject, expected: ["nuc-deployment"] })),
		...misses.map(subject => ({ subject, expected: [] })),
	];
	for (const { subject, expected } of cases) {
		const text = matcher.checkSnapshot(subject, { source: "text" });
		const bash = matcher.checkSnapshot(JSON.stringify({ command: subject }), { source: "tool", toolName: "bash" });
		assert.deepEqual(text.map(rule => rule.name), expected, `text: ${subject}`);
		assert.deepEqual(bash.map(rule => rule.name), expected, `bash: ${subject}`);
	}
	assert.deepEqual(matcher.checkSnapshot("device_rollout", { source: "thinking" }), []);
	assert.deepEqual(matcher.checkSnapshot("omp-config-pull", { source: "tool", toolName: "read" }), []);
});

test.each(["main", "task", "designer"])("OMP scopes the Omarchy projects rule for %s", async agentName => {
	const path = join(root, "hosts/omarchy/agent/rules/projects-folder.md");
	const rule = discoverRuleFromMarkdown("projects-folder", await Bun.file(path).text(), path, {
		provider: "native", providerName: "Native", level: "user", path,
	});
	assert.ok(rule);
	assert.equal(rule.alwaysApply, true);
	assert.deepEqual(rule.agents, ["main"]);
	const matcher = new TtsrManager();
	assert.deepEqual(bucketRules([rule], matcher, { agentName }), {
		rulebookRules: [],
		alwaysApplyRules: agentName === "main" ? [rule] : [],
	});
	assert.deepEqual(matcher.getRules(), []);
});

test("OMP waits for an explicit path boundary in streaming text", async () => {
	const matcher = await scopedMatcher(tmpdir(), "operator");
	const context = { source: "text" as const };
	assert.deepEqual(matcher.checkSnapshot("Look in ~/.omp", context, { final: false }), []);
	assert.deepEqual(matcher.checkSnapshot("Look in ~/.omp-worktrees", context, { final: true }), []);
	for (const subject of ["Look in ~/.omp ", 'git -C "$HOME/.omp" status']) {
		const matches = matcher.checkSnapshot(subject, context, { final: true });
		assert.deepEqual(matches.map(rule => rule.name), ["nuc-deployment"], subject);
	}
});

test("OMP discovers canonical instructions and skills and disables its eval commit prelude", async () => {
	const config = z.object({
		commit: z.object({ enabled: z.boolean() }),
		disabledProviders: z.array(z.string()),
		skills: z.object({ customDirectories: z.array(z.string()) }),
	}).parse(Bun.YAML.parse(await Bun.file(join(import.meta.dir, "../agent/config.yml")).text()));
	assert.equal(config.commit.enabled, false);
	assert.ok(config.disabledProviders.includes("claude-md"));
	assert.equal(config.disabledProviders.includes("agents-md"), false);
	assert.deepEqual(config.skills.customDirectories, ["~/.agents/by-request", "~/.omp/agent/skills"]);
});

test("visible OMP optimisation and Jev skill descriptions fit within 100 characters", async () => {
	for (const skill of [
		"../agent/skills/omp-config-optimise",
		"../agent/extensions/agent-rails/skills/jev-actions",
	]) {
		const text = await Bun.file(join(import.meta.dir, skill, "SKILL.md")).text();
		const frontmatter = /^---\n([\s\S]*?)\n---/.exec(text);
		assert.ok(frontmatter, skill);
		const { description } = z.object({ description: z.string().min(1) }).parse(Bun.YAML.parse(frontmatter[1] ?? ""));
		assert.ok(description.length <= 100, `${skill}: ${description.length} characters`);
	}
});
