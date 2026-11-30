// The onboarding Q&A: one form, every answer preset to its recommended value with a short
// explanation and an example, then only the loops the owner ticks (code-check rules, judgment
// modes, new merge policies). /agentrails onboard and /agentrails configure run it through omp's
// form dialog; a host that cannot draw a form cannot run it. The Q&A never offers
// in-scope/ask_first or dependency-severity/impact (the engine lists neither), and gates.audit is
// not asked: it is true exactly when commands.audit exists.
import { z, type ExtensionUIContext, type HtmlFormData } from "@oh-my-pi/pi-coding-agent";
import type { NeededApproval } from "./config-writer.ts";
import {
	QUESTIONNAIRE_VERSION, type AfterMerge, type Autonomy, type Ci, type Gates, type JudgmentOverride, type MergePolicy,
} from "./repo-config.ts";

export { QUESTIONNAIRE_VERSION };

export type QaUi = Pick<ExtensionUIContext, "select" | "confirm" | "input" | "formDialog">;
/** The sections the Q&A writes. */
export type QaSections = {
	autonomy: Autonomy; ci: Ci; gates: Omit<Gates, "audit">; judgments: Record<string, JudgmentOverride>;
	mergePolicies: MergePolicy[]; afterMerge?: AfterMerge;
};
export type RuleOption = { id: string; summary: string };
export type OfferedQuestion = { key: string; mode: "enforced" | "shadow"; shadowable: boolean };
/** A CI context seen on the default branch: a GitHub check run or a commit status. */
export type CiContext = { name: string; source: "check-run" | "status" };
/** A merge policy the Q&A offers ticked, with why it fits this repository. */
export type ProposedPolicy = { policy: MergePolicy; why: string };
/** What the Q&A reads besides the owner. */
export type QaEnv = {
	branch: string; rules: RuleOption[]; questions: OfferedQuestion[]; contexts: CiContext[];
	/** The answers to prefill: the config's, or the last answers the engine refused. */
	current: QaSections | undefined;
	proposedPolicies: ProposedPolicy[];
	/** The approvals the config still lacks; the form asks the owner to tick each. */
	pending: NeededApproval[];
	/** Why the engine refused the last answers; the form lists them first. */
	problems: string[];
};
export type QaResult = { sections: QaSections; approved: NeededApproval[] };

const PRESET_KEYS = ["full", "pr", "ask"] as const;
type Preset = typeof PRESET_KEYS[number];
// The dialog folds each control to pills cut at 20 characters, so each control gets a short name and
// its fieldset lists what each name means.
const PRESETS = {
	full: { autonomy: { branch: "allowed", pr: "allowed", merge: "allowed" }, name: "Full", detail: "agents push branches, open PRs and merge once every gate passes" },
	pr: { autonomy: { branch: "allowed", pr: "allowed", merge: "ask" }, name: "PRs, you merge", detail: "agents push branches and open PRs; you approve each merge" },
	ask: { autonomy: { branch: "ask", pr: "ask", merge: "ask" }, name: "Ask first", detail: "agents ask you before every push, PR and merge" },
} satisfies Record<Preset, { autonomy: Autonomy; name: string; detail: string }>;
const RUNNER_KEYS = ["github-actions", "ci-gate", "none"] as const;
type Runner = typeof RUNNER_KEYS[number];
const RUNNERS = {
	"github-actions": { name: "GitHub Actions", detail: "a workflow job's check run" },
	"ci-gate": { name: "ci-gate", detail: "the NUC runner, which runs commands.ci and posts a commit status" },
	none: { name: "None", detail: "merges do not wait for CI" },
} satisfies Record<Runner, { name: string; detail: string }>;
const GATE_KEYS = ["commitChecks", "pathCheck", "prove", "structureReview"] as const satisfies readonly (keyof Omit<Gates, "audit" | "rules">)[];
const GATES = {
	commitChecks: { name: "Commit checks", detail: "run the repository's commit command and the harness checks before each commit" },
	pathCheck: { name: "Path check", detail: "check new and moved paths against the structure rules after edits and before handoff" },
	prove: { name: "Proof", detail: "a merge that needs proof first passes prove(), the outcome tests for the changed behaviour" },
	structureReview: { name: "Structure review", detail: "a merge that needs proof also passes structure_review()" },
} satisfies Record<typeof GATE_KEYS[number], { name: string; detail: string }>;
const RECOMMENDED = " (recommended)";
const DONE = "done";
const METHODS = ["rebase", "merge"] as const;
const argvList = z.array(z.string().trim().min(1)).min(1);

// A re-shown form keeps what the owner submitted (prior); a first form shows each fallback.
type Prior = HtmlFormData | undefined;
const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const code = (text: string) => `<code>${escape(text)}</code>`;
function select(prior: Prior, name: string, label: string, options: [value: string, label: string][], fallback: string): string {
	const chosen = prior ? prior[name] : fallback;
	const rendered = options.map(([value, text]) => `<option value="${escape(value)}"${value === chosen ? " selected" : ""}>${escape(text)}</option>`);
	return `<label>${escape(label)} <select name="${name}">${rendered.join("")}</select></label>`;
}
function checkbox(prior: Prior, name: string, label: string, fallback: boolean): string {
	const checked = prior ? prior[name] === "yes" : fallback;
	return `<label><input type="checkbox" name="${name}" value="yes"${checked ? " checked" : ""}> ${label}</label>`;
}
function textInput(prior: Prior, name: string, label: string, fallback: string, placeholder: string): string {
	const value = prior ? String(prior[name] ?? "") : fallback;
	return `<label>${escape(label)} <input type="text" name="${name}" value="${escape(value)}" placeholder="${escape(placeholder)}"></label>`;
}
const fieldset = (legend: string, ...body: string[]) => [`<fieldset><legend>${escape(legend)}</legend>`, ...body, "</fieldset>"].join("\n");
/** What each short control name means, as a list; `name` and `detail` are HTML. */
const meanings = (entries: { name: string; detail: string }[]) =>
	`<ul>${entries.map(entry => `<li><strong>${entry.name}</strong>: ${entry.detail}</li>`).join("")}</ul>`;
const policyText = (policy: MergePolicy) =>
	`base ${policy.base}, head prefix "${policy.headPrefix}", ${policy.method}, ${policy.proof ? "with proof" : "no proof"}`;

function presetOf(autonomy: Autonomy | undefined): Preset | "current" {
	if (autonomy === undefined) return "full";
	return PRESET_KEYS.find(preset => JSON.stringify(PRESETS[preset].autonomy) === JSON.stringify(autonomy)) ?? "current";
}

type CiChoice = { runner: Runner; context: string };

function defaultCi(env: QaEnv): CiChoice {
	const ci = env.current?.ci;
	if (ci !== undefined) return ci.enabled ? { runner: ci.runner, context: ci.requiredContext } : { runner: "none", context: "" };
	const first = env.contexts[0];
	if (first === undefined) return { runner: "none", context: "" };
	return { runner: first.source === "status" ? "ci-gate" : "github-actions", context: first.name };
}

/** The merge policies the form lists: the current ones, then each proposal not already among them. */
function offeredPolicies(env: QaEnv): { policy: MergePolicy; name: string; detail: string }[] {
	const current = env.current?.mergePolicies ?? [];
	const kept = current.map((policy, index) => ({ policy, name: `Keep policy ${index + 1}`, detail: escape(policyText(policy)) }));
	const proposed = env.proposedPolicies
		.filter(entry => !current.some(policy => JSON.stringify(policy) === JSON.stringify(entry.policy)))
		.map((entry, index) => ({ policy: entry.policy, name: `Add policy ${kept.length + index + 1}`, detail: `${escape(policyText(entry.policy))} (${escape(entry.why)})` }));
	return [...kept, ...proposed];
}

function autonomyFieldset(env: QaEnv, prior: Prior): string {
	const current = env.current?.autonomy;
	const chosen = presetOf(current);
	const entries: { value: Preset | "current"; name: string; detail: string }[] =
		PRESET_KEYS.map(preset => ({ value: preset, name: PRESETS[preset].name, detail: PRESETS[preset].detail + (preset === "full" ? RECOMMENDED : "") }));
	if (chosen === "current" && current) entries.push({ value: "current", name: "Current mix", detail: `keep branch ${current.branch}, PR ${current.pr}, merge ${current.merge}` });
	return fieldset("Agent autonomy",
		"<p>How far agents go without asking you. A push to the default branch is always refused, and every merge still waits for the CI and proof gates below. " +
		"Example: with full autonomy an agent fixes a bug on <code>agent/fix-login</code>, opens the PR and merges it once CI is green.</p>",
		meanings(entries.map(entry => ({ name: escape(entry.name), detail: escape(entry.detail) }))),
		select(prior, "autonomy", "Autonomy", entries.map(entry => [entry.value, entry.name]), chosen));
}

function ciFieldset(env: QaEnv, prior: Prior): string {
	const chosen = defaultCi(env);
	const seen = env.contexts.length
		? `<p>Seen on ${code(env.branch)}: ${env.contexts.map(context => `${code(context.name)} (${context.source === "status" ? "commit status" : "check run"})`).join(", ")}.</p>`
		: `<p>No CI status was seen on ${code(env.branch)}.</p>`;
	const entries = RUNNER_KEYS.map(runner => ({
		name: escape(RUNNERS[runner].name), detail: escape(RUNNERS[runner].detail + (runner === chosen.runner && env.current === undefined ? RECOMMENDED : "")),
	}));
	return fieldset("Required CI status",
		"<p>The CI status that must be green on a pull request's latest commit before it merges. Pick the runner that posts it and type its exact name. " +
		"Example: <code>test</code> for a GitHub Actions job named test, or <code>gate</code>, which the NUC ci-gate runner posts.</p>",
		seen,
		meanings(entries),
		select(prior, "ci_runner", "Runner", RUNNER_KEYS.map(runner => [runner, RUNNERS[runner].name]), chosen.runner),
		textInput(prior, "ci_context", "Status name", chosen.context, "gate"));
}

function gatesFieldset(env: QaEnv, prior: Prior): string {
	const gates = env.current?.gates;
	return fieldset("Gates",
		"<p>Checks the rails run themselves. Keep all four on unless one cannot run in this repository. " +
		"Example: with commit checks on, a commit that breaks the linter is refused before it is made.</p>",
		meanings(GATE_KEYS.map(key => ({ name: escape(GATES[key].name), detail: escape(GATES[key].detail) }))),
		...GATE_KEYS.map(key => checkbox(prior, `gate_${key}`, escape(GATES[key].name), gates === undefined || gates[key])));
}

function tuningFieldset(env: QaEnv, prior: Prior): string {
	const off = Object.entries(env.current?.gates.rules ?? {}).filter(([, on]) => !on).map(([id]) => id);
	const overrides = Object.keys(env.current?.judgments ?? {});
	const rules = off.length ? `${off.length} of ${env.rules.length} code-check rules are off: ${off.map(code).join(", ")}` : `all ${env.rules.length} code-check rules are on`;
	const judgments = overrides.length ? `${overrides.length} judgment questions are overridden: ${overrides.map(code).join(", ")}` : "every judgment question follows its shipped mode";
	return fieldset("Code-check rules and judgment questions",
		"<p>The harness's code-check rules and its model-judged questions start at their shipped settings, which most repositories keep. " +
		"Example: switch <code>CODE.no-comments</code> off in a repository whose style requires doc comments.</p>",
		`<p>Now: ${rules}; ${judgments}.</p>`,
		"<p>Tick one to step through it in a dialog after you submit this form.</p>",
		checkbox(prior, "review_rules", "Review rules", false),
		checkbox(prior, "review_judgments", "Review judgments", false));
}

function policiesFieldset(env: QaEnv, prior: Prior): string {
	const offered = offeredPolicies(env);
	return fieldset("Merge policies",
		"<p>A pull request no policy matches merges by rebase, after prove() and structure_review(). A policy changes that for pull requests from one branch prefix into one base. " +
		"Example: base <code>main</code>, prefix <code>dependabot/</code>, rebase, no proof lets Dependabot updates merge once CI is green.</p>",
		...(offered.length ? [meanings(offered), ...offered.map((entry, index) => checkbox(prior, `policy_${index}`, entry.name, true))] : ["<p>No merge policies yet.</p>"]),
		"<p>Tick <strong>Add another</strong> to describe a new policy in a dialog after you submit this form.</p>",
		checkbox(prior, "add_policy", "Add another", false));
}

function afterMergeFieldset(env: QaEnv, prior: Prior): string {
	const after = env.current?.afterMerge;
	return fieldset("After-merge command",
		"<p>A command that must run after each merge, for example to rebuild generated files or deploy. Leave it blank for none. " +
		'Example: <code>["make", "sync"]</code>, only for merges touching <code>["src/**"]</code>.</p>',
		textInput(prior, "after_argv", "Command (JSON argv)", after ? JSON.stringify(after.argv) : "", '["make", "sync"]'),
		textInput(prior, "after_paths", "Only for globs (JSON)", after?.paths ? JSON.stringify(after.paths) : "", '["src/**"]'));
}

function approvalsFieldset(env: QaEnv, prior: Prior): string {
	return fieldset("Approvals",
		"<p>The setup skills recorded values only you can approve, and the config is refused without them. Tick each one to approve it. " +
		"To change a value instead, cancel and ask the agent to rerun the skill that recorded it.</p>",
		meanings(env.pending.map((entry, index) => ({ name: `Approve ${index + 1}`, detail: `${escape(entry.kind)} ${code(entry.target)}: ${escape(entry.detail)}` }))),
		...env.pending.map((_entry, index) => checkbox(prior, `approve_${index}`, `Approve ${index + 1}`, true)));
}

/** The Q&A form as HTML: each field holds what the owner last submitted, else the current or recommended answer. */
function formHtml(env: QaEnv, problems: string[], prior: Prior): string {
	return [
		"<form>",
		"<p>Every answer is preset to the recommended value. Change what does not fit this repository, then submit to write <code>.agentrails/config.json</code>. " +
		"Nothing is written until you submit: click Cancel or quit omp to leave it.</p>",
		...(problems.length ? ["<p><strong>Fix these, then submit again:</strong></p>", `<ul>${problems.map(problem => `<li>${escape(problem)}</li>`).join("")}</ul>`] : []),
		...[autonomyFieldset, ciFieldset, gatesFieldset, tuningFieldset, policiesFieldset, afterMergeFieldset].map(render => render(env, prior)),
		...(env.pending.length ? [approvalsFieldset(env, prior)] : []),
		"</form>",
	].join("\n");
}

// The form's controls, parsed at the dialog boundary; policy_<n> and approve_<n> are read by index.
// An unticked box is absent from the submitted data, so each tick is "yes" or undefined.
const tick = z.literal("yes").optional();
const formFields = z.object({
	autonomy: z.enum([...PRESET_KEYS, "current"]),
	ci_runner: z.enum(RUNNER_KEYS),
	ci_context: z.string().trim(),
	gate_commitChecks: tick, gate_pathCheck: tick, gate_prove: tick, gate_structureReview: tick,
	review_rules: tick, review_judgments: tick, add_policy: tick,
	after_argv: z.string().trim(),
	after_paths: z.string().trim(),
});
type FormFields = z.infer<typeof formFields>;

function parsedList(raw: string): string[] | undefined {
	try {
		const parsed = argvList.safeParse(JSON.parse(raw));
		return parsed.success ? parsed.data : undefined;
	} catch { return undefined; }
}

type AfterMergeAnswer = { afterMerge?: AfterMerge; problems: string[] };

function afterMergeAnswer(argvText: string, pathsText: string): AfterMergeAnswer {
	if (!argvText) return { problems: pathsText ? ["After-merge command: globs need a command; clear them or add the command"] : [] };
	const argv = parsedList(argvText);
	if (argv === undefined) return { problems: ['After-merge command: write a JSON array of non-blank strings, e.g. ["make", "sync"]'] };
	if (!pathsText) return { afterMerge: { argv }, problems: [] };
	const paths = parsedList(pathsText);
	if (paths === undefined) return { problems: ['After-merge command: write the globs as a JSON array, e.g. ["src/**"], or leave them blank'] };
	return { afterMerge: { argv, paths }, problems: [] };
}

type FormAnswers = { sections: QaSections; approved: NeededApproval[]; reviewRules: boolean; reviewJudgments: boolean; addPolicy: boolean };

function formProblems(fields: FormFields, autonomy: Autonomy | undefined, data: HtmlFormData, env: QaEnv): string[] {
	return [
		...(autonomy === undefined ? ["Agent autonomy: choose one of the listed options"] : []),
		...(fields.ci_runner !== "none" && !fields.ci_context ? ["Required CI status: type the status name, or choose no CI requirement"] : []),
		...env.pending.flatMap((entry, index) => data[`approve_${index}`] === "yes" ? [] : [`Approvals: tick ${entry.kind} ${entry.target}, or cancel and change the value it approves`]),
	];
}

function answeredSections(fields: FormFields, autonomy: Autonomy, data: HtmlFormData, env: QaEnv): QaSections {
	return {
		autonomy,
		ci: fields.ci_runner === "none" ? { enabled: false } : { enabled: true, runner: fields.ci_runner, requiredContext: fields.ci_context },
		gates: {
			commitChecks: fields.gate_commitChecks === "yes", pathCheck: fields.gate_pathCheck === "yes",
			prove: fields.gate_prove === "yes", structureReview: fields.gate_structureReview === "yes",
			rules: env.current?.gates.rules ?? {},
		},
		judgments: env.current?.judgments ?? {},
		mergePolicies: offeredPolicies(env).filter((_, index) => data[`policy_${index}`] === "yes").map(entry => entry.policy),
	};
}

/** The form's answers, or the problems that send it back to the owner. */
function readForm(data: HtmlFormData, env: QaEnv): FormAnswers | { problems: string[] } {
	const parsed = formFields.safeParse(data);
	if (!parsed.success) return { problems: parsed.error.issues.map(issue => `${issue.path.join(".")}: ${issue.message}`) };
	const fields = parsed.data;
	const autonomy = fields.autonomy === "current" ? env.current?.autonomy : PRESETS[fields.autonomy].autonomy;
	const after = afterMergeAnswer(fields.after_argv, fields.after_paths);
	const problems = [...formProblems(fields, autonomy, data, env), ...after.problems];
	if (autonomy === undefined || problems.length) return { problems };
	const sections = answeredSections(fields, autonomy, data, env);
	if (after.afterMerge) sections.afterMerge = after.afterMerge;
	return {
		sections, approved: env.pending,
		reviewRules: fields.review_rules === "yes", reviewJudgments: fields.review_judgments === "yes", addPolicy: fields.add_policy === "yes",
	};
}

async function rulesLoop(ui: QaUi, rules: RuleOption[], start: Record<string, boolean>): Promise<Record<string, boolean> | undefined> {
	const off = new Set(Object.entries(start).flatMap(([id, on]) => on ? [] : [id]));
	for (;;) {
		const options = [{ label: DONE, description: `keep ${off.size} rule(s) off` }, ...rules.map(rule => ({
			label: `${rule.id}: ${off.has(rule.id) ? "off" : "on"}`, description: rule.summary,
		}))];
		const picked = await ui.select("Code-check rules: pick one to switch it on or off, or done", options);
		if (picked === undefined) return undefined;
		if (picked === DONE) break;
		const id = picked.replace(/: (?:on|off)$/, "");
		if (off.has(id)) off.delete(id); else off.add(id);
	}
	return Object.fromEntries([...off].toSorted().map(id => [id, false]));
}

function judgmentChoice(question: OfferedQuestion, current: JudgmentOverride | undefined): string {
	if (current === undefined) return `follow global (${question.mode})`;
	if (!current.enabled) return "off";
	return current.mode === "shadow" ? "shadow" : `follow global (${question.mode})`;
}

async function judgmentsLoop(ui: QaUi, questions: OfferedQuestion[], start: Record<string, JudgmentOverride>): Promise<Record<string, JudgmentOverride> | undefined> {
	const chosen: Record<string, JudgmentOverride> = {};
	for (const question of questions) {
		const follow = `follow global (${question.mode})`;
		const options = [follow, ...(question.mode === "enforced" && question.shadowable ? ["shadow"] : []), "off"];
		const initialIndex = Math.max(0, options.indexOf(judgmentChoice(question, start[question.key])));
		const picked = await ui.select(`Judgment question ${question.key}`, options, { initialIndex });
		if (picked === undefined) return undefined;
		if (picked === "shadow") chosen[question.key] = { enabled: true, mode: "shadow" };
		if (picked === "off") chosen[question.key] = { enabled: false };
	}
	return chosen;
}

async function newPolicy(ui: QaUi, branch: string): Promise<MergePolicy | undefined> {
	const base = await ui.input(`New merge policy: base branch (blank for ${branch})`, branch);
	if (base === undefined) return undefined;
	const headPrefix = await ui.input("New merge policy: head branch prefix, e.g. dependabot/ (blank matches every head)");
	if (headPrefix === undefined) return undefined;
	const picked = await ui.select("New merge policy: merge method", [...METHODS]);
	const method = METHODS.find(found => found === picked);
	if (method === undefined) return undefined;
	const proof = await ui.confirm("New merge policy: does this merge need proof?", "Yes runs prove() and structure_review() first, as the gates allow");
	return { base: base.trim() || branch, headPrefix: headPrefix.trim(), method, proof };
}

async function addedPolicies(ui: QaUi, branch: string): Promise<MergePolicy[] | undefined> {
	const added: MergePolicy[] = [];
	do {
		const policy = await newPolicy(ui, branch);
		if (policy === undefined) return undefined;
		added.push(policy);
	} while (await ui.confirm("Add another merge policy?", `${added.length} added`));
	return added;
}

async function submittedForm(formDialog: NonNullable<QaUi["formDialog"]>, env: QaEnv): Promise<FormAnswers | undefined> {
	let problems = env.problems;
	let prior: Prior;
	for (;;) {
		const submitted = await formDialog(formHtml(env, problems, prior));
		if (submitted === undefined) return undefined;
		const read = readForm(submitted.data, env);
		if (!("problems" in read)) return read;
		problems = read.problems;
		prior = submitted.data;
	}
}

/** The dialogs the owner ticked in the form, run in order; undefined when one is cancelled. */
async function followUps(ui: QaUi, env: QaEnv, answers: FormAnswers): Promise<QaSections | undefined> {
	const sections = { ...answers.sections, gates: { ...answers.sections.gates } };
	const rules = answers.reviewRules ? await rulesLoop(ui, env.rules, sections.gates.rules) : sections.gates.rules;
	if (rules === undefined) return undefined;
	sections.gates.rules = rules;
	const judgments = answers.reviewJudgments ? await judgmentsLoop(ui, env.questions, sections.judgments) : sections.judgments;
	if (judgments === undefined) return undefined;
	sections.judgments = judgments;
	const added = answers.addPolicy ? await addedPolicies(ui, env.branch) : [];
	if (added === undefined) return undefined;
	sections.mergePolicies = [...sections.mergePolicies, ...added];
	return sections;
}

/** Runs the Q&A; undefined when the owner cancels, so nothing is written. A host without forms reads as a cancel, so callers check first. */
export async function runQuestionnaire(ui: QaUi, env: QaEnv): Promise<QaResult | undefined> {
	const answers = await submittedForm(html => ui.formDialog?.(html) ?? Promise.resolve(undefined), env);
	if (answers === undefined) return undefined;
	const sections = await followUps(ui, env, answers);
	return sections && { sections, approved: answers.approved };
}
