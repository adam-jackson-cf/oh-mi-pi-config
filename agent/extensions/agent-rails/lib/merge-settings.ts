import { z, type ExtensionUIContext, type HtmlFormData } from "@oh-my-pi/pi-coding-agent";
import { chosen, code, escape, form, multiSelect, select, table, textInput, type Prior } from "./form-html.ts";
import { LANDING_MODES, type AfterMerge, type LandingMode, type MergePolicy } from "./repo-config.ts";

export type MergeUi = Pick<ExtensionUIContext, "formDialog">;
export type MergeSettings = { mergePolicies: MergePolicy[]; landing: { mode: LandingMode }; afterMerge?: AfterMerge };
export type MergeEnv = { slug: string; branch: string; current: MergeSettings; problems: string[] };

const METHODS = ["rebase", "merge"] as const;
const argvList = z.array(z.string().trim().min(1)).min(1);
function intro(env: MergeEnv): string[] {
	const policies = env.current.mergePolicies;
	const after = env.current.afterMerge;
	return [
		`<p><strong>Merge settings for ${escape(env.slug)}</strong>. A pull request without a matching policy merges by rebase. ` +
		"A matching policy sets the merge method. Use policies for sync and bot branches. " +
		"Selected means kept.</p>",
		policies.length
			? table(["Policy", "Base", "Head prefix", "Method"], policies.map((policy, index) => [
				String(index + 1), code(policy.base), policy.headPrefix ? code(policy.headPrefix) : "every head", policy.method,
			]))
			: "<p>No merge policies yet.</p>",
		"<p><strong>After-merge command</strong>: a command the merging agent must run after each merge, as a JSON argv array such as " +
		`${code('["make", "sync"]')}, optionally only for merges touching the globs given, such as ${code('["src/**"]')}. ` +
		`${after ? `Now: ${code(JSON.stringify(after.argv))}${after.paths ? ` for ${code(JSON.stringify(after.paths))}` : ""}.` : "Now: none."} Clear it for none.</p>`,
	];
}

function controls(env: MergeEnv, prior: Prior): string[] {
	const policies = env.current.mergePolicies;
	const after = env.current.afterMerge;
	const indices = policies.map((_, index) => String(index));
	return [
		select(prior, "landing_mode", "PR landing mode", [["local", "Local (this session)"], ["remote", "Remote (NUC pr-lander)"]], env.current.landing.mode),
		...(policies.length ? [multiSelect(prior, "keep", "Policies to keep", indices.map(index => [index, `Policy ${Number(index) + 1}`]), indices)] : []),
		select(prior, "add", "Add a policy", [["no", "No"], ["yes", "Yes, as below"]], "no"),
		textInput(prior, "base", "New policy: base branch", env.branch, env.branch),
		textInput(prior, "head_prefix", "New policy: head branch prefix (blank: every head)", "", "e.g. agent/release-"),
		select(prior, "method", "New policy: merge method", METHODS.map(method => [method, method === "rebase" ? "Rebase" : "Merge commit"]), "rebase"),
		textInput(prior, "after_argv", "After-merge command (JSON argv)", after ? JSON.stringify(after.argv) : "", 'e.g. ["make", "sync"]'),
		textInput(prior, "after_paths", "After-merge: only for globs (JSON)", after?.paths ? JSON.stringify(after.paths) : "", 'e.g. ["src/**"]'),
	];
}

const formFields = z.object({
	landing_mode: z.enum(LANDING_MODES),
	add: z.enum(["no", "yes"]),
	base: z.string().trim(),
	head_prefix: z.string().trim(),
	method: z.enum(METHODS),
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

function addedPolicy(fields: FormFields): MergePolicy | undefined {
	if (fields.add === "no") return undefined;
	return { base: fields.base, headPrefix: fields.head_prefix, method: fields.method };
}

function readForm(data: HtmlFormData, env: MergeEnv): { settings: MergeSettings } | { problems: string[] } {
	const parsed = formFields.safeParse(data);
	if (!parsed.success) return { problems: parsed.error.issues.map(issue => `${issue.path.join(".")}: ${issue.message}`) };
	const fields = parsed.data;
	const after = afterMergeAnswer(fields.after_argv, fields.after_paths);
	const problems = [...(fields.add === "yes" && !fields.base ? ["New policy: type the base branch, or choose No under Add a policy"] : []), ...after.problems];
	if (problems.length) return { problems };
	const kept = new Set(chosen(data["keep"]));
	const added = addedPolicy(fields);
	const mergePolicies = [...env.current.mergePolicies.filter((_, index) => kept.has(String(index))), ...(added ? [added] : [])];
	const settings = { mergePolicies, landing: { mode: fields.landing_mode } };
	return { settings: after.afterMerge ? { ...settings, afterMerge: after.afterMerge } : settings };
}

export async function runMergeSettings(ui: MergeUi, env: MergeEnv): Promise<MergeSettings | undefined> {
	let problems = env.problems;
	let prior: Prior;
	for (;;) {
		const submitted = await ui.formDialog?.(form(intro(env), problems, controls(env, prior)));
		if (submitted === undefined) return undefined;
		prior = submitted.data;
		const read = readForm(submitted.data, env);
		if ("problems" in read) {
			problems = read.problems;
			continue;
		}
		return read.settings;
	}
}
