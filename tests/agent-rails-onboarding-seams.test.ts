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
	return Object.fromEntries(parseHtmlForm(html).fields.flatMap(field => field.kind === "text"
		? [[field.name, field.value]]
		: field.options.filter(option => option.checked).map(option => [field.name, option.value])));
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
	registerOwnerSurface(pi, { check: { argv: CHECK }, engineDir: ENGINE, skillsDir: skills, session: () => session });
	const ui = {
		async select(title: string, options: ExtensionUISelectItem[]) {
			const labels = options.map(option => option instanceof Object ? option.label : option);
			asked.push({ kind: "select", title, options: labels });
			return script.select ? script.select(title, labels) : labels[0];
		},
		async confirm(title: string) { asked.push({ kind: "confirm", title, options: [] }); return script.confirm?.(title) ?? false; },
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

// The owner's answers for the onboarding Q&A this suite pins: the first form changes autonomy, drops the path
// check, asks for the rule, judgment and merge-policy dialogs and gives a malformed after-merge command; the
// second fixes the command.
function ownerAnswers(): Script {
	let rulePicked = false;
	const selects: [RegExp, string][] = [
		[/^Judgment question structure-naming\/same_thing$/, "shadow"], [/^Judgment question extension-impact\/impact$/, "off"],
		[/^New merge policy: merge method/, "rebase"],
	];
	return {
		form: (preset, round) => {
			if (round > 1) return undefined;
			if (round > 0) return { ...preset, after_argv: '["make", "sync"]' };
			const { gate_pathCheck: _off, ...rest } = preset;
			return { ...rest, autonomy: "pr", review_rules: "yes", review_judgments: "yes", add_policy: "yes", after_argv: "make sync" };
		},
		select: (title, options) => {
			if (title.startsWith("Code-check rules")) {
				const pick = rulePicked ? "done" : "CODE.no-comments: on";
				rulePicked = true;
				return pick;
			}
			return selects.find(([pattern]) => pattern.test(title))?.[1] ?? options[0];
		},
		confirm: title => !title.startsWith("Add another merge policy"),
		input: title => {
			if (title.startsWith("New merge policy: base")) return "main";
			return title.startsWith("New merge policy: head") ? "agent/" : "";
		},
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

describe("the onboarding Q&A", () => {
	test("the onboarding instruction maps each skill's outputs to its sections", () => {
		const text = onboardingInstruction(SLUG, "/repo", ["commands", "tests"], "/rails/setup/code-index.sh");
		for (const fragment of [
			"still missing: commands, tests", "skill://setup-repo-proofs", "commands: the repository's commit, ci and audit entry points",
			"commit is the check entrypoint its hook runs", "checkers, structure and houseStyle", "--list-rules", "skill://test-guidance", "translate its tier map, adoption choice and signed plan into the tests section schema", "engine/data/config-template.json, tests", "guardrails init --repo /repo --out", "bash /rails/setup/code-index.sh --repo /repo", "DUPLICATION.code-index", "/.proofs/", "end your turn: the owner's Q&A form opens then", "budget and exemption approvals",
		]) assert.ok(text.includes(fragment), fragment);
	});
});

describe("/agentrails onboard", () => {
	test("runs the setup skills into a draft, then one preset form with the approvals, and writes a valid excluded config", async () => {
		const s = open(ownerAnswers());
		mkdirSync(join(s.root, ".githooks"));
		assert.deepEqual(s.completions("co").map((item: { value: string }) => item.value), ["configure"]);
		assert.match(await s.run("onboard"), /onboarding example-owner\/ledger started/);
		assert.equal(s.sent.length, 1);
		assert.ok(s.sent[0]?.includes("still missing: commands, checkers, structure, houseStyle, tests"), s.sent.join("\n"));
		assert.deepEqual([s.session.onboarding.has(s.root), s.activeTools()], [true, ["agentrails", "agentrails_config", "handoff"]],
			"onboarding starts, and switches the rails' tools on for the agent");
		assert.ok(s.exclude().includes("/.agentrails/") && s.exclude().includes("/.proofs/"), s.exclude().join("|"));

		const unread = await s.record("commands", { commit: ["make", "gate"] });
		assert.equal(unread.code, "agentrails-config-write");
		assert.match(unread.text, /read skill:\/\/setup-repo-proofs in this session before recording commands/);
		s.session.reads.add("skill://setup-repo-proofs/references/run-state.md");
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
			autonomy: "full", ci_runner: "github-actions", ci_context: "gate",
			gate_commitChecks: "yes", gate_pathCheck: "yes", gate_prove: "yes", gate_structureReview: "yes",
			after_argv: "", after_paths: "", approve_0: "yes",
		}, "every answer is preset: full autonomy, the CI context seen on main, every gate on and the budget approval ticked");
		assert.ok(parsed.fields.every(field => field.kind !== "choice" || !field.other), "no free-text Other answer");
		const long = parsed.fields.flatMap(field => field.kind === "choice" ? field.options.map(option => spansText(option.label)) : []).filter(label => label.length > 20);
		assert.deepEqual(long, [], "every option fits the dialog's 20-character folded pill");
		const explained = parsed.sections.filter(section => section.fieldset && spansText(section.title) !== "Approvals");
		assert.ok(explained.length >= 6 && explained.every(section => section.blocks.some(block => block.kind === "text" && spansText(block.spans).includes("Example"))),
			"each question explains itself with an example");
		assert.match(first, /<strong>Approve 1<\/strong>: budget <code>a1b2c3d4e5f60718<\/code>: fast-tier budget on darwin-arm64, python 3.12: 20 s wall, 0.5 s per test/);
		assert.match(second, /Fix these, then submit again:.*After-merge command: write a JSON array/s);
		assert.equal(presetOf(second)["autonomy"], "pr", "a re-shown form keeps what the owner submitted");
		const config = s.read();
		assert.deepEqual({ autonomy: config.autonomy, ci: config.ci, gates: config.gates, judgments: config.judgments, mergePolicies: config.mergePolicies, afterMerge: config.afterMerge }, {
			autonomy: { branch: "allowed", pr: "allowed", merge: "ask" },
			ci: { enabled: true, runner: "github-actions", requiredContext: "gate" },
			gates: { commitChecks: true, pathCheck: false, prove: true, structureReview: true, rules: { "CODE.no-comments": false }, audit: false },
			judgments: { "structure-naming/same_thing": { enabled: true, mode: "shadow" }, "extension-impact/impact": { enabled: false } },
			mergePolicies: [{ base: "main", headPrefix: "agent/", method: "rebase", proof: true }],
			afterMerge: { argv: ["make", "sync"] },
		});
		assert.deepEqual(config.repo, { slug: SLUG, defaultBranch: "main" });
		assert.equal(config.onboarding.skills["setup-repo-proofs"]?.version, await skillVersion(join(s.skills, "setup-repo-proofs")));
		assert.deepEqual(config.onboarding.skills["test-guidance"]?.scope, { kind: "paths", paths: ["tests"] });
		assert.deepEqual(config.approvals.map(entry => [entry.kind, entry.target, entry.approvedBy]), [["budget", "a1b2c3d4e5f60718", "example-owner"]]);
		assert.deepEqual(config.commands, { commit: ["make", "gate"] });
		assert.equal((await resolveConfig({ exec: realExec }, ENGINE, s.root)).kind, "ok");
		assert.equal(git(s.root, "status", "--porcelain", "--untracked-files=all"), "", "the config and draft stay out of Git");
		assert.equal(existsSync(s.draft()), false, "onboarding deletes the draft");
		assert.equal(s.session.onboarding.has(s.root), false);
		assert.equal(git(s.root, "config", "--get", "core.hooksPath").trim(), ".githooks");
		const offered = s.asked.flatMap(entry => [entry.title, ...(entry.kind === "form" ? entry.options : [])]);
		assert.ok(!offered.some(text => /ask_first|dependency-severity\/impact|audit/.test(text)), offered.join("\n"));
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
		// A proof-free dependabot/ policy would also cover a branch an agent names dependabot/…, so none is proposed.
		mkdirSync(join(s.root, ".github"));
		writeFileSync(join(s.root, ".github", "dependabot.yml"), "version: 2\n");
		await s.run("onboard");
		await recordAll(s);
		await s.run("configure");
		assert.doesNotMatch(s.forms[0] ?? "", /policy_0/);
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
		assert.match(await s.run("bogus"), /usage: \/agentrails <onboard\|configure\|export\|import\|status>/);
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
	test("rewrites only the Q&A sections, prefilled from the config", async () => {
		const s = open({ form: preset => ({ ...preset, autonomy: "full", ci_runner: "none" }) });
		const before: AgentRailsConfig = { ...MINIMAL, mergePolicies: [{ base: "main", headPrefix: "", method: "merge", proof: false }], judgments: { "extension-impact/impact": { enabled: false } } };
		s.place(before);
		await s.run("configure");
		assert.match(s.notes.at(-1) ?? "", /example-owner\/ledger config updated/);
		const preset = presetOf(s.forms[0] ?? "");
		assert.deepEqual(["autonomy", "ci_runner", "ci_context", "policy_0"].map(name => preset[name]), ["pr", "github-actions", "gate", "yes"], "the form starts from the config");
		assert.equal(preset["approve_0"], undefined, "an approved budget is not asked again");
		const after = s.read();
		const { autonomy, ci, gates, judgments, mergePolicies, afterMerge, ...rest } = after;
		const { autonomy: _a, ci: _c, gates: _g, judgments: _j, mergePolicies: _m, ...kept } = before;
		assert.deepEqual(rest, kept, "every section outside the Q&A is untouched");
		assert.deepEqual(autonomy, { branch: "allowed", pr: "allowed", merge: "allowed" });
		assert.deepEqual(ci, { enabled: false });
		assert.deepEqual(gates, MINIMAL.gates);
		assert.deepEqual(judgments, before.judgments, "unreviewed judgment overrides are kept");
		assert.deepEqual(mergePolicies, before.mergePolicies);
		assert.equal(afterMerge, undefined);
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
