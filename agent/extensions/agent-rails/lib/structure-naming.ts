import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { z, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { machineName, withStore } from "./decision-store.ts";
import { clip, digest, jsonText, type JudgeRegistry, type JudgeState } from "./judge.ts";
import type { AgentRailsConfig } from "./repo-config.ts";
import { SUBPROCESS_TIMEOUT_MS } from "./rails-runtime.ts";
import { COMMIT_CHECKS_TIMEOUT_MS } from "./trust.ts";

type Target = { repo: string; pr: number; base: string; head: string };
type Review = { root: string; ctx: ExtensionContext; target: Target; flags: string[]; errors: string[]; incomplete: boolean };
type Deps = {
	decide: JudgeRegistry;
	configOf(root: string): Promise<AgentRailsConfig | undefined>;
	storePath: string;
	structureCommand: string[];
	indexCommand: string[];
	judgmentsDir: string;
};

const structureProposers: [string, string[]][] = [
	["kind-candidates", ["technical_kind_grouping"]],
	["name-pairs", ["same_thing"]],
	["consumer-candidates", ["consumer_placement"]],
	["home-folder-candidates", ["home_folder_fits", "home_folder"]],
];
const structureState = z.record(z.string(), z.unknown()).transform((state): JudgeState => JSON.parse(JSON.stringify(state)));
const structureFiles = z.object({ candidates: z.array(z.object({
	path: z.string().min(1), language: z.string(), state: structureState,
})) });
const structurePairs = z.object({ pairs: z.array(z.object({
	id: z.string().min(1), language: z.string(), proposer_score: z.number().min(0).max(1),
	state: z.object({ first: structureState, second: structureState }),
})) });
type StructureCandidate = { item: string; language: string; state: JudgeState; reverse?: JudgeState; proposer?: number };
type StructurePlan = Awaited<ReturnType<JudgeRegistry["structurePlan"]>>;

function report(review: Review, detail: string, blocking: boolean): void {
	review.incomplete = true;
	if (blocking) review.errors.push(detail);
	else review.ctx.ui.notify(`Agent rails: structure-naming (shadow) ${detail}`, "info");
}

const hasEnforcement = (settings: StructurePlan) => settings.some(setting => setting.mode === "enforced");

function recordFinding(review: Review, mode: "enforced" | "shadow", finding: string): void {
	if (mode === "enforced") review.flags.push(finding);
	else review.ctx.ui.notify(`Agent rails: structure-naming ${finding} (shadow, logged for review)`, "info");
}

function cachedFlags(path: string, target: Target, policy: string): string[] | undefined {
	const row = withStore(db => db.query<{ item: string }, [string, string, string]>(
		`SELECT item FROM decisions WHERE repo = ? AND commit_sha = ? AND item_kind = ?
		AND source = 'check' AND judgment = 'structure-naming' AND trigger = 'pr' ORDER BY rowid DESC LIMIT 1`,
	).get(target.repo, target.head, policy), path);
	return row ? z.array(z.string()).parse(JSON.parse(row.item)) : undefined;
}

function saveFlags(path: string, target: Target, policy: string, mode: "enforced" | "shadow", flags: string[]): void {
	// A completion row covers even an empty proposal set. Partial runs never certify a head.
	const id = randomUUID();
	withStore(db => db.run(`INSERT INTO decisions (id, call_id, ts, source, judgment, question, mode, status, outcome,
		repo, commit_sha, pr, trigger, item_kind, item, machine)
		VALUES (?, ?, ?, 'check', 'structure-naming', 'pr-review', ?, 'ok', ?, ?, ?, ?, 'pr', ?, ?, ?)`, [
		id, id, new Date().toISOString(), mode, flags.length ? "flag" : "pass", target.repo, target.head, target.pr,
		policy, JSON.stringify(flags), machineName(),
	]), path);
}

function findingText(target: Target, flags: string[]): string | undefined {
	return flags.length ? `Agent rails: structure-naming findings for ${target.head}: ${flags.join("; ")}. Fix them and push the new head.` : undefined;
}

export function structureNaming(pi: Pick<ExtensionAPI, "exec">, deps: Deps) {
	const running = new Map<string, Promise<string | undefined>>();

	async function mergeBase(review: Review, plan: StructurePlan): Promise<string | undefined> {
		const { root, target } = review;
		const result = await pi.exec("git", ["merge-base", target.base, target.head], { cwd: root, timeout: SUBPROCESS_TIMEOUT_MS });
		const base = result.stdout.trim();
		if (result.code === 0 && !result.killed && /^[0-9a-f]{40}$/.test(base)) return base;
		const detail = `cannot find the merge base of ${target.base} and ${target.head}. Fetch both revisions`;
		if (hasEnforcement(plan)) throw new Error(detail);
		report(review, detail, false);
		return undefined;
	}

	async function candidates(root: string, base: string, head: string, command: string, languages: string[]): Promise<StructureCandidate[]> {
		const [program, ...args] = command === "home-folder-candidates" ? deps.indexCommand : deps.structureCommand;
		if (!program) throw new Error("no proposer command configured");
		const result = await pi.exec(program, [...args, command, "--repo", root, "--base", base, "--head", head, "--languages", languages.join(",")],
			{ cwd: root, timeout: COMMIT_CHECKS_TIMEOUT_MS });
		if (result.code !== 0 || result.killed) throw new Error(clip(`${result.stdout}\n${result.stderr}`.trim(), 600) || "proposer did not finish");
		const json = jsonText.parse(result.stdout);
		const proposals = command === "name-pairs" ? structurePairs.parse(json).pairs.map(pair => ({
			item: pair.id, language: pair.language, state: pair.state, proposer: pair.proposer_score,
			reverse: { first: pair.state.second, second: pair.state.first },
		})) : structureFiles.parse(json).candidates.map(file => ({ ...file, item: file.path }));
		if (proposals.some(proposal => !languages.includes(proposal.language))) throw new Error("proposer returned a language outside the requested range");
		return proposals;
	}

	async function judgeProposal(review: Review, proposal: StructureCandidate, settings: StructurePlan): Promise<void> {
		let fits: boolean | undefined;
		for (const setting of settings) {
			if (setting.id === "home_folder" && fits === false) continue;
			const decision = await judgeSetting(review, proposal, setting, settings);
			if (setting.id === "home_folder_fits") fits = decision?.outcome === "yes";
		}
	}

	async function judgeSetting(review: Review, proposal: StructureCandidate, setting: StructurePlan[number], settings: StructurePlan) {
		const { id, mode } = setting;
		const { root, target, ctx } = review;
		const subject = { trigger: "pr" as const, repo: target.repo, commit: target.head, pr: target.pr,
			item_kind: id === "same_thing" ? "pair" : "file", item: proposal.item };
		const title = `${proposal.item} (${id}, ${proposal.language})`;
		try {
			const decision = await deps.decide.structure(root, ctx, subject, setting, proposal);
			if (decision.outcome === "escalate" || (decision.outcome === "yes" && id !== "home_folder_fits")) {
				recordFinding(review, mode, `${title}: ${decision.outcome}, score ${decision.score.toFixed(3)}`);
			}
			return decision;
		} catch (error) {
			const enforcedDependent = id === "home_folder_fits" && hasEnforcement(settings.filter(other => other.id === "home_folder"));
			report(review, `${title}: ${String(error)}`, mode === "enforced" || enforcedDependent);
			return undefined;
		}
	}

	async function judgeCandidates(review: Review, base: string, plan: StructurePlan): Promise<void> {
		for (const [command, ids] of structureProposers) {
			const settings = ids.flatMap(id => plan.filter(setting => setting.id === id));
			if (!settings.length) continue;
			try {
				const proposed = await candidates(review.root, base, review.target.head, command, [...new Set(settings.map(setting => setting.language))]);
				for (const proposal of proposed) await judgeProposal(review, proposal, settings.filter(setting => setting.language === proposal.language));
			} catch (error) {
				report(review, `${command}: ${String(error)}`, hasEnforcement(settings));
			}
		}
	}

	async function assess(review: Review, policy: string, plan: StructurePlan): Promise<string | undefined> {
		const { target } = review;
		const cached = cachedFlags(deps.storePath, target, policy);
		if (cached) return findingText(target, cached);
		await judgeCandidates(review, target.base, plan);
		if (review.errors.length) throw new Error([...review.flags, ...review.errors].join("; "));
		if (!review.incomplete) saveFlags(deps.storePath, target, policy, hasEnforcement(plan) ? "enforced" : "shadow", review.flags);
		return findingText(target, review.flags);
	}

	return async (root: string, ctx: ExtensionContext, target: Target): Promise<string | undefined> => {
		try {
			const plan = await deps.decide.structurePlan(root);
			if (!plan.length) return undefined;
			const review: Review = { root, ctx, target, flags: [], errors: [], incomplete: false };
			const base = await mergeBase(review, plan);
			if (!base) return undefined;
			review.target = { ...target, base };
			const registry = join(deps.judgmentsDir, "structure-naming");
			const [config, thresholds, questions] = await Promise.all([
				deps.configOf(root),
				readFile(join(registry, "thresholds.json"), "utf8"),
				readFile(join(registry, "questions.json"), "utf8"),
			]);
			const settings = JSON.stringify([config?.judgments, config?.structure, config?.exceptions, config?.checkers, config?.tests]);
			// The completion row's item_kind binds the policy to the diff's base.
			const policy = `pr-review:${base}:${digest({ settings, thresholds, questions })}`;
			const key = JSON.stringify([target.repo, base, target.head, policy]);
			const pending = running.get(key) ?? assess(review, policy, plan).finally(() => running.delete(key));
			running.set(key, pending);
			return await pending;
		} catch (error) {
			return `Agent rails: structure-naming could not clear ${target.head}: ${String(error)}. Fix the cause and retry.`;
		}
	};
}
