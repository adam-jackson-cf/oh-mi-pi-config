import { z, type ExtensionUIContext, type HtmlFormData } from "@oh-my-pi/pi-coding-agent";
import { chosen, code, escape, form, list, multiSelect, select, textInput, type Prior } from "./form-html.ts";
import { QUESTIONNAIRE_VERSION, type Autonomy, type Ci, type Gates } from "./repo-config.ts";

export { QUESTIONNAIRE_VERSION };

export type QaUi = Pick<ExtensionUIContext, "select" | "formDialog">;
/** The sections the Q&A writes. */
export type QaSections = { autonomy: Autonomy; ci: Ci; gates: Omit<Gates, "audit"> };
export type RuleOption = { id: string; summary: string };
export type ExcludedRule = { id: string; reason: string };
/** A CI context seen on the default branch: a GitHub check run or a commit status. */
export type CiContext = { name: string; source: "check-run" | "status" };
/** What the Q&A reads besides the owner. */
export type QaEnv = {
	branch: string; contexts: CiContext[];
	rules: RuleOption[]; notApplicable: ExcludedRule[];
	/** The answers to prefill: the config's, or the last answers the engine refused. */
	current: QaSections | undefined;
	/** Why the engine refused the last answers; the form lists them first. */
	problems: string[];
};

const PRESET_KEYS = ["full", "pr", "ask"] as const;
type Preset = typeof PRESET_KEYS[number];
const PRESETS = {
	full: { autonomy: { branch: "allowed", pr: "allowed", merge: "allowed" }, name: "Full", detail: "agents push branches, open PRs and merge once every gate passes" },
	pr: { autonomy: { branch: "allowed", pr: "allowed", merge: "ask" }, name: "PRs, you merge", detail: "agents push branches and open PRs; you approve each merge" },
	ask: { autonomy: { branch: "ask", pr: "ask", merge: "ask" }, name: "Ask first", detail: "agents ask you before every push, PR and merge" },
} satisfies Record<Preset, { autonomy: Autonomy; name: string; detail: string }>;
const RUNNER_KEYS = ["github-actions", "ci-gate", "none"] as const;
type Runner = typeof RUNNER_KEYS[number];
const RUNNERS = {
	"github-actions": { name: "GitHub Actions", detail: "a workflow job's check run" },
	"ci-gate": { name: "ci-gate", detail: "the NUC runner, which runs the gate .devcontainer/devcontainer.json declares and posts a commit status" },
	none: { name: "None", detail: "merges do not wait for CI" },
} satisfies Record<Runner, { name: string; detail: string }>;
const GATE_KEYS = ["commitChecks", "pathCheck", "localReview"] as const satisfies readonly (keyof Omit<Gates, "audit" | "rules">)[];
const GATES = {
	commitChecks: { name: "Commit checks", detail: "run the harness checks over the staged diff before each commit" },
	pathCheck: { name: "Path check", detail: "check new and moved paths against the structure rules after edits and before handoff" },
	localReview: { name: "Local code review", detail: "GPT-6.1 Sol reviews the exact PR head before merge" },
} satisfies Record<typeof GATE_KEYS[number], { name: string; detail: string }>;
const DONE = "done";

const meaning = (name: string, detail: string) => `<strong>${escape(name)}</strong>: ${escape(detail)}`;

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

function autonomyChoices(env: QaEnv): { value: Preset | "current"; name: string; detail: string }[] {
	const current = env.current?.autonomy;
	const entries: { value: Preset | "current"; name: string; detail: string }[] = PRESET_KEYS.map(preset => ({ value: preset, ...PRESETS[preset] }));
	if (presetOf(current) === "current" && current) entries.push({ value: "current", name: "Current mix", detail: `keep branch ${current.branch}, PR ${current.pr}, merge ${current.merge}` });
	return entries;
}

const familyOf = (id: string) => id.includes(".") ? `${id.split(".")[0]}.*` : `${id.replace(/\d+$/, "")}*`;

function excludedFamilies(excluded: ExcludedRule[]): string[] {
	const groups = new Map<string, string[]>();
	for (const rule of excluded) groups.set(rule.reason, [...groups.get(rule.reason) ?? [], rule.id]);
	return [...groups].map(([reason, ids]) => {
		const names = ids.length > 1 ? [...new Set(ids.map(familyOf))] : ids;
		return `${names.map(name => code(name)).join(", ")}: ${escape(reason)}`;
	});
}

function intro(env: QaEnv): string[] {
	const seen = env.contexts.length
		? `CI statuses seen on ${code(env.branch)}: ${env.contexts.map(context => `${code(context.name)} (${context.source === "status" ? "commit status" : "check run"})`).join(", ")}.`
		: `No CI status was seen on ${code(env.branch)}.`;
	return [
		"<p>Every answer is preset to the recommended value. Change what does not fit this repository, then submit to write " +
		"<code>.agentrails/config.json</code>; Cancel writes nothing. In a list, selected means on.</p>",
		"<p><strong>Agent autonomy</strong>: how far agents go without asking you. A push to the default branch is always refused.</p>",
		list(autonomyChoices(env).map(entry => meaning(entry.name, entry.detail))),
		`<p><strong>Required CI</strong>: the status that must be green on a pull request's latest commit before it merges. ${seen}</p>`,
		list(RUNNER_KEYS.map(runner => meaning(RUNNERS[runner].name, RUNNERS[runner].detail))),
		"<p><strong>Gates</strong>: checks the rails run themselves. Keep these on unless one cannot run in this repository.</p>",
		list(GATE_KEYS.map(key => meaning(GATES[key].name, GATES[key].detail))),
		`<p><strong>Code-check rules</strong>: the harness's code checks for this repository's language packs. Review after submit lists each of the ${env.rules.length} to switch on or off. ` +
		`${env.notApplicable.length} more apply to no language pack here and are not asked:</p>`,
		list(excludedFamilies(env.notApplicable)),
		"<p>Merge policies and the after-merge command: <code>/agentrails merging</code>. Judgment questions: <code>/agentrails judgments</code>.</p>",
	];
}

function controls(env: QaEnv, prior: Prior): string[] {
	const chosenCi = defaultCi(env);
	const ci = env.current?.ci;
	const budget = ci?.enabled ? ci.budgetSeconds : undefined;
	const gates = env.current?.gates;
	const off = Object.entries(gates?.rules ?? {}).filter(([, on]) => !on).length;
	return [
		select(prior, "autonomy", "Agent autonomy", autonomyChoices(env).map(entry => [entry.value, entry.name]), presetOf(env.current?.autonomy)),
		select(prior, "ci_runner", "Required CI: runner", RUNNER_KEYS.map(runner => [runner, RUNNERS[runner].name]), chosenCi.runner),
		textInput(prior, "ci_context", "Required CI: exact status name", chosenCi.context, "e.g. nuc-ci"),
		textInput(prior, "ci_budget_seconds", "CI wall-clock budget in seconds (optional)", String(budget ?? ""), "e.g. 300"),
		multiSelect(prior, "gates", "Gates (selected = on)", GATE_KEYS.map(key => [key, GATES[key].name]), GATE_KEYS.filter(key => gates === undefined || gates[key])),
		select(prior, "review_rules", `Code-check rules (${off} of ${env.rules.length} off)`, [["keep", "Keep as they are"], ["review", "Review after submit"]], "keep"),
	];
}

/** The Q&A form as HTML: each field holds what the owner last submitted, else the current or recommended answer. */
function formHtml(env: QaEnv, problems: string[], prior: Prior): string {
	return form(intro(env), problems, controls(env, prior));
}

const formFields = z.object({
	autonomy: z.enum([...PRESET_KEYS, "current"]),
	ci_runner: z.enum(RUNNER_KEYS),
	ci_context: z.string().trim(),
	ci_budget_seconds: z.string().trim().optional(),
	review_rules: z.enum(["keep", "review"]),
});
type FormAnswers = { sections: QaSections; reviewRules: boolean };

type FormFields = z.infer<typeof formFields>;

function readCi(fields: FormFields): Ci | { problem: string } {
	if (fields.ci_runner === "none") return { enabled: false };
	if (!fields.ci_context) return { problem: "Required CI: type the status name, or choose None" };
	const ci: Extract<Ci, { enabled: true }> = { enabled: true, runner: fields.ci_runner, requiredContext: fields.ci_context };
	if (fields.ci_budget_seconds) {
		const budget = Number(fields.ci_budget_seconds);
		if (!Number.isFinite(budget) || budget <= 0) return { problem: "CI wall-clock budget: enter a positive number of seconds, or leave it blank" };
		ci.budgetSeconds = budget;
	}
	return ci;
}

function answeredSections(autonomy: Autonomy, ci: Ci, data: HtmlFormData, env: QaEnv): QaSections {
	const on = new Set(chosen(data["gates"]));
	return {
		autonomy, ci,
		gates: {
			commitChecks: on.has("commitChecks"), pathCheck: on.has("pathCheck"), localReview: on.has("localReview"),
			rules: env.current?.gates.rules ?? {},
		},
	};
}

/** The form's answers, or the problems that send it back to the owner. */
function readForm(data: HtmlFormData, env: QaEnv): FormAnswers | { problems: string[] } {
	const parsed = formFields.safeParse(data);
	if (!parsed.success) return { problems: parsed.error.issues.map(issue => `${issue.path.join(".")}: ${issue.message}`) };
	const fields = parsed.data;
	const autonomy = fields.autonomy === "current" ? env.current?.autonomy : PRESETS[fields.autonomy].autonomy;
	const ci = readCi(fields);
	if (!autonomy) return { problems: ["Agent autonomy: choose one of the listed options"] };
	if ("problem" in ci) return { problems: [ci.problem] };
	return { sections: answeredSections(autonomy, ci, data, env), reviewRules: fields.review_rules === "review" };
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

/** Runs the Q&A; undefined when the owner cancels, so nothing is written. A host without forms reads as a cancel, so callers check first. */
export async function runQuestionnaire(ui: QaUi, env: QaEnv): Promise<QaSections | undefined> {
	const answers = await submittedForm(html => ui.formDialog?.(html) ?? Promise.resolve(undefined), env);
	if (answers === undefined) return undefined;
	if (!answers.reviewRules) return answers.sections;
	const rules = await rulesLoop(ui, env.rules, answers.sections.gates.rules);
	return rules && { ...answers.sections, gates: { ...answers.sections.gates, rules } };
}
