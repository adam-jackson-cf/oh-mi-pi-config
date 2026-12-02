import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterEach, describe, test } from "bun:test";
import type { ExtensionUISelectItem, HtmlFormData } from "@oh-my-pi/pi-coding-agent";
import { parseHtmlForm, spansText } from "@oh-my-pi/pi-coding-agent/tools/html-form/parse";
import { engineRun } from "../agent/extensions/agent-rails/lib/engine-run.ts";
import { onboardingInstruction, registerOwnerSurface, skillVersion } from "../agent/extensions/agent-rails/lib/onboarding.ts";
import { configPathFor, resolveConfig, type AgentRailsConfig, type SkillScope } from "../agent/extensions/agent-rails/lib/repo-config.ts";

const ENGINE = resolve(import.meta.dir, "../agent/extensions/agent-rails/engine");
const CHECK = engineRun(ENGINE, ["guardrails", "config-check"]);
const MINIMAL: AgentRailsConfig = JSON.parse(readFileSync(resolve(import.meta.dir, "fixtures/agentrails/valid/minimal.json"), "utf8"));
const SLUG = "example-owner/ledger";
const TIMEOUT_MS = 120_000;

function git(cwd: string, ...args: string[]): string {
	const result = Bun.spawnSync(["git", "-C", cwd, ...args], { stdout: "pipe", stderr: "pipe" });
	if (result.exitCode !== 0) throw new Error(`git ${args.join(" ")} exited ${result.exitCode}: ${result.stderr.toString()}`);
	return result.stdout.toString();
}
type ExecResult = { code: number; killed: boolean; stdout: string; stderr: string };

type PipedSpawn = { cwd?: string; timeout?: number; stdout: "pipe"; stderr: "pipe" };

async function realExec(command: string, args: string[], options?: { cwd?: string; timeout?: number }): Promise<ExecResult> {
	const spawnOptions: PipedSpawn = { stdout: "pipe", stderr: "pipe" };
	if (options?.cwd) spawnOptions.cwd = options.cwd;
	if (options?.timeout) spawnOptions.timeout = options.timeout;
	const child = Bun.spawn([command, ...args], spawnOptions);
	const [stdout, stderr, code] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
	return { code, killed: child.signalCode !== null, stdout, stderr };
}

/** The values a form submits untouched: preselected options, ticked boxes and prefilled text, as omp parses the HTML. */
function presetOf(html: string): HtmlFormData {
	return Object.fromEntries(parseHtmlForm(html).fields.flatMap((field): [string, string | string[]][] => {
		if (field.kind === "text") return [[field.name, field.value]];
		const values = field.options.filter(option => option.checked).map(option => option.value);
		if (field.multi && field.options.length > 1) return [[field.name, values]];
		return values.map(value => [field.name, value]);
	}));
}

type Asked = { kind: "select" | "confirm" | "input" | "form"; title: string; options: string[] };
/**
 * The owner's answers by dialog title; a select with no rule takes the first option, a confirm says no, an input is blank.
 * form gets each Q&A form's preset values (what the owner submits untouched) and its round, 0 first; undefined cancels.
 */
type Script = {
	select?: (title: string, options: string[]) => string | undefined;
	confirm?: (title: string) => boolean;
	input?: (title: string) => string | undefined;
	form?: (preset: HtmlFormData, round: number) => HtmlFormData | undefined;
};
type Tool = { name: string; execute: Function };
type Command = { handler: Function; getArgumentCompletions?: Function | undefined };
type SectionValue = AgentRailsConfig["commands" | "checkers" | "structure" | "houseStyle" | "tests"];
type Event = { text?: string; source?: string; reason?: string; prompt?: string };

/** A real repository with a GitHub origin and origin/HEAD, the owner surface registered on a stub omp, and a recording UI. */
function surface(script: Script = {}) {
	const temp = realpathSync(mkdtempSync(join(tmpdir(), "agentrails-onboarding-")));
	const root = join(temp, "ledger");
	git(temp, "init", "-q", "-b", "main", root);
	git(root, "remote", "add", "origin", `https://github.com/${SLUG}.git`);
	git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "init");
	git(root, "update-ref", "refs/remotes/origin/main", "HEAD");
	git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main");
	const skills = join(temp, "skills");
	for (const skill of ["setup-repo-proofs", "test-guidance"]) {
		mkdirSync(join(skills, skill, "references"), { recursive: true });
		writeFileSync(join(skills, skill, "SKILL.md"), `# ${skill}\n`);
		writeFileSync(join(skills, skill, "references", "a.md"), "reference\n");
	}
	const asked: Asked[] = [];
	const forms: string[] = [];
	const notes: string[] = [];
	const sent: string[] = [];
	const ghCalls: string[][] = [];
	let ghFails = false;
	const commands = new Map<string, Command>();
	const tools = new Map<string, Tool>();
	const handlers = new Map<string, Function[]>();
	const session = { reads: new Set<string>(), onboarding: new Set<string>() };
	let activeTools: string[] = [];
	const pi = {
		async exec(command: string, args: string[], options?: { cwd?: string; timeout?: number }): Promise<ExecResult> {
			if (command !== "gh") return realExec(command, args, options);
			ghCalls.push(args);
			if (ghFails) return { code: 1, killed: false, stdout: "", stderr: "gh: not logged in" };
			const endpoint = args[1] ?? "";
			if (endpoint === "user") return { code: 0, killed: false, stdout: "example-owner\n", stderr: "" };
			return { code: 0, killed: false, stdout: endpoint.endsWith("check-runs") ? "gate\nlint\n" : "gate\n", stderr: "" };
		},
		on(name: string, handler: Function) { handlers.set(name, [...(handlers.get(name) ?? []), handler]); },
		registerCommand(name: string, options: Command) { commands.set(name, options); },
		registerTool(tool: Tool) { tools.set(tool.name, tool); },
		getActiveTools: () => [...activeTools],
		async setActiveTools(names: string[]) { activeTools = names; },
		async sendUserMessage(text: string) { sent.push(text); },
	};
	const review = { argv: engineRun(ENGINE, ["guardrails", "shadow-review", "--store", join(temp, "decisions.db")]) };
	registerOwnerSurface(pi, { check: { argv: CHECK }, review, engineDir: ENGINE, skillsDir: skills, session: () => session });
	const ui = {
		async select(title: string, options: ExtensionUISelectItem[]) {
			const labels = options.map(option => option instanceof Object ? option.label : option);
			asked.push({ kind: "select", title, options: labels });
			return script.select ? script.select(title, labels) : labels[0];
		},
		async confirm(title: string, message = "") { asked.push({ kind: "confirm", title, options: [message] }); return script.confirm?.(title) ?? false; },
		async input(title: string) { asked.push({ kind: "input", title, options: [] }); return script.input?.(title) ?? ""; },
		async formDialog(html: string) {
			asked.push({ kind: "form", title: "form", options: parseHtmlForm(html).fields.map(field => field.name) });
			forms.push(html);
			const preset = presetOf(html);
			const data = script.form ? script.form(preset, forms.length - 1) : preset;
			return data && { data };
		},
		notify(message: string) { notes.push(message); },
	};
	const ctx = { cwd: root, hasUI: true, agent: { kind: "main", id: "main", name: "main", depth: 0 }, ui, sessionManager: { getSessionId: () => "s1" } };
	const configFile = configPathFor(root);
	return {
		temp, root, skills, asked, forms, notes, sent, ghCalls, session, ctx, tools, handlers, config: configFile, activeTools: () => activeTools,
		failGh: () => { ghFails = true; },
		run: async (args: string) => { await commands.get("agentrails")?.handler(args, ctx); return notes.at(-1) ?? ""; },
		completions: (prefix: string) => commands.get("agentrails")?.getArgumentCompletions?.(prefix),
		record: async (section: string, value: SectionValue, scope: SkillScope = { kind: "whole" }, at = ctx): Promise<{ text: string; code?: string }> => {
			const result = await tools.get("agentrails_config")?.execute("call", { section, value, scope }, undefined, undefined, at);
			return { text: result.content[0].text, code: result.details.code };
		},
		emit: async (name: string, event: Event, at = ctx) => { for (const handler of handlers.get(name) ?? []) await handler({ type: name, ...event }, at); },
		place: (config: AgentRailsConfig) => { mkdirSync(join(root, ".agentrails"), { recursive: true }); writeFileSync(join(root, ".agentrails", "config.json"), `${JSON.stringify(config, null, 2)}\n`); },
		read: (): AgentRailsConfig => JSON.parse(readFileSync(configFile, "utf8")),
		exclude: () => readFileSync(join(root, ".git", "info", "exclude"), "utf8").split("\n"),
		draft: () => join(root, ".git", "agentrails", "draft.json"),
	};
}
type Surface = ReturnType<typeof surface>;

const surfaces: Surface[] = [];
function open(script: Script = {}): Surface {
	const opened = surface(script);
	surfaces.push(opened);
	return opened;
}
afterEach(() => { for (const opened of surfaces.splice(0)) rmSync(opened.temp, { recursive: true, force: true }); });

const { checkers, structure, houseStyle, tests } = MINIMAL;

function ownerAnswers(): Script {
	let rulePicked = false;
	return {
		form: (preset, round) => {
			if (round > 1) return undefined;
			if (round > 0) return { ...preset, ci_context: "gate" };
			return { ...preset, autonomy: "pr", gates: ["commitChecks", "localReview"], review_rules: "review", ci_context: "" };
		},
		select: (title, options) => {
			if (!title.startsWith("Code-check rules")) return options[0];
			const pick = rulePicked ? "done" : "CODE.no-comments: on";
			rulePicked = true;
			return pick;
		},
		confirm: () => true,
	};
}

/** Records every setup section for an onboarding the owner started, as the setup skills would. */
async function recordAll(s: Surface): Promise<void> {
	s.session.reads.add("skill://setup-repo-proofs").add("skill://test-guidance");
	for (const [section, value] of Object.entries({ commands: { commit: ["make", "gate"] }, checkers, structure, houseStyle, tests })) {
		const recorded = await s.record(section, value);
		assert.equal(recorded.code, undefined, recorded.text);
	}
}

function assertNoPackRulesAsked(s: Surface, form: string): void {
	const reviewed = s.asked.find(entry => entry.title.startsWith("Code-check rules"))?.options ?? [];
	assert.ok(reviewed.includes("CODE.no-comments: on"), reviewed.join("\n"));
	assert.deepEqual(reviewed.filter(label => /^(?:RUFF|MYPY|PYQ|PYS|TSC|OXLINT|PRETTIER|GOLANGCI|SHELLCHECK|SHFMT|FANOUT)/.test(label)), [],
		"a repository with no language pack is offered no pack's rules for review");
	assert.match(form, /<code>RUFF\.\*<\/code>: Ruff lints Python only; this repository has no language pack/, "the form names each rule it does not ask, with its reason");
}

describe("the onboarding Q&A", () => {
	test("the onboarding instruction maps each skill's outputs to its sections and leaves each language pack's settings to the engine", () => {
		const text = onboardingInstruction(SLUG, "/repo", ["commands", "tests"], "/rails/setup/code-index.sh");
		for (const fragment of [
			"still missing: commands, tests", "skill://setup-repo-proofs", "commands: the repository's commit, ci and audit entry points",
			"commit is the check entrypoint its hook runs", "checkers, structure and houseStyle", "--list-rules", "skill://test-guidance", "translate its tier map, adoption choice and signed plan into the tests section schema", "engine/data/config-template.json, tests", "guardrails init --repo /repo --out", "language packs", "bash /rails/setup/code-index.sh --repo /repo", "DUPLICATION.code-index", "/.agentrails/", "end your turn: the owner's Q&A form opens then",
		]) assert.ok(text.includes(fragment), fragment);
		const steps: Record<string, { packs: string[] }> = JSON.parse(readFileSync(join(ENGINE, "data", "check-steps.json"), "utf8")).steps;
		const packWords = Object.entries(steps).flatMap(([step, entry]) => entry.packs.length ? [step, ...entry.packs] : []);
		assert.ok(packWords.length, "check-steps.json declares pack-specific steps");
		for (const word of new Set(packWords)) assert.doesNotMatch(text, new RegExp(`\\b${word}\\b`, "i"), `the instruction names ${word}, one pack's step or pack`);
	});
});

describe("/agentrails onboard", () => {
	test("runs the setup skills into a draft, then one preset form, and writes a valid excluded config with no merge policies or judgment overrides", async () => {
		const s = open(ownerAnswers());
		mkdirSync(join(s.root, ".githooks"));
		assert.deepEqual(s.completions("co").map((item: { value: string }) => item.value), ["configure"]);
		assert.match(await s.run("onboard"), /onboarding example-owner\/ledger started/);
		assert.equal(s.sent.length, 1);
		assert.ok(s.sent[0]?.includes("still missing: commands, checkers, structure, houseStyle, tests"), s.sent.join("\n"));
		assert.deepEqual([s.session.onboarding.has(s.root), s.activeTools()], [true, ["agentrails", "agentrails_config", "handoff"]],
			"onboarding starts, and switches the rails' tools on for the agent");
		assert.ok(s.exclude().includes("/.agentrails/") && !s.exclude().includes("/.proofs/"), s.exclude().join("|"));

		const unread = await s.record("commands", { commit: ["make", "gate"] });
		assert.equal(unread.code, "agentrails-config-write");
		assert.match(unread.text, /read skill:\/\/setup-repo-proofs in this session before recording commands/);
		s.session.reads.add("skill://setup-repo-proofs/references/step-0-target-workflow.md");
		const bad = await s.record("commands", { commit: "make gate" });
		assert.match(bad.text, /commands.commit: must be a non-empty argv array/);
		for (const [section, value] of Object.entries({ commands: { commit: ["make", "gate"] }, checkers, structure, houseStyle })) {
			const recorded = await s.record(section, value);
			assert.equal(recorded.code, undefined, recorded.text);
		}
		assert.match((await s.record("tests", tests)).text, /read skill:\/\/test-guidance/);
		s.session.reads.add("skill://test-guidance");
		assert.match((await s.record("tests", tests, { kind: "paths", paths: ["tests"] })).text, /every setup section is recorded. End your turn/);
		assert.deepEqual([existsSync(s.config), s.forms.length], [false, 0], "the draft never writes the config, and the form waits for the agent's turn to end");

		await s.emit("agent_end", {});
		assert.match(s.notes.at(-1) ?? "", /example-owner\/ledger is onboarded .* core.hooksPath is .githooks\./);
		const [first = "", second = ""] = s.forms;
		const parsed = parseHtmlForm(first);
		assert.deepEqual(presetOf(first), {
			autonomy: "full", ci_runner: "github-actions", ci_context: "gate", ci_budget_seconds: "", gates: ["commitChecks", "pathCheck", "localReview"], review_rules: "keep",
		}, "every answer is preset: full autonomy, the CI context seen on main and every gate on");
		assert.ok(parsed.fields.every(field => field.kind !== "choice" || !field.other), "no free-text Other answer");
		const long = parsed.fields.flatMap(field => field.kind === "choice" && field.select ? field.options.map(option => spansText(option.label)) : []).filter(label => label.length > 20);
		assert.deepEqual(long, [], "every select option fits the dialog's 20-character folded pill");
		assert.ok(parsed.sections.every(section => !section.blocks.some(block => block.kind === "field") || section.blocks.every(block => block.kind === "field")),
			"no text sits beside a question, so nothing appears or disappears as focus moves; every explanation is in the fixed intro");
		assert.deepEqual(parsed.fields.map(field => field.name), ["autonomy", "ci_runner", "ci_context", "ci_budget_seconds", "gates", "review_rules"], "merge settings, approvals and judgments are not asked");
		assert.match(second, /Fix these, then submit again:.*Required CI: type the status name/s);
		assert.equal(presetOf(second)["autonomy"], "pr", "a re-shown form keeps what the owner submitted");
		const config = s.read();
		assert.deepEqual({ autonomy: config.autonomy, ci: config.ci, gates: config.gates, judgments: config.judgments, mergePolicies: config.mergePolicies, afterMerge: config.afterMerge }, {
			autonomy: { branch: "allowed", pr: "allowed", merge: "ask" },
			ci: { enabled: true, runner: "github-actions", requiredContext: "gate" },
			gates: { commitChecks: true, pathCheck: false, localReview: true, rules: { "CODE.no-comments": false }, audit: false },
			judgments: {}, mergePolicies: [], afterMerge: undefined,
		});
		assert.deepEqual(config.repo, { slug: SLUG, defaultBranch: "main" });
		assert.equal(config.onboarding.skills["setup-repo-proofs"]?.version, await skillVersion(join(s.skills, "setup-repo-proofs")));
		assert.deepEqual(config.onboarding.skills["test-guidance"]?.scope, { kind: "paths", paths: ["tests"] });
		assert.deepEqual(config.approvals, [], "a measured first budget needs no owner approval");
		assert.deepEqual(config.commands, { commit: ["make", "gate"] });
		assert.equal((await resolveConfig({ exec: realExec }, ENGINE, s.root)).kind, "ok");
		assert.equal(git(s.root, "status", "--porcelain", "--untracked-files=all"), "", "the config and draft stay out of Git");
		assert.equal(existsSync(s.draft()), false, "onboarding deletes the draft");
		assert.equal(s.session.onboarding.has(s.root), false);
		assert.equal(git(s.root, "config", "--get", "core.hooksPath").trim(), ".githooks");
		assertNoPackRulesAsked(s, first);
		const offered = s.asked.flatMap(entry => [entry.title, ...(entry.kind === "form" ? entry.options : [])]);
		assert.ok(!offered.some(text => /audit/.test(text)), offered.join("\n"));
		assert.deepEqual(s.ghCalls.filter(args => args[1] !== "user").map(args => args[1]), [
			`repos/${SLUG}/commits/main/check-runs`, `repos/${SLUG}/commits/main/status`,
		]);
		assert.match(await s.run("onboard"), /already onboarded .* run \/agentrails configure/);
	}, TIMEOUT_MS);

	test("a config the engine refuses shows the form again with its problems and the answers kept; nothing is written until it passes", async () => {
		const runners: string[] = [];
		const s = open({ form: (preset, round) => {
			runners.push(String(preset["ci_runner"]));
			return round === 0 ? { ...preset, ci_runner: "ci-gate", autonomy: "ask" } : { ...preset, ci_runner: "github-actions" };
		} });
		await s.run("onboard");
		await recordAll(s);
		await s.run("configure");
		assert.match(s.forms[1] ?? "", /commands\.ci: is missing: a ci-gate repository declares its full CI suite here/);
		assert.deepEqual(runners, ["github-actions", "ci-gate"], "the second form keeps the refused answers");
		const config = s.read();
		assert.deepEqual([config.autonomy, config.ci, config.mergePolicies], [
			{ branch: "ask", pr: "ask", merge: "ask" }, { enabled: true, runner: "github-actions", requiredContext: "gate" }, [],
		]);
	}, TIMEOUT_MS);

	test("refuses outside an interactive session and outside a GitHub repository", async () => {
		const s = open();
		s.ctx.hasUI = false;
		for (const sub of ["onboard", "configure"]) {
			assert.equal(await s.run(sub), `Agent rails: run /agentrails ${sub} in an interactive omp session.`);
		}
		assert.equal(s.sent.length, 0);
		assert.equal(s.session.onboarding.size, 0);
		s.ctx.hasUI = true;
		s.ctx.cwd = s.temp;
		assert.match(await s.run("onboard"), /no configurable repository \(outside\)/);
		assert.match(await s.run("bogus"), /usage: \/agentrails <onboard\|configure\|merging\|judgments\|export\|import\|status>/);
	}, TIMEOUT_MS);

	test("a cancelled Q&A writes nothing, keeps the draft and opens again only through /agentrails configure", async () => {
		const s = open({ form: () => undefined });
		await s.run("onboard");
		await recordAll(s);
		await s.emit("agent_end", {});
		assert.equal(s.notes.at(-1), "Agent rails: onboarding Q&A cancelled; nothing was written. Run /agentrails configure to answer it.");
		await s.emit("agent_end", {});
		assert.equal(s.forms.length, 1, "a later turn's end does not reopen a cancelled form");
		assert.equal(await s.run("onboard"), "Agent rails: every setup section is recorded; run /agentrails configure to answer the Q&A.");
		assert.equal(s.sent.length, 1, "onboard runs the setup skills only while a section is missing");
		await s.run("configure");
		assert.equal(s.forms.length, 2);
		assert.equal(existsSync(s.config), false);
		assert.ok(existsSync(s.draft()));
		assert.match(await s.run("status"), /config missing at .*\nonboarding in this session: in progress\ndraft: .*sections: commands, checkers, structure, houseStyle, tests; missing: nothing/);
	}, TIMEOUT_MS);

	test("a subagent's turn end or a session without UI opens no form", async () => {
		const s = open();
		await s.run("onboard");
		await recordAll(s);
		await s.emit("agent_end", {}, { ...s.ctx, agent: { kind: "task", id: "t1", name: "task", depth: 1 } });
		await s.emit("agent_end", {}, { ...s.ctx, hasUI: false });
		assert.equal(s.forms.length, 0);
	}, TIMEOUT_MS);

	test("a host that cannot draw forms is told so before any question", async () => {
		const s = open();
		await s.run("onboard");
		await recordAll(s);
		Reflect.deleteProperty(s.ctx.ui, "formDialog");
		assert.match(await s.run("configure"), /not written: this omp host cannot show forms/);
		assert.equal(s.asked.length, 0);
		assert.equal(existsSync(s.config), false);
	}, TIMEOUT_MS);
});

describe("/agentrails configure", () => {
	test("upgrades a cutover config in one submit and preserves the owner's settings", async () => {
		const s = open();
		const previous: AgentRailsConfig = JSON.parse(readFileSync(resolve(import.meta.dir, "fixtures/agentrails/valid/full.json"), "utf8"));
		const wanted: AgentRailsConfig = {
			...previous,
			repo: { ...previous.repo, slug: SLUG },
			ci: { enabled: true, runner: "ci-gate", requiredContext: "nuc-ci", budgetSeconds: 300.5 },
			gates: { ...previous.gates, pathCheck: false },
		};
		const { localReview: _localReview, ...gates } = wanted.gates;
		const old = {
			...wanted,
			onboarding: { ...wanted.onboarding, questionnaireVersion: 2 },
			commands: { ...wanted.commands, format: ["make", "format"] },
			gates: { ...gates, prove: true, structureReview: false },
			mergePolicies: wanted.mergePolicies.map(policy => ({ ...policy, proof: "required" })),
		};
		mkdirSync(join(s.root, ".agentrails"));
		writeFileSync(s.config, JSON.stringify({ ...old, gates: { ...old.gates, localReview: "invalid" } }));
		assert.match(await s.run("configure"), /gates.localReview: must be true or false/);
		assert.equal(s.forms.length, 0);
		writeFileSync(s.config, JSON.stringify(old));
		assert.equal((await resolveConfig({ exec: realExec }, ENGINE, s.root)).kind, "invalid");
		assert.match(await s.run("configure"), /has an invalid config/);
		assert.equal(s.forms.length, 0, "a legacy config with unrelated pack problems must stay closed");
		writeFileSync(join(s.root, "ledger.py"), "balance = 0\n");
		git(s.root, "add", "ledger.py");
		assert.match(await s.run("configure"), /config updated/);
		assert.equal(s.forms.length, 1);
		assert.equal(presetOf(s.forms[0] ?? "")["ci_budget_seconds"], "300.5");
		assert.deepEqual(s.read(), wanted);
		assert.equal((await resolveConfig({ exec: realExec }, ENGINE, s.root)).kind, "ok");
		assert.equal(existsSync(s.draft()), false);
	}, TIMEOUT_MS);

	test("rewrites only the Q&A sections, prefilled from the config", async () => {
		const s = open({ form: preset => ({ ...preset, autonomy: "full", ci_runner: "none" }) });
		const before: AgentRailsConfig = {
			...MINIMAL, mergePolicies: [{ base: "main", headPrefix: "", method: "merge" }], afterMerge: { argv: ["make", "sync"] },
			judgments: { "extension-impact/impact": { enabled: false } },
		};
		s.place(before);
		await s.run("configure");
		assert.match(s.notes.at(-1) ?? "", /example-owner\/ledger config updated/);
		const preset = presetOf(s.forms[0] ?? "");
		assert.deepEqual(["autonomy", "ci_runner", "ci_context"].map(name => preset[name]), ["pr", "github-actions", "gate"], "the form starts from the config");
		const after = s.read();
		const { autonomy, ci, gates, ...rest } = after;
		const { autonomy: _a, ci: _c, gates: _g, ...kept } = before;
		assert.deepEqual(rest, kept, "every section outside the Q&A, merge settings and judgment overrides included, is untouched");
		assert.deepEqual(autonomy, { branch: "allowed", pr: "allowed", merge: "allowed" });
		assert.deepEqual(ci, { enabled: false });
		assert.deepEqual(gates, MINIMAL.gates);
	}, TIMEOUT_MS);

	test("brings a config refused only for an older questionnaire version up to date; refuses other invalid configs", async () => {
		const s = open();
		s.place({ ...MINIMAL, onboarding: { ...MINIMAL.onboarding, questionnaireVersion: 0 + 2 } });
		assert.equal((await resolveConfig({ exec: realExec }, ENGINE, s.root)).kind, "invalid");
		await s.run("configure");
		assert.equal(s.read().onboarding.questionnaireVersion, 1);
		assert.equal((await resolveConfig({ exec: realExec }, ENGINE, s.root)).kind, "ok");
		s.place({ ...MINIMAL, commands: { commit: [] } });
		assert.match(await s.run("configure"), /has an invalid config \(commands.commit.*\); run \/agentrails onboard first\.$/);
		rmSync(s.config);
		assert.match(await s.run("configure"), /has no config; run \/agentrails onboard first\.$/);
		await s.run("onboard");
		s.session.reads.add("skill://setup-repo-proofs");
		await s.record("commands", { commit: ["make", "gate"] });
		assert.match(await s.run("configure"), /has no config; run \/agentrails onboard first\. The onboarding draft still lacks checkers, structure, houseStyle, tests, the test-guidance stamp\./);
		assert.equal(s.forms.length, 1, "configure opens no form before every setup section is recorded");
	}, TIMEOUT_MS);
});

describe("/agentrails export and import", () => {
	test("export writes the config outside every work tree only", async () => {
		const s = open();
		s.place(MINIMAL);
		assert.match(await s.run(`export ${join(s.root, "out.json")}`), /export refused: .*inside the Git work tree/);
		assert.match(await s.run(`export ${join(s.root, ".git", "out.json")}`), /export refused: .*inside a Git repository/);
		assert.match(await s.run("export"), /usage: \/agentrails export/);
		const target = join(s.temp, "ledger-config.json");
		assert.match(await s.run(`export ${target}`), /exported example-owner\/ledger config/);
		assert.deepEqual(JSON.parse(readFileSync(target, "utf8")), MINIMAL);
		assert.match(await s.run(`export ${target}`), /export refused: EEXIST/);
		rmSync(s.config);
		assert.match(await s.run(`export ${join(s.temp, "other.json")}`), /only a valid config is exported; this repository's is missing/);
	}, TIMEOUT_MS);

	test("import validates against the origin, and asks before it replaces a config", async () => {
		const s = open();
		const source = join(s.temp, "import.json");
		writeFileSync(source, JSON.stringify({ ...MINIMAL, commands: {} }));
		assert.match(await s.run(`import ${source}`), /import refused, .* is not a valid config for example-owner\/ledger:\ncommands.commit: is missing/);
		writeFileSync(source, JSON.stringify({ ...MINIMAL, repo: { ...MINIMAL.repo, slug: "example-owner/other" } }));
		assert.match(await s.run(`import ${source}`), /repo.slug: is 'example-owner\/other' but the origin remote names 'example-owner\/ledger'/);
		assert.equal(existsSync(s.config), false);
		writeFileSync(source, JSON.stringify(MINIMAL));
		assert.match(await s.run(`import ${source}`), /imported .* as example-owner\/ledger's config/);
		assert.deepEqual(s.read(), MINIMAL);
		assert.ok(s.exclude().includes("/.agentrails/"));
		writeFileSync(source, JSON.stringify({ ...MINIMAL, autonomy: { ...MINIMAL.autonomy, merge: "allowed" } }));
		assert.equal(await s.run(`import ${source}`), "Agent rails: import cancelled; the existing config was kept.");
		assert.equal(s.read().autonomy.merge, "ask");
		s.ctx.hasUI = false;
		assert.equal(s.notes.at(-1), "Agent rails: import cancelled; the existing config was kept.");
		await s.run(`import ${source}`);
		assert.ok(s.notes.includes("Agent rails: run /agentrails import in an interactive omp session."));
	}, TIMEOUT_MS);
});

describe("the agentrails_config tool", () => {
	test("refuses subagents, repositories not being onboarded, and on an onboarded repository writes only what the owner confirms", async () => {
		let allow = false;
		const s = open({ confirm: () => allow });
		s.session.reads.add("skill://setup-repo-proofs");
		const sub = await s.record("commands", MINIMAL.commands, { kind: "whole" }, { ...s.ctx, agent: { kind: "sub", id: "t", name: "task", depth: 1 } });
		assert.match(sub.text, /only the main agent records config sections/);
		assert.match((await s.record("commands", MINIMAL.commands)).text, /no onboarding is in progress for this repository in this session; ask the owner to run \/agentrails onboard/);
		assert.equal(existsSync(s.draft()), false);
		s.place(MINIMAL);
		const audited = { commit: ["make", "gate-commit"], audit: ["make", "audit"] };
		assert.match((await s.record("commands", audited)).text, /the owner declined the commands rewrite; the config is unchanged/);
		assert.deepEqual(s.read(), MINIMAL);
		allow = true;
		assert.match((await s.record("commands", audited)).text, /commands written to/);
		assert.deepEqual([s.read().commands, s.read().gates.audit], [audited, true], "gates.audit follows commands.audit");
		assert.deepEqual(s.read().onboarding, MINIMAL.onboarding, "the tool never stamps an onboarded config");
		s.ctx.hasUI = false;
		assert.match((await s.record("houseStyle", { version: 1 })).text, /needs the owner's confirmation in an interactive omp session/);
	}, TIMEOUT_MS);
});

describe("the agentrails_config tool on a budget raise", () => {
	test("a rewrite that raises a machine's limit names the raise and records the owner's signed approval; an unchanged budget adds none", async () => {
		const s = open({ confirm: () => true });
		const { approvals: _approvals, ...unapproved } = MINIMAL;
		s.place({ ...unapproved, approvals: [] });
		s.session.reads.add("skill://test-guidance");
		assert.match((await s.record("tests", tests)).text, /tests written to/);
		assert.deepEqual(s.read().approvals, [], "the measured budget stands without an approval");
		const raised = JSON.parse(JSON.stringify(tests).replace('"wall_limit_s":20', '"wall_limit_s":30'));
		assert.match((await s.record("tests", raised)).text, /tests written to/);
		const prompt = s.asked.filter(entry => entry.kind === "confirm").at(-1)?.options[0] ?? "";
		assert.match(prompt, /approves these budget raises:\n- a1b2c3d4e5f60718: .*20.* -> 30/);
		assert.deepEqual(s.read().approvals.map(entry => [entry.kind, entry.target, entry.approvedBy]), [["budget", "a1b2c3d4e5f60718", "example-owner"]]);
		assert.ok(JSON.stringify(s.read().tests).includes('"wall_limit_s":30'));
	}, TIMEOUT_MS);
});

describe("/agentrails merging", () => {
	test("keeps, removes and adds policies, sets the after-merge command, and validates the after-merge command", async () => {
		const s = open({
			form: (preset, round) => {
				const added = { ...preset, keep: [], add: "yes", head_prefix: "agent/nuc-sync-", method: "merge" };
				return round === 0 ? { ...added, after_argv: "make sync" } : { ...added, after_argv: '["make", "sync"]' };
			},
		});
		s.place({ ...MINIMAL, mergePolicies: [{ base: "main", headPrefix: "release/", method: "merge" }] });
		assert.match(await s.run("merging"), /merge settings updated .*1 policies, an after-merge command/);
		assert.deepEqual(presetOf(s.forms[0] ?? ""), {
			keep: "0", add: "no", base: "main", head_prefix: "", method: "rebase", after_argv: "", after_paths: "",
		}, "every current policy is kept and nothing is added unless the owner says so");
		assert.match(s.forms[1] ?? "", /After-merge command: write a JSON array/);
		const config = s.read();
		assert.deepEqual([config.mergePolicies, config.afterMerge], [[{ base: "main", headPrefix: "agent/nuc-sync-", method: "merge" }], { argv: ["make", "sync"] }]);
	}, TIMEOUT_MS);

	test("clears the after-merge command, and refuses without a valid config or an interactive UI", async () => {
		const s = open({ form: preset => ({ ...preset, after_argv: "" }) });
		assert.match(await s.run("merging"), /changes a valid config, and this repository's is missing; run \/agentrails onboard/);
		s.place({ ...MINIMAL, afterMerge: { argv: ["make", "sync"] } });
		await s.run("merging");
		assert.deepEqual([s.read().afterMerge, s.read().mergePolicies], [undefined, []]);
		s.ctx.hasUI = false;
		assert.match(await s.run("merging"), /run \/agentrails merging in omp's interactive terminal UI/);
	}, TIMEOUT_MS);
});

describe("/agentrails judgments", () => {
	test("walks one form per judgment from the config's settings, offers log only only below a blocking shipped mode, and writes once", async () => {
		const s = open({ form: preset => {
			if ("implementation-integrity/weakens_verification" in preset) return { ...preset, "implementation-integrity/weakens_verification": "shadow" };
			return "extension-impact/impact" in preset ? { ...preset, "extension-impact/impact": "shipped" } : preset;
		} });
		s.place({ ...MINIMAL, judgments: { "extension-impact/impact": { enabled: false } } });
		assert.match(await s.run("judgments"), /judgment settings updated .*1 question\(s\) differ from their shipped setting/);
		const fields = s.forms.flatMap(html => parseHtmlForm(html).fields);
		const offered = (name: string) => fields.find(field => field.name === name);
		const values = (name: string) => { const field = offered(name); return field?.kind === "choice" ? field.options.map(option => option.value) : []; };
		assert.deepEqual(values("code-duplication/same_operation"), ["shipped", "off"], "a question that ships logging only cannot be made to block or log");
		assert.deepEqual(values("implementation-integrity/weakens_verification"), ["shipped", "shadow", "off"]);
		assert.equal(presetOf(s.forms.find(html => html.includes("extension-impact/impact")) ?? "")["extension-impact/impact"], "off", "each form starts from the config");
		assert.ok(s.forms.every(html => html.includes("<table>")), "each judgment's questions are tabled");
		assert.deepEqual(s.read().judgments, { "implementation-integrity/weakens_verification": { enabled: true, mode: "shadow" } });
	}, TIMEOUT_MS);

	test("a cancelled walkthrough writes nothing", async () => {
		const s = open({ form: (preset, round) => round === 0 ? { ...preset, "code-duplication/same_operation": "off" } : undefined });
		s.place(MINIMAL);
		assert.equal(await s.run("judgments"), "Agent rails: judgments cancelled; nothing was written.");
		assert.deepEqual(s.read(), MINIMAL);
	}, TIMEOUT_MS);
});
