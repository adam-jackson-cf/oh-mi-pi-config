import type { ExecApi } from "./git-paths.ts";
import type { PrChecks } from "./pr-checks.ts";
import { SUBPROCESS_TIMEOUT_MS } from "./rails-runtime.ts";
import { effectiveLandingMode, type AgentRailsConfig } from "./repo-config.ts";

export { verifiedSubmit, type LandSubmitted } from "./land.ts";

export type PrBranch = { cwd: string; root: string; branch: string };
export type PrHandoff = { target: PrBranch; head: string; trackedHead: string };
export const branchKey = ({ root, branch }: PrBranch) => `${root}\0${branch}`;

type Deps = {
	repository(cwd: string): Promise<string | undefined>;
	currentBranch(cwd: string): Promise<string>;
	configOf(root: string): Promise<AgentRailsConfig | undefined>;
	read: PrChecks["read"];
};

function matchesTarget(view: { repository: string; number: number }, args: string[]): boolean {
	const [first, second] = args;
	if (!first) return true;
	if (!first.includes("/")) return Number(first) === view.number;
	return first.toLowerCase() === view.repository.toLowerCase() && (!second || Number(second) === view.number);
}

export function prLanding(pi: ExecApi, deps: Deps) {
	const remote = async (root: string) => effectiveLandingMode(await deps.configOf(root)) === "remote";

	async function trackingHead({ root, branch }: PrBranch): Promise<string> {
		const result = await pi.exec("git", ["rev-parse", "--verify", "-q", `refs/remotes/origin/${branch}`], { cwd: root, timeout: SUBPROCESS_TIMEOUT_MS });
		return result.code === 0 && !result.killed ? result.stdout.trim() : "";
	}

	async function handoff(cwd: string, args: string[]): Promise<PrHandoff | undefined> {
		const root = await deps.repository(cwd);
		if (!root || !await remote(root)) return undefined;
		const branch = await deps.currentBranch(cwd);
		if (!branch) return undefined;
		const view = await deps.read(cwd, branch).catch(() => undefined);
		if (!view || !("head" in view) || view.state !== "OPEN" || view.headRef !== branch || !matchesTarget(view, args)) return undefined;
		const target = { cwd: root, root, branch };
		return { target, head: view.head, trackedHead: await trackingHead(target) };
	}

	async function pushedNewHead(submitted: PrHandoff): Promise<boolean> {
		// A push updates the local tracking ref. Changes the worker makes on GitHub do not.
		const pushed = await trackingHead(submitted.target);
		return Boolean(pushed && pushed !== submitted.trackedHead && pushed !== submitted.head);
	}

	return { remote, handoff, pushedNewHead };
}
