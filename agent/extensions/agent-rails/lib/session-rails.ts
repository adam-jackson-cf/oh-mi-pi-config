// Session rails: end-of-turn obligations (governed repositories), opt-in device rollout, review on
// restart and handoffs between sessions. index.ts wires them into the Git rails and the agentrails tool.
import { z, type ExtensionAPI, type ExtensionContext, type ToolResultEvent } from "@oh-my-pi/pi-coding-agent";
import { gitActions, policyEvent, RailError, repoRoot, SUBPROCESS_TIMEOUT_MS, type GitAction, type ToolEvent } from "./rails-runtime.ts";
import { mainCheckout, OriginError, repoSlug, unresolvedText } from "./git-paths.ts";
import { ObligationBook, ranCommand, shellJoin, type Obligation, type ObligationSource, type ObligationStatus, type Step } from "./obligations.ts";
import { consumeHandoff, readHandoff, stagedHandoffReason, writeHandoff } from "./handoff.ts";
import { defaultReviewsPath, extensionDiff, extensionRevision, storedRevision, storeRevision } from "./restart-review.ts";
import { prChecks, type PrChecks, type PrStatus, type ReviewTransport } from "./pr-checks.ts";
import { verdictText, type Approvals, type JudgeRegistry, type Verdict } from "./judge.ts";
import { judgedRails, type Failure, type ImpactInput, type JudgedRails } from "./judged-rails.ts";
import { acceptedJob, branchKey, landingEntry, parseJob, prLanding, verifiedSubmit, type LandingEntry, type LandLocally, type LandSubmitted, type PrBranch, type PrHandoff } from "./pr-landing.ts";

type SessionApi = Pick<ExtensionAPI, "on" | "exec" | "registerTool" | "appendEntry">;
type Run = { code: number; killed: boolean; stdout: string; stderr: string };
export type SessionDeps = {
	configRoot: string;
	extensionDir: string;
	reviewsPath: string;
	/** The real path of the Git common dir of the repository holding cwd (git-paths.ts). */
	commonDir(cwd: string): Promise<string>;
	/** Whether any rail runs for the repository holding cwd (index.ts railsOn): the rails are opt-in per repository. */
	railsOn(ctx: ExtensionContext, cwd: string): Promise<boolean>;
	/** Whether the repository holding cwd is governed (a config the engine accepted); throws OriginError when its scope cannot be resolved. */
	governed(ctx: ExtensionContext, cwd: string): Promise<boolean>;
	/** Whether cwd is inside a Git repository: in-scope runs there, whatever its config state. */
	inGitRepo(cwd: string): Promise<boolean>;
	/** The agent-rails config of the repository holding root when the engine accepted it (repo-config.ts); else undefined. */
	configOf(root: string): Promise<ImpactInput["config"]>;
	prConfigOf(root: string): Promise<ImpactInput["config"]>;
	reviewTransport: ReviewTransport | undefined;
	repoRun(argv: string[], cwd: string, timeout: number): Promise<Run>;
	checks: { config: string[]; check: string[]; index: string[]; structure: string[] };
	/** The judged rails' decide(): the judgment registry with the host judge transport. */
	decide: JudgeRegistry;
	storePath: string;
	/** The owner's approvals, shared with the Git rails' autonomy asks. */
	approvals: Approvals;
	/** Whether one command part needs in-scope before it runs (rails.yml askFirstCommand). */
	askFirst(part: string): boolean;
	sources: ObligationSource[];
	loadError(): string | undefined;
};
type Review = { slug: string; root: string; common: string; from: string; to: string; checks: Promise<string>; diff: Promise<string | undefined>; impact: Promise<Verdict | Failure> };
type Handoff = { root: string; content: string; injected: boolean };
// reviewError: the origin remote could not be read at session start, so the extension review is unknown and Git writes refuse.
type Session = {
	book: ObligationBook; review?: Review | undefined; reviewError?: string | undefined; handoff?: Handoff | undefined;
	started: boolean; discovered: Set<string>; landing: Map<string, LandingEntry>; stopCheck?: Promise<StopResult> | undefined;
};
type StopResult = { decision: "block"; reason: string } | undefined;
// Bounded under omp's 30 s extension handler budget; a slower check is left for the agent to run.
const REVIEW_CHECK_MS = 25_000;
const OUTPUT_TAIL = 2000;
// OMP's ordinary lifecycle handlers time out at 30 seconds, while PR reviewers can take minutes.
const STOP_CHECK_MS = 20_000;
const CHECK_PENDING = Symbol("PR checks pending");
const ROLLOUT_DIRECTIVE = /^\$rollout$/i;
const ROLLOUT_ID = "rollout";
const branchEntrySchema = z.object({ type: z.literal("message"), message: z.object({
	role: z.string(),
	content: z.union([z.string(), z.array(z.object({ type: z.string(), text: z.string().optional(), id: z.string().optional(), name: z.string().optional(), arguments: z.unknown().optional() }))]).optional(),
	toolCallId: z.string().optional(), isError: z.boolean().optional(),
}) });
const continuationSchema = z.object({ type: z.literal("custom_message"), customType: z.literal("session-stop-continuation"), content: z.string() });
const LANDING_ENTRY = "agent-rails-pr-landing";
const landingEntrySchema = z.object({ type: z.literal("custom"), customType: z.literal(LANDING_ENTRY), data: landingEntry });
const toolArgumentsSchema = z.object({ command: z.string().optional(), cwd: z.string().optional(), rollout: z.literal(true).optional() }).catch({});
type BranchMessage = z.infer<typeof branchEntrySchema>["message"];
type ReplayCall = { name: string; input: z.infer<typeof toolArgumentsSchema> };
const messageTexts = (message: BranchMessage): string[] =>
	Array.isArray(message.content) ? message.content.map(block => block.text ?? "") : [message.content ?? ""];
function toolCalls(message: BranchMessage): [string, ReplayCall][] {
	const calls: [string, ReplayCall][] = [];
	for (const block of Array.isArray(message.content) ? message.content : []) {
		if (block.type === "toolCall" && block.id && block.name) calls.push([block.id, { name: block.name, input: toolArgumentsSchema.parse(block.arguments) }]);
	}
	return calls;
}
const asksRollout = (message: BranchMessage): boolean =>
	message.role === "user" && messageTexts(message).some(text => text.split("\n").some(line => ROLLOUT_DIRECTIVE.test(line.trim())));
const agentMessage = (content: string) => ({ message: { customType: "agent-rails", content, display: false, attribution: "agent" as const } });
const sentenceOf = (text: string) => /[.!?]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`;
const tail = (text: string) => text.length > OUTPUT_TAIL ? `…${text.slice(-OUTPUT_TAIL)}` : text;

async function reviewTask(review: Review): Promise<string | undefined> {
	const [checks, diff, impact] = await Promise.all([review.checks, review.diff, review.impact]);
	// Only an enforced "no" skips the review task; a shadow verdict never changes what the rail does.
	if (!("failure" in impact) && impact.mode === "enforced" && impact.outcome === "no") return undefined;
	const judged = "failure" in impact ? `not judged: ${impact.failure}` : verdictText(impact);
	return `First task: the agent-rails extension changed (${review.from} → ${review.to}) since ${review.slug} last acknowledged it. ` +
		"Review the change and address anything that affects this repository's setup or its interactions with the rails first; " +
		"Git writes are refused until you call the agentrails tool with acknowledge: true.\n" +
		`Extension impact: ${judged}\nExtension diff:\n${diff ?? "unavailable (not a Git revision pair)"}\nConfig checks:\n${checks}`;
}

export type SessionRails = {
	gitWriteReason(action: GitAction, ctx: ExtensionContext): Promise<string | undefined>;
	commitReason(action: GitAction): Promise<string | undefined>;
	optInRollout(ctx: ExtensionContext): Promise<string>;
	acknowledge(ctx: ExtensionContext): Promise<string>;
	addSource(source: ObligationSource): void;
	landSubmitted: LandSubmitted;
	landLocally: LandLocally;
	judged: JudgedRails;
	pr: PrChecks;
};

export function sessionRails(pi: SessionApi, deps: SessionDeps): SessionRails {
	const sessions = new Map<string, Session>();
	const sessionFor = (ctx: ExtensionContext): Session => {
		const id = ctx.sessionManager.getSessionId();
		const found = sessions.get(id) ?? { book: new ObligationBook(), started: false, discovered: new Set<string>(), landing: new Map<string, LandingEntry>() };
		sessions.set(id, found);
		return found;
	};
	const governed = (ctx: ExtensionContext, root: string) => deps.governed(ctx, root);
	// The rollout step, from the config root only: any spelling that resolves to the same script counts.
	const rolloutStep: Step = { argv: ["python3", `${deps.configRoot.replace(/\/+$/, "")}/scripts/device_rollout.py`], root: deps.configRoot };
	const rolloutCommand = shellJoin(rolloutStep.argv);
	const pr = prChecks(pi, { storePath: deps.storePath, reviewTransport: deps.reviewTransport, configOf: deps.prConfigOf });
	const judged = judgedRails(pi, {
		decide: deps.decide, approvals: deps.approvals, inGitRepo: deps.inGitRepo, askFirst: deps.askFirst,
		indexCommand: deps.checks.index, structureCommand: deps.checks.structure, storePath: deps.storePath,
		configOf: deps.configOf, judgmentsDir: `${import.meta.dir}/../judgments`,
	});
	// The repository's config when the engine accepted it; any other state, or a failure to resolve it, has none to read.
	const configOf = (root: string) => deps.configOf(root).catch(() => undefined);
	const landing = prLanding(pi, { repository, currentBranch, configOf });

	async function reviewChecks(root: string): Promise<string> {
		if (!await configOf(root)) return "no valid .agentrails/config.json; review the config against the change by hand.";
		const lines: string[] = [];
		for (const [label, prefix] of [["config-check", deps.checks.config], ["check", deps.checks.check]] as const) {
			const argv = [...prefix, "--repo", root];
			const result = await deps.repoRun(argv, root, REVIEW_CHECK_MS);
			const outcome = result.killed ? `did not finish in ${REVIEW_CHECK_MS / 1000} s; run ${shellJoin(argv)}` : `exit ${result.code}`;
			lines.push(`guardrails ${label}: ${outcome}${result.code === 0 ? "" : `\n${tail(`${result.stdout}\n${result.stderr}`.trim())}`}`);
		}
		return lines.join("\n");
	}

	async function startReview(ctx: ExtensionContext, root: string, session: Session): Promise<void> {
		const slug = await repoSlug(root);
		if (!slug) return;
		const to = await extensionRevision(pi, deps.configRoot, deps.extensionDir);
		const from = await storedRevision(deps.reviewsPath, slug);
		if (from === undefined) { await storeRevision(deps.reviewsPath, slug, to); return; }
		if (from === to) return;
		if (!await governed(ctx, root)) {
			ctx.ui.notify(`Agent rails: the agent-rails extension changed (${from} → ${to}) since ${slug} last acknowledged it; review the change.`, "info");
			await storeRevision(deps.reviewsPath, slug, to);
			return;
		}
		const config = await configOf(root);
		session.review = {
			slug, root, common: await deps.commonDir(root), from, to, checks: reviewChecks(root), diff: extensionDiff(pi, deps.configRoot, deps.extensionDir, { from, to }),
			impact: judged.impactVerdict(ctx, { slug, config, configRoot: deps.configRoot, from, to }),
		};
	}

	pi.on("session_start", async (_event, ctx) => {
		if (deps.loadError() || ctx.agent.kind !== "main") return;
		const session = sessionFor(ctx);
		await replay(ctx, session);
		const root = await repoRoot(ctx.cwd);
		if (!root || !await deps.railsOn(ctx, root)) return;
		const content = await readHandoff(root);
		if (content !== null) session.handoff = { root, content, injected: false };
		session.reviewError = undefined;
		await startReview(ctx, root, session).catch((error: Error) => {
			if (!(error instanceof OriginError)) throw error;
			session.reviewError = error.message;
			ctx.ui.notify(`Agent rails: could not check the agent-rails extension review for ${root} (${error.message}); Git writes are refused until the owner restarts omp.`, "error");
		});
	});

	async function firstPromptMessages(session: Session, ctx: ExtensionContext): Promise<string[]> {
		const parts: string[] = [];
		if (session.review) {
			const task = await reviewTask(session.review);
			if (task) parts.push(task);
			else {
				const { slug, from, to } = session.review;
				const impact = await session.review.impact;
				// A "no" skips the review task but stays visible: the owner sees it and the revision is stored.
				ctx.ui.notify(`Agent rails: the agent-rails extension changed (${from} → ${to}); ${"failure" in impact ? "extension-impact did not run" : verdictText(impact)} for ${slug}, so no review task; revision stored.`, "info");
				await storeRevision(deps.reviewsPath, slug, to);
				session.review = undefined;
			}
		}
		if (session.handoff && !session.handoff.injected) {
			session.handoff.injected = true;
			parts.push(`Handoff from an earlier session (${session.handoff.root}/HANDOFF.md; deleted when this turn ends):\n${session.handoff.content}`);
		}
		return parts;
	}

	pi.on("session_switch", async (_event, ctx) => {
		if (deps.loadError() || ctx.agent.kind !== "main") return;
		await replay(ctx, sessionFor(ctx));
	});

	// Whether the rails run for the repository holding cwd; a rollout request elsewhere gets no rails reply.
	async function railsHere(ctx: ExtensionContext): Promise<boolean> {
		const root = await repoRoot(ctx.cwd);
		return root ? deps.railsOn(ctx, root) : false;
	}

	pi.on("before_agent_start", async (event, ctx) => {
		if (deps.loadError() || ctx.agent.kind !== "main" || event.reason !== "prompt") return;
		const session = sessionFor(ctx);
		const parts = session.started ? [] : await firstPromptMessages(session, ctx);
		session.started = true;
		const rollout = (event.prompt ?? "").split("\n").some(line => ROLLOUT_DIRECTIVE.test(line.trim()));
		if (rollout && await railsHere(ctx)) parts.push(await rails.optInRollout(ctx));
		return parts.length ? agentMessage(parts.join("\n\n")) : undefined;
	});

	pi.on("agent_end", async (event, ctx) => {
		const session = sessionFor(ctx);
		if (event.willContinue || !session.handoff?.injected) return;
		await consumeHandoff(session.handoff.root, session.handoff.content);
		session.handoff = undefined;
	});

	async function currentBranch(cwd: string): Promise<string> {
		return (await pi.exec("git", ["symbolic-ref", "--short", "-q", "HEAD"], { cwd, timeout: SUBPROCESS_TIMEOUT_MS })).stdout.trim();
	}

	async function remotePrStatus(at: PrBranch, session: Session): Promise<PrStatus> {
		if (session.landing.get(branchKey(at))?.mode === "remote") return { status: "met" };
		const view = await pr.read(at.cwd, at.branch).catch(() => undefined);
		if (view && "head" in view && view.state !== "OPEN") return { status: "met" };
		return { status: "unmet", reason: `hand off the PR for ${at.branch} to the NUC with \`pr-lander submit\` or \`/land\` from its checkout once ready` };
	}

	function trackBranch(ctx: ExtensionContext, session: Session, at: PrBranch): void {
		const { cwd, root, branch } = at;
		const key = branchKey(at);
		const requiresRemote = async () => session.landing.get(key)?.mode !== "local" && await landing.remote(root);
		session.discovered.add(key);
		const merged = `the PR for ${branch} is open; finish babysitting, then ship the qualified head (skill://git-tool/references/merge-and-recover.md)`;
		const obligation: Obligation = { id: `pr:${branch}`, root, text: merged, status: async () => {
			if (await requiresRemote()) {
				const result = await remotePrStatus(at, session);
				if (result.reason) obligation.text = result.reason;
				return result.status;
			}
			const result = await pr.babysitStatus(cwd, branch).catch((error: Error): PrStatus => ({ status: "unmet", reason: error.message }));
			obligation.text = result.reason === undefined ? merged
				: `the PR for ${branch} is open and not mergeable yet: ${sentenceOf(result.reason.replace(/^Agent rails: /, ""))}`;
			return result.status;
		} };
		session.book.add(obligation);
		const review: Obligation = {
			id: `review:${branch}`, root, text: `the PR for ${branch} needs local code review`,
			async status() {
				const result = await pr.reviewStatus(cwd, branch).catch((error: Error): PrStatus => ({ status: "unmet", reason: error.message }));
				if (result.reason) review.text = result.reason;
				return result.status;
			},
		};
		for (const check of [
			review, judged.evidenceObligation(ctx, at), judged.duplicationObligation(ctx, at), judged.structureObligation(ctx, at),
		]) {
			const status = check.status;
			check.status = async () => {
				if (!await requiresRemote()) return status();
				return session.landing.get(key)?.mode === "remote" ? "met" : "waiting";
			};
			session.book.add(check);
		}
	}

	// The main checkout of the repository holding cwd. PR and afterMerge obligations belong to the
	// repository, so removing the worktree they started in neither drops them nor strands them on a
	// directory that no longer exists. A bare repository or separate git dir keeps the checkout itself.
	async function repository(cwd: string): Promise<string | undefined> {
		const root = await repoRoot(cwd);
		if (!root) return undefined;
		return mainCheckout(pi, root).catch((error: Error) => {
			if (error instanceof RailError) return root;
			throw error;
		});
	}

	async function trackPr(action: GitAction, ctx: ExtensionContext, session: Session, live: boolean): Promise<void> {
		if (!action.cwd) return;
		const repo = await repository(action.cwd);
		if (!repo) return;
		const flag = action.args.findIndex(arg => arg === "--head" || arg === "-H");
		const branch = flag >= 0 ? action.args[flag + 1] : await currentBranch(action.cwd);
		if (!branch) return;
		const target = { cwd: repo, root: repo, branch };
		if (session.landing.get(branchKey(target))?.mode === "remote") {
			setLanding(ctx, session, { mode: "clear", target }, live);
			return;
		}
		trackBranch(ctx, session, target);
	}

	// A PR this session did not open (earlier session, gh api, another tool): the current branch's open PR, once pushed.
	async function discoverPr(ctx: ExtensionContext, session: Session): Promise<void> {
		if (ctx.agent.kind !== "main") return;
		const repo = await repository(ctx.cwd);
		if (!repo || !await governed(ctx, repo)) return;
		const branch = await currentBranch(ctx.cwd);
		const target = { cwd: repo, root: repo, branch };
		if (!branch || session.discovered.has(branchKey(target))) return;
		const pushed = await pi.exec("git", ["rev-parse", "--verify", "-q", `refs/remotes/origin/${branch}`], { cwd: ctx.cwd, timeout: SUBPROCESS_TIMEOUT_MS });
		if (pushed.code !== 0 || !await pr.isOpen(ctx.cwd, branch)) return;
		trackBranch(ctx, session, target);
	}

	function setLanding(ctx: ExtensionContext, session: Session, entry: LandingEntry, persist: boolean): void {
		if (persist) pi.appendEntry(LANDING_ENTRY, entry);
		const key = branchKey(entry.target);
		if (entry.mode === "clear") session.landing.delete(key);
		else session.landing.set(key, entry);
		trackBranch(ctx, session, entry.target);
	}

	const landSubmitted: LandSubmitted = async (ctx, cwd, job) => {
		if (deps.loadError() || ctx.agent.kind !== "main") return;
		const session = sessionFor(ctx);
		if (!acceptedJob(job)) {
			for (const saved of session.landing.values()) {
				if (saved.mode === "remote" && saved.pr === job.pr && saved.repo.toLowerCase() === job.repo.toLowerCase()) {
					setLanding(ctx, session, { mode: "clear", target: saved.target }, true);
				}
			}
			return;
		}
		const handoff = await landing.handoff(cwd, job);
		if (handoff) setLanding(ctx, session, handoff, true);
	};

	const landLocally: LandLocally = async (ctx, number) => {
		if (deps.loadError() || ctx.agent.kind !== "main") return;
		const target = await landing.localTarget(ctx.cwd, number);
		if (target) setLanding(ctx, sessionFor(ctx), { mode: "local", target }, true);
	};

	async function afterPush(action: GitAction, ctx: ExtensionContext, session: Session): Promise<void> {
		if (!action.cwd || !session.landing.size) return;
		const root = await repository(action.cwd);
		for (const [key, handoff] of session.landing) {
			if (handoff.mode !== "remote" || handoff.target.root !== root || !await landing.pushedNewHead(handoff)) continue;
			if (session.landing.get(key) !== handoff) continue;
			setLanding(ctx, session, { mode: "clear", target: handoff.target }, true);
		}
	}

	async function afterMergeStep(root: string | undefined) {
		return root ? (await configOf(root))?.afterMerge : undefined;
	}

	async function requireAfterMerge(action: GitAction, session: Session): Promise<void> {
		const repo = action.cwd ? await repository(action.cwd) : undefined;
		const step = await afterMergeStep(repo);
		if (!repo || !step || !action.cwd || !await pr.mergeMatches(action.args, action.cwd, step.paths)) return;
		const command = shellJoin(step.argv);
		session.book.add({ id: `afterMerge:${repo}`, root: repo, text: `the config's afterMerge step has not exited 0 since the merge; run \`${command}\` in a checkout of ${repo}`,
			status: async () => "unmet" });
	}

	// The step counts in any checkout of the repository: its argv resolves against the checkout it ran in.
	async function satisfied(event: ToolEvent, cwd: string, session: Session): Promise<void> {
		const command = event.input.command ?? "";
		if (ranCommand(command, rolloutStep, cwd)) session.book.satisfy(ROLLOUT_ID);
		const checkout = await repoRoot(cwd);
		const repo = checkout ? await repository(checkout) : undefined;
		const step = await afterMergeStep(repo);
		if (checkout && repo && step && ranCommand(command, { argv: step.argv, root: checkout }, cwd)) session.book.satisfy(`afterMerge:${repo}`);
	}

	async function gitResults(command: string, cwd: string, ctx: ExtensionContext, session: Session, { live, succeeded }: { live: boolean; succeeded: boolean }): Promise<void> {
		for (const action of await gitActions(command, cwd).catch(() => [])) {
			// A push in a compound command can publish a head before a later command fails.
			if (live && /^git push\b/.test(action.command)) await afterPush(action, ctx, session);
			if (!succeeded) continue;
			if (/^gh pr create\b/.test(action.command)) await trackPr(action, ctx, session, live);
			if (/^gh pr merge\b/.test(action.command)) await requireAfterMerge(action, session);
		}
	}

	async function bashResult(event: ToolEvent, ctx: ExtensionContext, session: Session, live = true): Promise<void> {
		const command = event.input.command;
		if (command === undefined || (event.isError && !session.landing.size)) return;
		const cwd = event.input.cwd ?? ctx.cwd;
		if (!event.isError) await satisfied(event, cwd, session);
		await gitResults(command, cwd, ctx, session, { live, succeeded: !event.isError });
	}

	async function addRollout(ctx: ExtensionContext, session: Session): Promise<string> {
		const root = await repoRoot(ctx.cwd);
		const applies = root ? await governed(ctx, root).catch((error: Error) => {
			if (error instanceof OriginError) return error;
			throw error;
		}) : false;
		if (applies instanceof OriginError) return `${unresolvedText(applies.message)} No device rollout obligation was added.`;
		if (!root || !applies) return "Device rollout obligations need an onboarded repository (a valid .agentrails/config.json); none was added.";
		session.book.add({ id: ROLLOUT_ID, root, text: `device rollout was requested; run \`${rolloutCommand}\` until it exits 0`, status: async () => "unmet" });
		return `Device rollout requested: before this work ends, run \`${rolloutCommand}\` until it exits 0.`;
	}

	async function replayResult(call: ReplayCall, id: string, ctx: ExtensionContext, session: Session): Promise<void> {
		if (call.name === "bash") await bashResult(policyEvent({ type: "tool_call", toolName: "bash", toolCallId: id, input: call.input }), ctx, session, false);
		if (call.name === "agentrails" && call.input.rollout) await addRollout(ctx, session);
	}

	async function replayMessage(message: BranchMessage, calls: Map<string, ReplayCall>, ctx: ExtensionContext, session: Session): Promise<void> {
		if (asksRollout(message)) await addRollout(ctx, session);
		if (message.role === "assistant") for (const [id, call] of toolCalls(message)) calls.set(id, call);
		const id = message.toolCallId ?? "";
		const call = message.role === "toolResult" && !message.isError ? calls.get(id) : undefined;
		if (call) await replayResult(call, id, ctx, session);
	}

	// Obligations live in memory: a restarted or resumed session rebuilds them from its branch, in order.
	async function replay(ctx: ExtensionContext, session: Session): Promise<void> {
		session.book = new ObligationBook();
		session.discovered.clear();
		session.landing.clear();
		const calls = new Map<string, ReplayCall>();
		for (const entry of ctx.sessionManager.getBranch()) {
			const parsed = branchEntrySchema.safeParse(entry);
			if (parsed.success) await replayMessage(parsed.data.message, calls, ctx, session);
			const continuation = continuationSchema.safeParse(entry);
			if (continuation.success) session.book.restore(continuation.data.content);
			const saved = landingEntrySchema.safeParse(entry);
			if (saved.success) setLanding(ctx, session, saved.data.data, false);
		}
		const handoffs = [...session.landing.values()].filter((entry): entry is PrHandoff => entry.mode === "remote");
		await Promise.all(handoffs.map(async handoff => {
			if (!await landing.revalidate(handoff)) session.landing.delete(branchKey(handoff.target));
		}));
	}

	async function recordBashSubmit(event: ToolEvent, ctx: ExtensionContext, content: ToolResultEvent["content"]): Promise<void> {
		if (event.isError || !event.input.command) return;
		const output = content[0];
		if (content.length !== 1 || output?.type !== "text") return;
		// OMP appends a wall-time footer to successful Bash results taking at least one second.
		const job = parseJob(output.text.replace(/\r?\n\r?\nWall time: \d+(?:\.\d+)? seconds\s*$/, ""));
		const cwd = event.input.cwd ?? ctx.cwd;
		if (job && await verifiedSubmit(event.input.command, cwd)) await landSubmitted(ctx, cwd, job);
	}

	pi.on("tool_result", async (runtimeEvent, ctx) => {
		const event = policyEvent(runtimeEvent);
		if (deps.loadError() || event.toolName !== "bash") return;
		await bashResult(event, ctx, sessionFor(ctx));
		await recordBashSubmit(event, ctx, runtimeEvent.content ?? []);
	});

	async function checkTurnEnd(ctx: ExtensionContext, session: Session): Promise<StopResult> {
		try {
			for (const [key, handoff] of session.landing) {
				if (handoff.mode !== "remote") continue;
				if (await landing.remote(handoff.target.root) && !await landing.pushedNewHead(handoff)) continue;
				if (session.landing.get(key) !== handoff) continue;
				setLanding(ctx, session, { mode: "clear", target: handoff.target }, true);
			}
			await discoverPr(ctx, session);
			const extra = (await Promise.all(deps.sources.map(source => source(ctx.sessionManager.getSessionId())))).flat();
			const reason = await session.book.turnEnd(extra, root => governed(ctx, root), text => ctx.ui.notify(text, "error"));
			return reason ? { decision: "block" as const, reason } : undefined;
		} catch (error) {
			// Obligations of a repository whose scope is unknown are not dropped: the work cannot end yet.
			if (error instanceof OriginError) return { decision: "block" as const, reason: unresolvedText(error.message) };
			throw error;
		}
	}

	pi.on("session_stop", async (_event, ctx) => {
		if (deps.loadError()) return;
		const session = sessionFor(ctx);
		const check = session.stopCheck ??= checkTurnEnd(ctx, session);
		let timer: ReturnType<typeof setTimeout> | undefined;
		const pending = new Promise<typeof CHECK_PENDING>(resolve => {
			timer = setTimeout(() => resolve(CHECK_PENDING), STOP_CHECK_MS);
		});
		try {
			const result = await Promise.race([check, pending]);
			if (result === CHECK_PENDING) return {
				decision: "block",
				reason: "Agent rails: turn-end checks are still running. Wait 20 seconds and end the turn again. Keep CI and merge pending until babysitting clears.",
			};
			session.stopCheck = undefined;
			return result;
		} catch (error) {
			session.stopCheck = undefined;
			throw error;
		} finally {
			clearTimeout(timer);
		}
	});

	const handoffParams = z.object({ content: z.string().min(1).describe("The handoff: state, decisions, next steps") });
	pi.registerTool({
		name: "handoff",
		label: "Handoff",
		description: "Write a handoff for the next session in this worktree: <worktree root>/HANDOFF.md, excluded from Git. " +
			"The next session here receives it as context and deletes it after its first turn.",
		parameters: handoffParams,
		approval: "write",
		defaultInactive: true,
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			const root = await repoRoot(ctx.cwd);
			const text = !root ? "Agent rails: handoff needs a Git worktree."
				: !await deps.railsOn(ctx, root) ? "Agent rails: handoff needs a repository the rails run for (onboarded with /agentrails onboard)."
				: `Agent rails: handoff written to ${await writeHandoff(pi, root, handoffParams.parse(params).content)}.`;
			return { content: [{ type: "text" as const, text }], details: {} };
		},
	});

	const rails: SessionRails = {
		async gitWriteReason(action, ctx) {
			const { review, reviewError } = sessionFor(ctx);
			if (reviewError) return `Agent rails: could not check the agent-rails extension review at session start (${reviewError}); the owner restarts omp.`;
			if (!review || !action.cwd || await deps.commonDir(action.cwd).catch(() => undefined) !== review.common) return undefined;
			return `Agent rails: the agent-rails extension changed (${review.from} → ${review.to}) since ${review.slug} last acknowledged it; ` +
				"review the change, then call the agentrails tool with acknowledge: true before Git writes.";
		},
		async commitReason(action) {
			return action.cwd ? stagedHandoffReason(pi, action.cwd) : undefined;
		},
		async optInRollout(ctx) {
			return addRollout(ctx, sessionFor(ctx));
		},
		async acknowledge(ctx) {
			const session = sessionFor(ctx);
			if (!session.review) return "Agent rails: no extension change is waiting for acknowledgement.";
			await storeRevision(deps.reviewsPath, session.review.slug, session.review.to);
			const done = `Agent rails: ${session.review.slug} acknowledged agent-rails extension revision ${session.review.to}.`;
			session.review = undefined;
			return done;
		},
		addSource(source) { deps.sources.push(source); },
		landSubmitted,
		landLocally,
		judged, pr,
	};
	return rails;
}

export type { Obligation, ObligationSource, ObligationStatus, ReviewTransport };
export { Approvals, ompJudge, registryDecide, type JudgeTransport } from "./judge.ts";
export { defaultReviewsPath };
export { scopeInputSchema } from "./judged-rails.ts";
