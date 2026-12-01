// The owner's command surface for a repository's agent-rails config: the /agentrails slash
// command (onboard, configure, export, import, status) and the agentrails_config tool the main
// agent records the setup sections with. A slash command is typed by the owner; agents cannot run
// it. Every subcommand that prompts needs an interactive omp session (ctx.hasUI).
import { readFile, stat, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { z, type ExtensionAPI, type ExtensionContext, type ExtensionUIContext } from "@oh-my-pi/pi-coding-agent";
import {
	SECTION_SKILL, SETUP_SECTIONS, checkFile, checkSection, deleteDraft, draftGaps, draftPath, emptyDraft, engineChecked, ensureRepoExcludes,
	neededApprovals, readDraft, runConfigCheck, skillScope, skillVersion, writeConfig, writeDraft, type ConfigCheck, type Draft, type SetupSection,
} from "./config-writer.ts";
import { QUESTIONNAIRE_VERSION, runQuestionnaire, type CiContext, type ProposedPolicy, type QaEnv, type QaResult, type QaSections } from "./questionnaire.ts";
import { resolveConfig, type AfterMerge, type AgentRailsConfig, type Commands, type ConfigState, type EngineSection } from "./repo-config.ts";
import { parseOrigin } from "./git-paths.ts";
import { githubLogin, registerOwnerApprovals } from "./owner-approvals.ts";
import type { RailCode } from "./rails-ledger.ts";
import { SUBPROCESS_TIMEOUT_MS } from "./rails-runtime.ts";

export { skillVersion } from "./config-writer.ts";

/** The session state onboarding shares with the rails: skill reads seen and repositories mid-onboarding (main checkouts). */
export type OnboardingSession = { reads: Set<string>; onboarding: Set<string> };
export type OnboardingContext = Pick<ExtensionContext, "cwd" | "hasUI" | "agent" | "sessionManager"> & {
	ui: Pick<ExtensionUIContext, "select" | "confirm" | "input" | "notify" | "formDialog">;
};
export type AgentRailsDeps = {
	check: ConfigCheck; engineDir: string; skillsDir: string; session: (ctx: OnboardingContext) => OnboardingSession;
};
type AgentRailsApi = Pick<ExtensionAPI, "exec" | "on" | "registerCommand" | "registerTool" | "sendUserMessage">;
type Located = Extract<ConfigState, { main: string }>;
type Run = { pi: AgentRailsApi; deps: AgentRailsDeps; ctx: OnboardingContext };

const SUBCOMMANDS = {
	onboard: "run the setup skills; the Q&A form opens when the agent has recorded every section",
	configure: "answer the Q&A and write .agentrails/config.json, from a finished onboarding draft or the current config",
	export: "export <file>: write the config to a file outside every Git work tree",
	import: "import <file>: validate a config file against this repository's origin and write it",
	status: "show the config state, problems, onboarding state and draft",
} as const;
type Subcommand = keyof typeof SUBCOMMANDS;
const isSubcommand = (word: string): word is Subcommand => Object.keys(SUBCOMMANDS).includes(word);

const rulesList = z.object({ rules: z.array(z.object({ id: z.string(), summary: z.string() })) });
const questionsList = z.object({ questions: z.array(z.object({ key: z.string(), mode: z.enum(["enforced", "shadow"]), shadowable: z.boolean() })) });
const toolParams = z.object({
	section: z.enum(SETUP_SECTIONS).describe("the config section: commands, checkers, structure or houseStyle after skill://setup-repo-proofs; tests after skill://test-guidance"),
	value: z.record(z.string(), z.unknown()).describe("the whole section value, as engine/data/config-template.json describes it"),
	scope: skillScope.describe("what the skill run covered: {kind: whole}, {kind: changed} or {kind: paths, paths: [...]}"),
});
type ToolParams = z.infer<typeof toolParams>;

const say = (ctx: OnboardingContext, text: string, level: "info" | "error" = "info") => ctx.ui.notify(text, level);
const reply = (text: string) => ({ content: [{ type: "text" as const, text }], details: {} });

/** The fixed instruction /agentrails onboard sends the agent while setup sections are missing. */
export function onboardingInstruction(slug: string, root: string, gaps: string[], codeIndexSetup: string): string {
	return [
		`Agent rails onboarding for ${slug}. The owner ran /agentrails onboard; still missing: ${gaps.join(", ")}.`,
		"1. Read skill://setup-repo-proofs and run it against this repository. Record what it settles with the agentrails_config tool:",
		"   - commands: the repository's commit, ci and audit entry points the skill installs, as argv arrays: commit is the check " +
			"entrypoint its hook runs, ci the entrypoint its CI job runs with the full T1 and T2 suite, audit its dependency audit;",
		"   - checkers, structure and houseStyle: the settings the engine needs (the extension's engine/data/config-template.json).",
		"     Rule IDs come from `guardrails config-check --list-rules`, never from the skill's assets/guardrail-rules.json.",
		"2. Read skill://test-guidance and run it against this repository. It writes no rails config: translate its tier map, adoption choice and " +
			"signed plan into the tests section schema (the extension's engine/data/config-template.json, tests) and record it with the agentrails_config tool.",
		`   A draft from \`guardrails init --repo ${root} --out <a file outside the repository>\` may seed these sections.`,
		`3. Once the repository's declared dependencies are installed, run \`bash ${codeIndexSetup} --repo ${root}\`. It installs the code index's pinned model ` +
			"on this machine (about 640 MB, on the first run only) and builds this repository's index, which the PR duplication judgments read. " +
			"If it reports a DUPLICATION.code-index finding, fix what it names (for example install the missing dependency) and run it again.",
		"4. Do not edit .git/info/exclude: the extension keeps /.agentrails/ and /.proofs/ out of Git. Set core.hooksPath only to a directory inside the repository (for example .githooks); any other value is refused.",
		"5. When every section is recorded, end your turn: the owner's Q&A form opens then. It is one form, preset to the recommended answers, " +
			"that asks the Q&A and the budget and exemption approvals the tests section needs, then writes .agentrails/config.json.",
	].join("\n");
}

function located(state: ConfigState, ctx: OnboardingContext): state is Located {
	if ("main" in state) return true;
	say(ctx, `Agent rails: this directory has no configurable repository (${state.kind}): ${state.reason}`, "error");
	return false;
}

function interactive(ctx: OnboardingContext, sub: Subcommand): boolean {
	if (!ctx.hasUI) say(ctx, `Agent rails: run /agentrails ${sub} in an interactive omp session.`, "error");
	return ctx.hasUI;
}

async function gitText(run: Run, main: string, args: string[]): Promise<string | undefined> {
	const result = await run.pi.exec("git", args, { cwd: main, timeout: SUBPROCESS_TIMEOUT_MS });
	return result.code === 0 && !result.killed ? result.stdout.trim() : undefined;
}

async function originOf(run: Run, main: string): Promise<string | undefined> {
	const url = await gitText(run, main, ["remote", "get-url", "origin"]);
	return url === undefined ? undefined : parseOrigin(url) ?? undefined;
}

async function defaultBranch(run: Run, main: string): Promise<string | undefined> {
	const head = await gitText(run, main, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"]);
	return head?.startsWith("origin/") ? head.slice("origin/".length) : undefined;
}

async function listed(run: Run, main: string, flag: string): Promise<string> {
	const ran = await runConfigCheck(run.pi, run.deps.check, main, [flag]);
	if ("failure" in ran) throw new Error(ran.failure);
	return ran.line;
}

async function ciContexts(run: Run, main: string, path: string): Promise<CiContext[]> {
	const found = new Map<string, CiContext>();
	for (const [endpoint, query, source] of [["check-runs", ".check_runs[].name", "check-run"], ["status", ".statuses[].context", "status"]] as const) {
		const result = await run.pi.exec("gh", ["api", `${path}/${endpoint}`, "--jq", query], { cwd: main, timeout: SUBPROCESS_TIMEOUT_MS });
		if (result.code !== 0 || result.killed) continue;
		for (const name of result.stdout.split("\n").map(line => line.trim()).filter(Boolean)) if (!found.has(name)) found.set(name, { name, source });
	}
	return [...found.values()];
}

// Dependabot opens its update PRs on dependabot/ branches; no agent wrote them, so no proof covers them.
async function proposedPolicies(main: string, branch: string): Promise<ProposedPolicy[]> {
	for (const name of ["dependabot.yml", "dependabot.yaml"]) {
		if (await stat(join(main, ".github", name)).then(found => found.isFile(), () => false)) {
			return [{ policy: { base: branch, headPrefix: "dependabot/", method: "rebase", proof: false }, why: `.github/${name} opens these PRs, and no agent wrote them` }];
		}
	}
	return [];
}

type QaAt = { main: string; slug: string; branch: string };

async function qaEnv(run: Run, at: QaAt, config: Pick<AgentRailsConfig, "tests" | "approvals">, current: QaSections | undefined): Promise<QaEnv> {
	const rules = rulesList.parse(JSON.parse(await listed(run, at.main, "--list-rules"))).rules;
	const questions = questionsList.parse(JSON.parse(await listed(run, at.main, "--list-questions"))).questions;
	const needed = await neededApprovals(run.pi, run.deps.check, at.main, config.tests);
	const pending = needed.filter(entry => !config.approvals.some(approval => approval.kind === entry.kind && approval.target === entry.target));
	return {
		branch: at.branch, rules, questions, current, pending, problems: [],
		contexts: await ciContexts(run, at.main, `repos/${at.slug}/commits/${at.branch}`),
		proposedPolicies: current === undefined ? await proposedPolicies(at.main, at.branch) : [],
	};
}

/**
 * Runs the Q&A until the engine accepts the config it gives, then writes it. A refusal shows the
 * form again with the engine's problems and the owner's answers kept.
 */
async function answeredConfig(run: Run, main: string, base: QaBase, env: QaEnv): Promise<"written" | "cancelled" | { failure: string }> {
	if (!run.ctx.ui.formDialog) return { failure: "this omp host cannot show forms; run /agentrails in omp's terminal UI" };
	let next = env;
	for (;;) {
		const answered = await runQuestionnaire(run.ctx.ui, next);
		if (answered === undefined) return "cancelled";
		const approvals = await signedApprovals(run, main, answered);
		if (approvals instanceof Error) return { failure: `the owner's GitHub login is needed for approvedBy and ${approvals.message}` };
		const written = await writeConfig(run.pi, run.deps.check, main, withQa({ ...base, approvals: [...base.approvals, ...approvals] }, answered.sections));
		if (written.ok) return "written";
		next = { ...next, current: answered.sections, problems: written.problems };
	}
}

async function signedApprovals(run: Run, main: string, answered: QaResult): Promise<AgentRailsConfig["approvals"] | Error> {
	if (!answered.approved.length) return [];
	const login = await githubLogin(run.pi, main);
	if (login instanceof Error) return login;
	const approvedAt = new Date().toISOString();
	return answered.approved.map(entry => ({ kind: entry.kind, target: entry.target, reason: `${entry.detail}; approved in the agent-rails Q&A`, approvedBy: login, approvedAt }));
}

/** The Q&A sections of a config, to prefill /agentrails configure. */
export function qaSections(config: AgentRailsConfig): QaSections {
	const { audit: _audit, ...gates } = config.gates;
	const sections: QaSections = { autonomy: config.autonomy, ci: config.ci, gates, judgments: config.judgments, mergePolicies: config.mergePolicies };
	if (config.afterMerge) sections.afterMerge = config.afterMerge;
	return sections;
}

type QaBase = Omit<AgentRailsConfig, keyof QaSections>;

/** base with the Q&A's sections; gates.audit follows commands.audit, and afterMerge is dropped when the owner declined it. */
export function withQa(base: QaBase, qa: QaSections): AgentRailsConfig {
	const { afterMerge: _previous, ...rest }: QaBase & { afterMerge?: AfterMerge } = base;
	const next: AgentRailsConfig = {
		...rest, autonomy: qa.autonomy, ci: qa.ci, gates: { ...qa.gates, audit: base.commands.audit !== undefined },
		judgments: qa.judgments, mergePolicies: qa.mergePolicies,
	};
	if (qa.afterMerge) next.afterMerge = qa.afterMerge;
	return next;
}

function draftBase(at: { slug: string; branch: string }, draft: Draft): { base: QaBase } | { lacking: string } {
	const { commands, checkers, structure, houseStyle, tests } = draft.sections;
	const proofs = draft.skills["setup-repo-proofs"];
	const guidance = draft.skills["test-guidance"];
	if (!commands || !checkers || !structure || !houseStyle || !tests || !proofs || !guidance) return { lacking: draftGaps(draft).join(", ") };
	return {
		base: {
			schemaVersion: 1, repo: { slug: at.slug, defaultBranch: at.branch },
			onboarding: {
				completedAt: new Date().toISOString(), questionnaireVersion: QUESTIONNAIRE_VERSION,
				skills: { "setup-repo-proofs": proofs, "test-guidance": guidance },
			},
			commands: engineChecked<Commands>(commands), checkers, structure, houseStyle: engineChecked<{ version: number }>(houseStyle), tests,
			exceptions: draft.exceptions, approvals: draft.approvals,
		},
	};
}

async function offerHooksPath(run: Run, main: string): Promise<string | undefined> {
	const hooks = await stat(join(main, ".githooks")).then(found => found.isDirectory(), () => false);
	if (!hooks || await gitText(run, main, ["config", "--get", "core.hooksPath"]) === ".githooks") return undefined;
	const asked = await run.ctx.ui.confirm("Set core.hooksPath to .githooks?", "The repository ships .githooks, where setup-repo-proofs wires its gates. Agents may set core.hooksPath only to a directory inside the repository.");
	if (!asked) return "core.hooksPath is unchanged.";
	return await gitText(run, main, ["config", "core.hooksPath", ".githooks"]) === undefined
		? "git config core.hooksPath .githooks failed; set it yourself." : "core.hooksPath is .githooks.";
}

async function startOnboarding(run: Run, state: Located, slug: string, gaps: string[]): Promise<void> {
	await ensureRepoExcludes(run.pi, state.main);
	run.deps.session(run.ctx).onboarding.add(state.main);
	say(run.ctx, `Agent rails: onboarding ${slug} started. The agent runs the setup skills and records: ${gaps.join(", ")}. The Q&A form opens when it has recorded them.`);
	await run.pi.sendUserMessage(onboardingInstruction(slug, state.main, gaps, resolve(run.deps.engineDir, "..", "setup", "code-index.sh")));
}

async function finishOnboarding(run: Run, state: Located, slug: string, draft: Draft): Promise<void> {
	const branch = await defaultBranch(run, state.main);
	if (branch === undefined) return say(run.ctx, "Agent rails: cannot read origin's default branch; run git remote set-head origin --auto, then retry.", "error");
	const assembled = draftBase({ slug, branch }, draft);
	if ("lacking" in assembled) return say(run.ctx, `Agent rails: cannot finish onboarding: the draft still lacks ${assembled.lacking}.`, "error");
	if (state.kind === "invalid" && !await run.ctx.ui.confirm("Replace the invalid config?", state.problems.join("\n"))) {
		return say(run.ctx, "Agent rails: the invalid config was kept; nothing was written.");
	}
	const env = await qaEnv(run, { main: state.main, slug, branch }, assembled.base, undefined);
	const outcome = await answeredConfig(run, state.main, assembled.base, env);
	if (outcome === "cancelled") return say(run.ctx, "Agent rails: onboarding Q&A cancelled; nothing was written. Run /agentrails configure to answer it.");
	if (outcome !== "written") return say(run.ctx, `Agent rails: the onboarding config was not written: ${outcome.failure}`, "error");
	await deleteDraft(run.pi, state.main);
	run.deps.session(run.ctx).onboarding.delete(state.main);
	const hooks = await offerHooksPath(run, state.main);
	say(run.ctx, `Agent rails: ${slug} is onboarded (${state.path}).${hooks ? ` ${hooks}` : ""}`);
}

// onboard runs the setup skills; configure answers the Q&A once they recorded every section.
async function onboard(run: Run): Promise<void> {
	if (!interactive(run.ctx, "onboard")) return;
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!located(state, run.ctx)) return;
	if (state.kind === "ok") return say(run.ctx, `Agent rails: ${state.config.repo.slug} is already onboarded (${state.path}); run /agentrails configure to change the Q&A answers.`);
	const slug = await originOf(run, state.main);
	if (slug === undefined) return say(run.ctx, "Agent rails: cannot read this repository's GitHub origin.", "error");
	const gaps = draftGaps(await readDraft(run.pi, state.main));
	if (!gaps.length) return say(run.ctx, "Agent rails: every setup section is recorded; run /agentrails configure to answer the Q&A.");
	return startOnboarding(run, state, slug, gaps);
}

const ONLY_QUESTIONNAIRE = /^onboarding\.questionnaireVersion: /;

// The config configure rewrites: a valid one, or one refused only for an older questionnaire version.
async function configurable(state: Located): Promise<AgentRailsConfig | undefined> {
	if (state.kind === "ok") return state.config;
	if (state.kind === "invalid" && state.problems.every(problem => ONLY_QUESTIONNAIRE.test(problem))) {
		const config: AgentRailsConfig = JSON.parse(await readFile(state.path, "utf8"));
		return config;
	}
	return undefined;
}

// configure without a usable config: the first Q&A, from an onboarding draft with every section recorded.
async function firstQa(run: Run, state: Located): Promise<void> {
	const draft = await readDraft(run.pi, state.main);
	const gaps = draftGaps(draft);
	if (draft === null || gaps.length) {
		const why = state.kind === "invalid" ? `has an invalid config (${state.problems.join("; ")})` : "has no config";
		const lacking = draft === null ? "" : ` The onboarding draft still lacks ${gaps.join(", ")}.`;
		return say(run.ctx, `Agent rails: this repository ${why}; run /agentrails onboard first.${lacking}`, "error");
	}
	const slug = await originOf(run, state.main);
	if (slug === undefined) return say(run.ctx, "Agent rails: cannot read this repository's GitHub origin.", "error");
	return finishOnboarding(run, state, slug, draft);
}

async function configure(run: Run): Promise<void> {
	if (!interactive(run.ctx, "configure")) return;
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!located(state, run.ctx)) return;
	const config = await configurable(state);
	if (config === undefined) return firstQa(run, state);
	const at = { main: state.main, slug: config.repo.slug, branch: config.repo.defaultBranch };
	const base = { ...config, onboarding: { ...config.onboarding, questionnaireVersion: QUESTIONNAIRE_VERSION } };
	const outcome = await answeredConfig(run, state.main, base, await qaEnv(run, at, config, qaSections(config)));
	if (outcome === "cancelled") return say(run.ctx, "Agent rails: configure cancelled; nothing was written.");
	say(run.ctx, outcome === "written" ? `Agent rails: ${config.repo.slug} config updated (${state.path}).` : `Agent rails: the config was not written: ${outcome.failure}`, outcome === "written" ? "info" : "error");
}

async function outsideWorkTrees(run: Run, target: string): Promise<string | undefined> {
	const dir = dirname(target);
	if (!await stat(dir).then(found => found.isDirectory(), () => false)) return `${dir} is not a directory`;
	const result = await run.pi.exec("git", ["rev-parse", "--show-toplevel"], { cwd: dir, timeout: SUBPROCESS_TIMEOUT_MS });
	if (result.code === 128 && result.stderr.includes("not a git repository")) return undefined;
	return result.code === 0 ? `${target} is inside the Git work tree ${result.stdout.trim()}` : `${target} is inside a Git repository (${result.stderr.trim()})`;
}

async function exportConfig(run: Run, file: string): Promise<void> {
	if (!file) return say(run.ctx, "Agent rails: usage: /agentrails export <file outside every Git work tree>", "error");
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!located(state, run.ctx)) return;
	if (state.kind !== "ok") return say(run.ctx, `Agent rails: only a valid config is exported; this repository's is ${state.kind}.`, "error");
	const target = resolve(run.ctx.cwd, file);
	const inside = await outsideWorkTrees(run, target);
	if (inside) return say(run.ctx, `Agent rails: export refused: ${inside}; choose a file outside every Git work tree.`, "error");
	const done = await writeFile(target, `${JSON.stringify(state.config, null, 2)}\n`, { flag: "wx" }).then(() => undefined, (error: Error) => error.message);
	say(run.ctx, done === undefined ? `Agent rails: exported ${state.config.repo.slug} config to ${target}.` : `Agent rails: export refused: ${done}`, done === undefined ? "info" : "error");
}

async function importConfig(run: Run, file: string): Promise<void> {
	if (!file) return say(run.ctx, "Agent rails: usage: /agentrails import <file>", "error");
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!located(state, run.ctx)) return;
	const source = resolve(run.ctx.cwd, file);
	const slug = await originOf(run, state.main);
	if (slug === undefined) return say(run.ctx, "Agent rails: cannot read this repository's GitHub origin.", "error");
	const verdict = await checkFile(run.pi, run.deps.check, state.main, source, slug);
	if (!verdict.ok) return say(run.ctx, `Agent rails: import refused, ${source} is not a valid config for ${slug}:\n${verdict.problems.join("\n")}`, "error");
	if (state.kind !== "missing" && (!interactive(run.ctx, "import") || !await run.ctx.ui.confirm(`Replace ${state.path}?`, `The repository already has a ${state.kind} config.`))) {
		return say(run.ctx, "Agent rails: import cancelled; the existing config was kept.");
	}
	const config: AgentRailsConfig = JSON.parse(await readFile(source, "utf8"));
	const written = await writeConfig(run.pi, run.deps.check, state.main, config);
	if (!written.ok) return say(run.ctx, `Agent rails: import refused:\n${written.problems.join("\n")}`, "error");
	await deleteDraft(run.pi, state.main);
	run.deps.session(run.ctx).onboarding.delete(state.main);
	say(run.ctx, `Agent rails: imported ${source} as ${slug}'s config (${state.path}).`);
}

async function draftStatus(run: Run, main: string): Promise<string> {
	const path = await draftPath(run.pi, main);
	const draft = await readDraft(run.pi, main).catch((error: Error) => error);
	if (draft instanceof Error) return `draft: ${draft.message}`;
	if (draft === null) return "draft: none";
	const sections = SETUP_SECTIONS.filter(name => draft.sections[name] !== undefined);
	return `draft: ${path}; sections: ${sections.join(", ") || "none"}; missing: ${draftGaps(draft).join(", ") || "nothing"}`;
}

async function status(run: Run): Promise<void> {
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!("main" in state)) return say(run.ctx, `Agent rails status: ${state.kind}: ${state.reason}`);
	const lines = [
		`Agent rails status: config ${state.kind} at ${state.path}`,
		...(state.kind === "invalid" ? state.problems.map(problem => `  ${problem}`) : []),
		`onboarding in this session: ${run.deps.session(run.ctx).onboarding.has(state.main) ? "in progress" : "not started"}`,
		await draftStatus(run, state.main),
	];
	say(run.ctx, lines.join("\n"));
}

async function subcommand(run: Run, args: string): Promise<void> {
	const [word = "", ...rest] = args.trim().split(/\s+/);
	const file = rest.join(" ");
	if (!isSubcommand(word)) {
		return say(run.ctx, `Agent rails: usage: /agentrails <${Object.keys(SUBCOMMANDS).join("|")}>`, "error");
	}
	const handlers = {
		onboard: () => onboard(run), configure: () => configure(run), export: () => exportConfig(run, file),
		import: () => importConfig(run, file), status: () => status(run),
	} satisfies Record<Subcommand, () => Promise<void>>;
	try { await handlers[word](); }
	catch (error) { say(run.ctx, `Agent rails: /agentrails ${word} failed: ${error instanceof Error ? error.message : String(error)}`, "error"); }
}

const hasRead = (reads: Set<string>, skill: string) => [...reads].some(url => url === `skill://${skill}` || url.startsWith(`skill://${skill}/`));
const WRITE_REFUSED: RailCode = "agentrails-config-write";
const refused = (text: string) => `Agent rails (${WRITE_REFUSED}): ${text}`;

/** config with one setup section replaced; writing commands keeps gates.audit equal to whether commands.audit exists. */
export function withSection(config: AgentRailsConfig, section: SetupSection, value: EngineSection): AgentRailsConfig {
	switch (section) {
		case "commands": {
			const commands = engineChecked<Commands>(value);
			return { ...config, commands, gates: { ...config.gates, audit: commands.audit !== undefined } };
		}
		case "houseStyle": return { ...config, houseStyle: engineChecked<{ version: number }>(value) };
		default: return { ...config, [section]: value };
	}
}

async function liveWrite(run: Run, state: Extract<ConfigState, { kind: "ok" }>, params: ToolParams, value: EngineSection): Promise<string> {
	if (!run.ctx.hasUI) return refused(`${state.config.repo.slug} is onboarded; rewriting ${params.section} needs the owner's confirmation in an interactive omp session.`);
	const preview = JSON.stringify(value, null, 2);
	const allowed = await run.ctx.ui.confirm(`Agent rails: let the agent rewrite ${params.section} in ${state.config.repo.slug}'s config?`,
		preview.length > 2000 ? `${preview.slice(0, 2000)}…` : preview);
	if (!allowed) return refused(`the owner declined the ${params.section} rewrite; the config is unchanged.`);
	const written = await writeConfig(run.pi, run.deps.check, state.main, withSection(state.config, params.section, value));
	return written.ok ? `Agent rails: ${params.section} written to ${state.path}.` : refused(`the config with this ${params.section} is refused:\n${written.problems.join("\n")}`);
}

// Main checkouts whose last setup section was recorded this turn: the Q&A form opens when the turn ends.
type QaDue = Set<string>;

async function draftWrite(run: Run, state: Located, params: ToolParams, value: EngineSection, due: QaDue): Promise<string> {
	if (!run.deps.session(run.ctx).onboarding.has(state.main)) {
		return refused("no onboarding is in progress for this repository in this session; ask the owner to run /agentrails onboard.");
	}
	const skill = SECTION_SKILL[params.section];
	const draft = await readDraft(run.pi, state.main) ?? emptyDraft();
	draft.sections[params.section] = value;
	draft.skills[skill] = { version: await skillVersion(join(run.deps.skillsDir, skill)), ranAt: new Date().toISOString(), scope: params.scope };
	await writeDraft(run.pi, state.main, draft);
	const gaps = draftGaps(draft);
	if (gaps.length) return `Agent rails: ${params.section} recorded in the onboarding draft. Still missing: ${gaps.join(", ")}.`;
	due.add(state.main);
	return "Agent rails: every setup section is recorded. End your turn: the owner's Q&A form opens when it ends.";
}

async function recordSection(run: Run, params: ToolParams, due: QaDue): Promise<string> {
	if (run.ctx.agent.kind !== "main") return refused("only the main agent records config sections.");
	const skill = SECTION_SKILL[params.section];
	if (!hasRead(run.deps.session(run.ctx).reads, skill)) return refused(`read skill://${skill} in this session before recording ${params.section}.`);
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!("main" in state)) return refused(`this directory has no configurable repository (${state.kind}): ${state.reason}`);
	const value: EngineSection = JSON.parse(JSON.stringify(params.value));
	const verdict = await checkSection(run.pi, run.deps.check, state.main, params.section, value);
	if (!verdict.ok) return refused(`the ${params.section} value is refused:\n${verdict.problems.join("\n")}`);
	return state.kind === "ok" ? liveWrite(run, state, params, value) : draftWrite(run, state, params, value, due);
}

// The Q&A the last recorded section made due, once the agent's turn ends, as /agentrails onboard would show it.
async function dueQa(run: Run, due: QaDue): Promise<void> {
	if (!due.size || run.ctx.agent.kind !== "main" || !run.ctx.hasUI) return;
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (!("main" in state) || !due.delete(state.main) || state.kind === "ok") return;
	await subcommand(run, "configure");
}

/** Registers /agentrails, the agentrails_config tool and the owner's $approve/$revoke config lines. */
export function registerOwnerSurface(pi: AgentRailsApi, deps: AgentRailsDeps): void {
	registerAgentRails(pi, deps);
	registerOwnerApprovals(pi, deps);
}

/** Registers /agentrails and the agentrails_config tool. */
export function registerAgentRails(pi: AgentRailsApi, deps: AgentRailsDeps): void {
	const due: QaDue = new Set();
	pi.registerCommand("agentrails", {
		description: "Agent rails: onboard, configure, export, import or status for this repository's .agentrails/config.json",
		getArgumentCompletions: prefix => Object.entries(SUBCOMMANDS)
			.filter(([name]) => name.startsWith(prefix.trim()))
			.map(([name, description]) => ({ value: name, label: name, description })),
		handler: (args, ctx) => subcommand({ pi, deps, ctx }, args),
	});
	pi.registerTool({
		name: "agentrails_config",
		label: "Agent rails config",
		description: "Record one setup section of this repository's agent-rails config while the owner onboards it: commands, " +
			"checkers, structure and houseStyle after reading and running skill://setup-repo-proofs; tests after skill://test-guidance. " +
			"Pass the whole section value and the scope the skill run covered. On an onboarded repository the owner must confirm the rewrite.",
		parameters: toolParams,
		approval: "write",
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			const text = await recordSection({ pi, deps, ctx }, toolParams.parse(params), due);
			return { ...reply(text), details: text.startsWith(refused("")) ? { code: WRITE_REFUSED } : {} };
		},
	});
	pi.on("agent_end", (_event, ctx) => dueQa({ pi, deps, ctx }, due));
}
