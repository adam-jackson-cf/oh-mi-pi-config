import { resolve } from "node:path";
import { z, type ExtensionUIContext } from "@oh-my-pi/pi-coding-agent";
import { runConfigCheck, writeConfig, type ConfigCheck } from "./config-writer.ts";
import type { ExecApi } from "./git-paths.ts";
import { judgmentGroups, loggedByQuestion, runJudgmentWalk, type Logged } from "./judgment-settings.ts";
import { runMergeSettings, type MergeEnv, type MergeSettings } from "./merge-settings.ts";
import { SUBPROCESS_TIMEOUT_MS } from "./rails-runtime.ts";
import { resolveConfig, type AgentRailsConfig } from "./repo-config.ts";

export type SettingsRun = {
	pi: ExecApi;
	deps: { check: ConfigCheck; review: ConfigCheck; engineDir: string };
	ctx: { cwd: string; hasUI: boolean; ui: Pick<ExtensionUIContext, "confirm" | "notify" | "formDialog"> };
};
type Valid = { main: string; path: string; config: AgentRailsConfig };

const questionsList = z.object({ questions: z.array(z.object({ key: z.string(), mode: z.enum(["enforced", "shadow"]), shadowable: z.boolean() })) });
const say = (run: SettingsRun, text: string, level: "info" | "error" = "info") => run.ctx.ui.notify(text, level);

async function validConfig(run: SettingsRun, sub: string): Promise<Valid | undefined> {
	if (!run.ctx.hasUI || !run.ctx.ui.formDialog) {
		say(run, `Agent rails: run /agentrails ${sub} in omp's interactive terminal UI.`, "error");
		return undefined;
	}
	const state = await resolveConfig(run.pi, run.deps.engineDir, run.ctx.cwd);
	if (state.kind === "ok") return { main: state.main, path: state.path, config: state.config };
	say(run, `Agent rails: /agentrails ${sub} changes a valid config, and this repository's is ${state.kind}; run /agentrails onboard or configure first.`, "error");
	return undefined;
}

function withMerge(config: AgentRailsConfig, settings: MergeSettings): AgentRailsConfig {
	const { afterMerge: _previous, ...rest } = config;
	return settings.afterMerge ? { ...rest, mergePolicies: settings.mergePolicies, afterMerge: settings.afterMerge } : { ...rest, mergePolicies: settings.mergePolicies };
}

export async function merging(run: SettingsRun): Promise<void> {
	const valid = await validConfig(run, "merging");
	if (valid === undefined) return;
	const { config } = valid;
	const current: MergeSettings = config.afterMerge ? { mergePolicies: config.mergePolicies, afterMerge: config.afterMerge } : { mergePolicies: config.mergePolicies };
	let env: MergeEnv = { slug: config.repo.slug, branch: config.repo.defaultBranch, current, problems: [] };
	for (;;) {
		const settings = await runMergeSettings(run.ctx.ui, env);
		if (settings === undefined) return say(run, "Agent rails: merging cancelled; nothing was written.");
		const written = await writeConfig(run.pi, run.deps.check, valid.main, withMerge(config, settings));
		if (written.ok) return say(run, `Agent rails: ${config.repo.slug} merge settings updated (${valid.path}): ${settings.mergePolicies.length} policies, ${settings.afterMerge ? "an" : "no"} after-merge command.`);
		env = { ...env, current: settings, problems: written.problems };
	}
}

async function logged(run: SettingsRun, main: string): Promise<Map<string, Logged> | undefined> {
	const [command, ...prefix] = run.deps.review.argv;
	if (!command) return undefined;
	const result = await run.pi.exec(command, [...prefix, "report"], { cwd: main, timeout: SUBPROCESS_TIMEOUT_MS });
	if (result.code !== 0 || result.killed) return undefined;
	try { return loggedByQuestion(result.stdout); } catch { return undefined; }
}

export async function judgments(run: SettingsRun): Promise<void> {
	const valid = await validConfig(run, "judgments");
	if (valid === undefined) return;
	const listed = await runConfigCheck(run.pi, run.deps.check, valid.main, ["--list-questions"]);
	if ("failure" in listed) return say(run, `Agent rails: ${listed.failure}`, "error");
	const offered = questionsList.parse(JSON.parse(listed.line)).questions;
	const groups = await judgmentGroups(resolve(run.deps.engineDir, "..", "judgments"), offered, await logged(run, valid.main));
	const chosen = await runJudgmentWalk(run.ctx.ui, groups, valid.config.judgments);
	if (chosen === undefined) return say(run, "Agent rails: judgments cancelled; nothing was written.");
	const written = await writeConfig(run.pi, run.deps.check, valid.main, { ...valid.config, judgments: chosen });
	if (!written.ok) return say(run, `Agent rails: the judgment settings were refused; nothing was written:\n${written.problems.join("\n")}`, "error");
	const changed = Object.keys(chosen).length;
	say(run, `Agent rails: ${valid.config.repo.slug} judgment settings updated (${valid.path}): ${changed ? `${changed} question(s) differ from their shipped setting` : "every question runs as shipped"}.`);
}
