import { z } from "@oh-my-pi/pi-coding-agent";
import { originSlug, type ExecApi } from "./git-paths.ts";
import { acceptedJob, installedLander, parseJob, type AcceptedJob } from "./land.ts";
import { SUBPROCESS_TIMEOUT_MS } from "./rails-runtime.ts";
import { effectiveLandingMode, type AgentRailsConfig } from "./repo-config.ts";

export { acceptedJob, parseJob, verifiedSubmit, type LandLocally, type LandSubmitted } from "./land.ts";

const sha = z.string().regex(/^[a-f\d]{40}$/i);
const branchName = z.string().regex(/^(?!-)[^\s\p{Cc}]+$/u);
const prHead = z.object({ headRefName: branchName, headRefOid: sha });
const prBranch = z.object({ cwd: z.string().min(1), root: z.string().min(1), branch: branchName });
export const landingEntry = z.union([
	z.object({ mode: z.literal("remote"), target: prBranch, repo: z.string(), pr: z.number().int().positive().max(Number.MAX_SAFE_INTEGER), head: sha, trackedHead: z.union([sha, z.literal("")]) }),
	z.object({ mode: z.literal("local"), target: prBranch }),
	z.object({ mode: z.literal("clear"), target: prBranch }),
]);
export type PrBranch = z.infer<typeof prBranch>;
export type LandingEntry = z.infer<typeof landingEntry>;
export type PrHandoff = Extract<LandingEntry, { mode: "remote" }>;
export const branchKey = ({ root, branch }: PrBranch) => `${root}\0${branch}`;

type Deps = {
	repository(cwd: string): Promise<string | undefined>;
	currentBranch(cwd: string): Promise<string>;
	configOf(root: string): Promise<AgentRailsConfig | undefined>;
};

export function prLanding(pi: ExecApi, deps: Deps) {
	const remote = async (root: string) => effectiveLandingMode(await deps.configOf(root)) === "remote";

	async function trackingHead({ root, branch }: PrBranch): Promise<string> {
		const result = await pi.exec("git", ["rev-parse", "--verify", "-q", `refs/remotes/origin/${branch}`], { cwd: root, timeout: SUBPROCESS_TIMEOUT_MS });
		return result.code === 0 && !result.killed ? result.stdout.trim() : "";
	}

	async function readHead(root: string, repo: string, pr: string) {
		try {
			const result = await pi.exec("gh", ["pr", "view", pr, "--repo", `github.com/${repo}`, "--json", "headRefName,headRefOid"],
				{ cwd: root, timeout: SUBPROCESS_TIMEOUT_MS });
			return result.code === 0 && !result.killed ? prHead.parse(JSON.parse(result.stdout)) : undefined;
		} catch {
			return undefined;
		}
	}

	async function handoff(cwd: string, job: AcceptedJob): Promise<PrHandoff | undefined> {
		const root = await deps.repository(cwd);
		if (!root || !await remote(root) || await originSlug(pi, root) !== job.repo.toLowerCase()) return undefined;
		const view = await readHead(root, job.repo, String(job.pr));
		if (!view) return undefined;
		const target = { cwd: root, root, branch: view.headRefName };
		return { mode: "remote", target, repo: job.repo, pr: job.pr, head: view.headRefOid, trackedHead: await trackingHead(target) };
	}

	async function localTarget(cwd: string, pr: string | undefined): Promise<PrBranch | undefined> {
		const root = await deps.repository(cwd);
		if (!root || !await remote(root)) return undefined;
		if (pr) {
			const repo = await originSlug(pi, root);
			const view = repo ? await readHead(root, repo, pr) : undefined;
			return view && { cwd: root, root, branch: view.headRefName };
		}
		const branch = await deps.currentBranch(cwd);
		return branch ? { cwd: root, root, branch } : undefined;
	}

	async function pushedNewHead(submitted: PrHandoff): Promise<boolean> {
		// A push updates the local tracking ref. Changes the worker makes on GitHub do not.
		const pushed = await trackingHead(submitted.target);
		return Boolean(pushed && pushed !== submitted.trackedHead && pushed !== submitted.head);
	}

	async function revalidate(saved: PrHandoff): Promise<boolean> {
		const { target, repo, pr } = saved;
		const bin = installedLander();
		if (!bin) return false;
		try {
			if (await deps.repository(target.root) !== target.root || await originSlug(pi, target.root) !== repo.toLowerCase()) return false;
			const [pushed, result] = await Promise.all([
				pushedNewHead(saved),
				pi.exec(bin, ["status", repo, String(pr)], { cwd: target.root, timeout: 3_000 }),
			]);
			const job = result.code === 0 && !result.killed ? parseJob(result.stdout) : undefined;
			return !pushed && acceptedJob(job) && job.repo.toLowerCase() === repo.toLowerCase() && job.pr === pr;
		} catch {
			return false;
		}
	}

	return { remote, handoff, localTarget, pushedNewHead, revalidate };
}
