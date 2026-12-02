import { z, type ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { mergeMethodReason, mergePolicyFor, prMerge, reviewThreadsReason } from "./guards.ts";
import { originSlug } from "./git-paths.ts";
import { judgedPrFields, prViewSchema, type PrView } from "./judged-rails.ts";
import { localReview, type ReviewTransport } from "./local-review.ts";
import { shellJoin, type ObligationStatus } from "./obligations.ts";
import type { AgentRailsConfig, Ci } from "./repo-config.ts";
import { CI_GATE_CLI, SUBPROCESS_TIMEOUT_MS, coded, matches, refuse, repoRoot, type Refusal } from "./rails-runtime.ts";

type ExecApi = Pick<ExtensionAPI, "exec">;
export type PrStatus = { status: ObligationStatus; reason?: string | undefined };
type Deps = { storePath: string; reviewTransport: ReviewTransport | undefined; configOf(root: string): Promise<AgentRailsConfig | undefined> };

const prBranchesSchema = z.object({
	baseRefName: z.string().min(1),
	headRefName: z.string().min(1),
});
const filesSchema = z.object({ files: z.array(z.object({ path: z.string() })) });
type PrIdentity = { head: string; repository: string; number: number };
type PrState = PrIdentity & {
	root: string; base: string; headRef: string; state: string; view: PrView;
	config: AgentRailsConfig | undefined; ciReason: Refusal | undefined;
};
type PrCi = PrState | { reason: Refusal };

function policyMergeReason(args: string[], head: string, pr: PrState): Refusal | undefined {
	const policy = mergePolicyFor(pr.config?.mergePolicies ?? [], pr.base, pr.headRef);
	return mergeMethodReason(args, policy)
		?? (pr.state !== "OPEN" ? refuse("merge-pr-state", `Agent rails: PR #${pr.number} is ${pr.state}; only an open PR can merge.`) : undefined)
		?? (pr.head !== head ? refuse("merge-head-stale", `Agent rails: PR head is ${pr.head}, not ${head}; merge the current head`) : undefined);
}
function requiredCiReason(checks: NonNullable<PrView["statusCheckRollup"]>, required: Extract<Ci, { enabled: true }>, pr: PrIdentity): Refusal | undefined {
	const { requiredContext, runner } = required;
	const named = checks.filter(check => check.check === requiredContext);
	if (named.length && named.every(check => check.result === "SUCCESS")) return undefined;
	const command = (verb: string) => shellJoin([CI_GATE_CLI, verb, pr.repository, pr.head]);
	const next = runner === "ci-gate"
		? `The NUC daemon polls PRs. If no run exists after babysitting is clean, run ${command("submit")}. Wait with ${command("wait")}.`
		: `After babysitting is clean, run gh pr ready ${pr.number} if the PR is draft. Watch with gh pr checks ${pr.number} --watch and confirm the required context on the exact head.`;
	return refuse("merge-ci", `Agent rails: required CI context "${requiredContext}" is ${named.find(check => check.result !== "SUCCESS")?.result ?? "missing"} for ${pr.head} in ${pr.repository} (runner ${runner}). ` +
		`${next} See skill://git-tool/references/merge-and-recover.md for failures.`);
}
// The config's ci decides the merge's CI requirement: the exact-head required context when enabled, none when disabled.
function ciReason(checks: NonNullable<PrView["statusCheckRollup"]>, ci: Ci | undefined, pr: PrIdentity): Refusal | undefined {
	if (ci === undefined) return refuse("merge-ci", `Agent rails: ${pr.repository} has no valid agent-rails config, so its CI requirement for ${pr.head} is unknown; the owner merges.`);
	return ci.enabled ? requiredCiReason(checks, ci, pr) : undefined;
}
export function prChecks(pi: ExecApi, deps: Deps) {
	// A merge needs the step unless its files can be read and none match afterMerge.paths.
	async function mergeMatches(args: string[], cwd: string, paths: string[] | undefined): Promise<boolean> {
		if (!paths) return true;
		const selector = prMerge(args).selectors[0];
		const view = await pi.exec("gh", ["pr", "view", ...(selector ? [selector] : []), "--json", "files"], { cwd, timeout: SUBPROCESS_TIMEOUT_MS });
		if (view.code !== 0) return true;
		return filesSchema.parse(JSON.parse(view.stdout)).files.some(item => matches(item.path, paths));
	}

	async function read(cwd: string, selector: string | undefined): Promise<PrCi> {
		const root = await repoRoot(cwd);
		if (!root) throw new Error("PR checks require a validated local Git repository");
		const result = await pi.exec("gh", ["pr", "view", ...(selector ? [selector] : []), "--json", `${judgedPrFields},baseRefName,headRefName`],
			{ cwd, timeout: SUBPROCESS_TIMEOUT_MS });
		if (result.code !== 0 || result.killed) return {
			reason: refuse("merge-pr-unreadable", `Agent rails: cannot read PR head/CI via gh: ${result.stderr.trim()}; authenticate the GitHub account that owns this repository (gh auth switch) and retry.`,
				"Agent rails: cannot read PR head/CI via gh; authenticate the GitHub account that owns this repository (gh auth switch) and retry."),
		};
		const raw: unknown = JSON.parse(result.stdout);
		const pr = prViewSchema.parse(raw);
		const branches = prBranchesSchema.parse(raw);
		const identity = { number: pr.number, head: pr.headRefOid, repository: new URL(pr.url).pathname.split("/").slice(1, 3).join("/") };
		const repository = await originSlug(pi, root);
		if (repository?.toLowerCase() !== identity.repository.toLowerCase()) {
			return { reason: refuse("merge-foreign-repo", `Agent rails: run from a checkout of ${identity.repository}`) };
		}
		const config = await deps.configOf(root);
		return {
			...identity, root, base: branches.baseRefName, headRef: branches.headRefName, state: pr.state, config, view: pr,
			ciReason: ciReason(pr.statusCheckRollup ?? [], config?.ci, identity),
		};
	}
	const review = localReview(deps.storePath, deps.reviewTransport, pi);
	function localReviewReason(pr: PrState): Promise<string | undefined> {
		if (!pr.config || pr.config.gates.localReview === false) return Promise.resolve(undefined);
		const { baseRefOid, title, body } = pr.view;
		return review({ cwd: pr.root, repo: pr.repository, pr: pr.number, head: pr.head, base: baseRefOid, title, body });
	}
	async function babysitStatus(cwd: string, selector: string): Promise<PrStatus> {
		const pr = await read(cwd, selector);
		if (!("head" in pr)) return { status: "unmet", reason: pr.reason.reason };
		if (pr.state !== "OPEN") return { status: "met" };
		const hygiene = await reviewThreadsReason(pi, cwd, pr);
		if (hygiene) return { status: "unmet", reason: hygiene.reason };
		if (pr.config?.autonomy.merge === "ask") return { status: "waiting" };
		return { status: "unmet", reason: pr.ciReason?.reason };
	}
	async function reviewStatus(cwd: string, selector: string): Promise<PrStatus> {
		const pr = await read(cwd, selector);
		if (!("head" in pr)) return { status: "waiting" };
		if (pr.state !== "OPEN") return { status: "met" };
		const reason = await localReviewReason(pr);
		return reason ? { status: "unmet", reason } : { status: "waiting" };
	}
	return {
		read, babysitStatus, reviewStatus, mergeMatches,
		reviewThreadsReason: (cwd: string, pr: PrState) => reviewThreadsReason(pi, cwd, pr),
		async isOpen(cwd: string, branch: string): Promise<boolean> {
			const pr = await read(cwd, branch).catch(() => undefined);
			return pr !== undefined && "head" in pr && pr.state === "OPEN";
		},
		async beforeJudgments(cwd: string, args: string[], head: string, pr: PrState): Promise<Refusal | undefined> {
			return policyMergeReason(args, head, pr) ??
				await reviewThreadsReason(pi, cwd, pr) ??
				coded("merge-local-review", await localReviewReason(pr));
		},
	};
}

export type PrChecks = ReturnType<typeof prChecks>;
export type { ReviewTransport };
