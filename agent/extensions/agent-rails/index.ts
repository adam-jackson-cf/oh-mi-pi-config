import { access, lstat, mkdir, realpath, writeFile } from "node:fs/promises";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import {
	z, type ExtensionAPI, type ExtensionContext,
	type SessionStartEvent, type SessionSwitchEvent, type SessionBranchEvent, type SessionTreeEvent,
} from "@oh-my-pi/pi-coding-agent";
import {
	commonDir, configPathFor, configRoot, mainCheckout, OriginError, originSlug, repoSlug, resolveConfig, unresolvedText,
	type AgentRailsConfig, type ConfigState,
} from "./lib/repo-config.ts";
import {
	SUBPROCESS_TIMEOUT_MS, loadMapping, detailsSchema, policyEvent, absolute, repoRoot,
	paths, pathArguments, gitActions, note, fileErrorSchema,
	codeRunsGit, INDEX_WRITES, commitScopeArgument, activateRailTools,
	recordRead, subagentPathReason, type GitAction, type Mapping, type State, type ToolEvent,
	blockLine, closeEpisodes, coded, insertEntries, openEpisode, RailError, refuse, resolvedLine, storePath,
	type Episode, type LedgerLine, type Refusal,
} from "./lib/rails-runtime.ts";
import {
	PUBLISHES, adminMergeReason, autonomyReason, commitHookReason, configWriteReason, hookBypassReason,
	prCreateBranch, prMerge, prMergeReason, pushedBranches, pushReason, requiredHookReason, routeReason, worktreeReason, type AutonomyApprovals, type DefaultBranches,
} from "./lib/guards.ts";
import {
	Approvals, defaultReviewsPath, ompJudge, registryDecide, scopeInputSchema, sessionRails, type JudgeTransport, type ObligationSource,
	type ReviewTransport,
} from "./lib/session-rails.ts";
import { engineRun } from "./lib/engine-run.ts";
import { registerOwnerSurface } from "./lib/onboarding.ts";
import {
	COMMIT_CHECKS_TIMEOUT_MS, Snapshot, evalReason, pinSettings, protectedPathReason, shellStateReason,
	type Protection,
} from "./lib/trust.ts";

// Harness variables the omp runtime sets for its own commands, and the engine's environment
// (lib/engine-run.ts). Rails strip them from every repo command they run (path check,
// harness checks) so repos never see the harness.
const harnessVariables = ["AGENT", "UV_PROJECT_ENVIRONMENT"];
const ALIAS_DEPTH = 8;
// github tool operations that push, open PRs or move local branches.
const GITHUB_TOOL_WRITES = ["pr_create", "pr_push", "pr_checkout"];
// Characters of a failed commit check's output shown to the agent (the tail, where findings end).
const commitOutputLimit = 8000;
function shellWord(value: string): string {
	return /^[\w@%+=:,./-]+$/.test(value) ? value : `'${value.replaceAll("'", "'\\''")}'`;
}

function porcelainAdditions(stdout: string): Set<string> {
	const added = new Set<string>();
	const records = stdout.split("\0");
	for (let index = 0; index < records.length; index++) {
		const status = (records[index] ?? "").slice(0, 2);
		if (!status) continue;
		if (status === "??" || /[AR]/.test(status)) added.add((records[index] ?? "").slice(3));
		if (status.includes("R") || status.includes("C")) index++;
	}
	return added;
}
async function canonicalCandidates(root: string, canonicalRoot: string, changed: string[]): Promise<string[]> {
	const candidates: string[] = [];
	for (const path of changed) {
		try {
			await lstat(path);
			const canonical = await realpath(path);
			const rel = relative(canonicalRoot, canonical);
			candidates.push(rel === ".." || rel.startsWith("../") || isAbsolute(rel)
				? resolve(canonicalRoot, relative(root, path)) : canonical);
		} catch (error) {
			const parsed = fileErrorSchema.safeParse(error);
			if (!parsed.success || parsed.data.code !== "ENOENT") throw error;
		}
	}
	return [...new Set(candidates)];
}
function headFormatReason(head: string | undefined): Refusal | undefined {
	if (!head) return refuse("merge-head-format", "Agent rails: merge requires --match-head-commit <40-hex verified SHA>");
	if (/[$`]/.test(head)) return refuse("unexpanded-shell", `Agent rails: received unexpanded shell text \`${head}\`; rails check the literal command, so pass the 40-hex SHA itself`);
	if (!/^[0-9a-f]{40}$/.test(head)) return refuse("merge-head-format", `Agent rails: --match-head-commit must be a lowercase 40-hex SHA, got ${head}`);
	return undefined;
}
type ExecApi = Pick<ExtensionAPI, "exec">;
type AgentRailsApi = Pick<ExtensionAPI, "on" | "exec" | "registerCommand" | "registerTool" | "sendUserMessage" | "getActiveTools" | "setActiveTools"> &
	{ pi: Pick<ExtensionAPI["pi"], "settings"> };
const toolReply = (text: string) => ({ content: [{ type: "text" as const, text }], details: {} });
interface ExtensionState extends State {
	pathFailures: Map<string, string[]>;
	// Tool calls seen this session and the open refusal episodes, for the rails ledger.
	calls: number;
	episodes: Episode[];
	// The owner's one-use autonomy approvals the current tool call relies on; consumed only when the call is allowed.
	autonomyUses: string[];
	// Main checkouts whose onboarding the owner started in this session (/agentrails onboard).
	onboarding: Set<string>;
	// Repository roots the rails reached this session, whose origin is recorded for drift checks.
	armed: Set<string>;
}
function fresh(): ExtensionState {
	return {
		reads: new Set(), notes: new Set(), pathFailures: new Map(),
		proposal: [], calls: 0, episodes: [], autonomyUses: [], onboarding: new Set(), armed: new Set(),
	};
}
// A rebuilt session state keeps the path failures, call count, open ledger episodes, onboarding and armed roots.
function carried(previous: ExtensionState | undefined): ExtensionState {
	const state = fresh();
	if (!previous) return state;
	return {
		...state, pathFailures: previous.pathFailures, calls: previous.calls, episodes: previous.episodes,
		onboarding: previous.onboarding, armed: previous.armed,
	};
}
type PathOrigin = { code: "path-check" | "handoff-path-check"; tool: string };
// The subject of a Git action for matching a refusal to a later passing call: `git <verb>` or `gh <group> <verb>`.
function gitVerb(command: string): string {
	return command.split(" ").slice(0, command.startsWith("gh ") ? 3 : 2).join(" ");
}
function toolCwd(event: ToolEvent, ctx: ExtensionContext): string {
	return absolute(event.input.cwd ?? ctx.cwd, ctx.cwd) ?? ctx.cwd;
}
// What a call acts on, to match a refusal with a later passing call: its Git verbs, its edit targets
// or its tool name. Without a mapping (rails.yml failed to load) the subject is the tool name; a
// command the rails cannot parse has no subject, so its refusal never resolves.
async function callSubjects(map: Mapping | undefined, event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Promise<string[]> {
	if (!map) return [event.toolName];
	if (event.toolName === "bash" && event.input.command !== undefined) {
		const actions = await gitActions(event.input.command, toolCwd(event, ctx)).catch((): GitAction[] => []);
		return actions.map(action => gitVerb(action.command));
	}
	if (!map.editTools.includes(event.toolName)) return [event.toolName];
	return event.input.path === map.resolveDevice ? state.proposal : paths(event, map, ctx.cwd);
}
type LedgerScope = { repo: string | null };
type ScopeAt = (cwd: string) => Promise<LedgerScope>;
const HANDOFF = ["session_stop"];
// The rails outcome ledger (lib/rails-ledger.ts): rail_events rows in the decision store for one
// extension instance. A failed write never changes a decision; it is noted for the session.
class RailsLedger {
	readonly file: string;
	readonly scopeAt: ScopeAt;
	constructor(file: string, scopeAt: ScopeAt) {
		this.file = file;
		this.scopeAt = scopeAt;
	}
	// Writes rows with the time, session, and the repository at cwd.
	async write(ctx: ExtensionContext, state: ExtensionState, cwd: string, lines: LedgerLine[]): Promise<void> {
		if (!lines.length) return;
		try {
			const { repo } = await this.scopeAt(cwd);
			const ts = new Date().toISOString();
			const session = ctx.sessionManager.getSessionId();
			insertEntries(this.file, lines.map(line => ({ ts, session, repo, ...line })));
		} catch (error) {
			note(state, ctx, `Agent rails: cannot write the rails ledger ${this.file}: ${String(error)}`);
		}
	}
	// A tool call's decision: a refusal opens or extends an episode; a pass resolves the episodes it satisfies.
	async call(map: Mapping | undefined, event: ToolEvent, ctx: ExtensionContext, state: ExtensionState, refusal: Refusal | undefined): Promise<void> {
		if (!refusal && !state.episodes.length) return;
		const subjects = await callSubjects(map, event, ctx, state);
		if (refusal) openEpisode(state.episodes, { code: refusal.code, tool: event.toolName, subjects, call: state.calls });
		const lines = refusal ? [blockLine("block", event.toolName, refusal)] : closeEpisodes(state.episodes, subjects, state.calls).map(resolvedLine);
		await this.write(ctx, state, toolCwd(event, ctx), lines);
	}
	// A path check's outcome for root: a failure opens an episode and becomes a refusal; a pass resolves the root's episodes.
	async path(ctx: ExtensionContext, state: ExtensionState, root: string, origin: PathOrigin, error: string | undefined): Promise<Refusal | undefined> {
		const subjects = [`path-check:${root}`];
		if (error) {
			openEpisode(state.episodes, { code: origin.code, tool: origin.tool, subjects, call: state.calls });
			return refuse(origin.code, error, `Agent rails: path check failed in ${root}`);
		}
		await this.write(ctx, state, root, closeEpisodes(state.episodes, subjects, state.calls).map(resolvedLine));
		return undefined;
	}
	// A handoff's refusals; a handoff that passes resolves the earlier handoff refusals.
	async handoff(ctx: ExtensionContext, state: ExtensionState, refusals: Refusal[]): Promise<void> {
		for (const refusal of refusals) {
			if (refusal.code !== "handoff-path-check") openEpisode(state.episodes, { code: refusal.code, tool: "session_stop", subjects: HANDOFF, call: state.calls });
		}
		const lines = refusals.length ? refusals.map(refusal => blockLine("block", "session_stop", refusal)) : closeEpisodes(state.episodes, HANDOFF, state.calls).map(resolvedLine);
		await this.write(ctx, state, ctx.cwd, lines);
	}
}
// One bash call as the rails saw it: every git/gh action and every executable it runs.
type BashCall = { actions: GitAction[]; executables: string[] };
const COMMIT_COMPANIONS = ["cd", "pushd", "popd", "true"];
const COMMIT_FORM = "Allowed form: git add <paths> (or -A) in one bash call, then git commit -m \"<message>\" alone in the next.";
const READ_ONLY_GIT = /^git (?:status|diff|log|show|rev-parse)\b/;
// The harness checks: guardrails run from the harness's own engine project (never installed
// into the repo), over the staged diff, with the repo's .agentrails/config.json as config. Rails
// append `--repo <worktree>`; the engine finds the main checkout's config itself.
const guardrailsProject = join(import.meta.dir, "engine");
const defaultGuardrailsCommand = engineRun(guardrailsProject, ["guardrails", "check"]);
const harnessPathCommand = engineRun(guardrailsProject, ["guardrails", "path-check"]);
const defaultConfigCheckCommand = engineRun(guardrailsProject, ["guardrails", "config-check"]);
// The code-index proposers embed definitions with the pinned model, so they run with the index extra.
const defaultIndexCommand = engineRun(guardrailsProject, ["--quiet", "guardrails"], ["index"]);
// The judgment registry (lib/rails_kernel.py) as the rails call it: questions, then record.
const defaultDecideCommand = engineRun(guardrailsProject, ["python", join(import.meta.dir, "lib", "decide.py")]);
const harnessOnlyNote =
	"Harness check settings come from .agentrails/config.json; the owner changes them through the " +
	"setup-repo-proofs writer. If a repo control already enforces a failing rule, do not reshape repo code to " +
	"the harness copy: report it to the owner, who can give the rule to the repo control (checkers.check.repo). " +
	"A finding in a touched file is fixed now, however old; one that cannot be fixed in this change needs the owner's " +
	"exceptions entry {rule, path, reason} in .agentrails/config.json, so ask the owner for it.";

async function gitValue(pi: ExecApi, cwd: string, args: string[]): Promise<string> {
	const result = await pi.exec("git", args, { cwd, timeout: SUBPROCESS_TIMEOUT_MS });
	if (result.code !== 0 || result.killed || !result.stdout.trim()) throw new Error(`cannot resolve Git scope: ${result.stderr}`);
	return result.stdout.trim();
}
function repoExec(pi: ExecApi, argv: string[], cwd: string, timeout?: number) {
	return pi.exec("env", [...harnessVariables.flatMap(name => ["-u", name]), "--", ...argv], timeout === undefined ? { cwd } : { cwd, timeout });
}
async function statusAdditions(pi: ExecApi, canonicalRoot: string): Promise<Set<string>> {
	const status = await pi.exec("git", ["status", "--porcelain=v1", "-z", "--untracked-files=all"], { cwd: canonicalRoot, timeout: SUBPROCESS_TIMEOUT_MS });
	if (status.code !== 0 || status.killed) {
		throw new Error(`git status failed${status.killed ? " (killed)" : ` (exit ${status.code})`}: ${status.stderr || status.stdout}`.trim());
	}
	return porcelainAdditions(status.stdout);
}
function proposalOnly(map: Mapping, event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): boolean {
	if (event.toolName === "ast_edit" && event.details.applied !== true) {
		state.proposal = event.details.files?.flatMap(path => absolute(path, ctx.cwd) ?? []) ?? [];
		return true;
	}
	if (event.toolName === "write" && event.input.path === map.rejectDevice) {
		state.proposal = [];
		return true;
	}
	return false;
}
function editedPaths(map: Mapping, event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): string[] {
	if (event.toolName !== "write" || event.input.path !== map.resolveDevice) return paths(event, map, ctx.cwd);
	state.proposal = [];
	const { applied, files } = event.details;
	return applied === true && files ? files.flatMap(path => absolute(path, ctx.cwd) ?? []) : [];
}
async function groupByRoot(changed: string[]): Promise<Map<string, string[]>> {
	const groups = new Map<string, string[]>();
	for (const path of changed) {
		const root = await repoRoot(path);
		if (!root) continue;
		groups.set(root, [...(groups.get(root) ?? []), path]);
	}
	return groups;
}
/** Why a config state is not one the rails can run: the engine's problems, or why it could not be resolved. */
function configFault(state: Exclude<ConfigState, { kind: "ok" | "missing" }>): string {
	return state.kind === "invalid"
		? `the agent-rails config ${state.path} is invalid: ${state.problems.join("; ")}`
		: `cannot resolve this repository's agent-rails config: ${state.reason}`;
}
/**
 * What the rails run for a directory (railsScope). The rails are opt-in per repository.
 * outside: no Git repository, no GitHub origin, or no .agentrails/config.json and no onboarding in
 * this session, so no rail runs for it. unresolved: the config cannot be resolved, so git and gh
 * writes are refused. invalid: a config the engine rejected, so ordinary work is refused until the
 * owner fixes it. onboarding: the owner runs /agentrails onboard in this session. governed: a config
 * the engine accepted; every rail runs, gated by its gates and autonomy.
 */
type RailsScope =
	| { kind: "outside" }
	| { kind: "unresolved"; reason: string }
	| { kind: "invalid"; slug: string; problems: string[] }
	| { kind: "onboarding"; slug: string; main: string }
	| { kind: "governed"; config: AgentRailsConfig; main: string };
type Invalid = Extract<RailsScope, { kind: "invalid" }>;
function invalidRefusal(scope: Invalid): Refusal {
	return refuse("config-invalid",
		`Agent rails: ${scope.slug} is not onboarded (invalid: ${scope.problems.join("; ")}). Ask the owner to run /agentrails onboard; it runs ` +
		"setup-repo-proofs and test-guidance, then a short Q&A that writes .agentrails/config.json.",
		`Agent rails: ${scope.slug} is not onboarded (invalid).`);
}
// A commit, push, PR or merge in a repository whose config is invalid, once the fixed guards passed it.
const onboardingReason = (scope: RailsScope): Refusal | undefined => scope.kind === "invalid" ? invalidRefusal(scope) : undefined;
// A merge before the repository is governed: refused while its config is invalid, and while the owner
// onboards it, since the owner merges its bootstrap PR.
const onboardingMergeReason = (scope: RailsScope): Refusal | undefined => scope.kind === "onboarding"
	? refuse("onboarding-merge", `Agent rails: ${scope.slug} is onboarding, so gh pr merge is refused: the owner merges the bootstrap PR.`)
	: onboardingReason(scope);
// The shape of a gh pr merge, checked before any scope: no --admin, known flags, one PR and one 40-hex --match-head-commit.
function mergeFormatReason(args: string[]): Refusal | undefined {
	const merge = prMerge(args);
	return adminMergeReason(args) ?? prMergeReason(merge) ?? headFormatReason(merge.heads[0]);
}
const unresolvedRefusal = (reason: string): Refusal => refuse("config-unresolved", unresolvedText(reason));
// The agent-rails config of the repository holding cwd, re-read (and engine-checked once per content) on every action.
function configAt(pi: ExecApi, cwd: string): Promise<ConfigState> {
	return resolveConfig(pi, guardrailsProject, cwd);
}
// The config publishing and merges run under: none for an unconfigured repository; an invalid or
// unresolvable config refuses the action.
async function publishConfig(pi: ExecApi, cwd: string): Promise<AgentRailsConfig | undefined> {
	const root = await repoRoot(cwd);
	if (!root) throw new Error("publishing requires a validated local Git repository");
	const state = await configAt(pi, root);
	if (state.kind === "ok") return state.config;
	if (state.kind === "missing" || state.kind === "outside") return undefined;
	throw new RailError(state.kind === "invalid" ? "config-invalid" : "config-unresolved", configFault(state));
}
// The config of a repository whose rails run, when the engine accepted it; undefined for any other state.
async function acceptedConfig(pi: ExecApi, root: string): Promise<AgentRailsConfig | undefined> {
	const state = await configAt(pi, root);
	return state.kind === "ok" ? state.config : undefined;
}
// The repo config's autonomy.branch for each branch a git push sends, once pushReason passed it.
async function branchAutonomyReason(pi: ExecApi, action: GitAction, config: AgentRailsConfig | undefined, approved: AutonomyApprovals): Promise<Refusal | undefined> {
	if (!action.cwd || config?.autonomy.branch !== "ask") return undefined;
	const cwd = action.cwd;
	for (const branch of await pushedBranches(pi, cwd, action.args)) {
		const reason = autonomyReason({ action: "branch", subject: branch }, config, approved);
		if (reason) return reason;
	}
	return undefined;
}
type SessionCache = { builtins?: Promise<Set<string>> };
// Git's own commands (built-ins and the scripts it ships), plus git-lfs: any other subcommand is an
// alias the rails expand or an external program they refuse.
async function gitBuiltins(pi: ExecApi, cache: SessionCache, cwd: string): Promise<Set<string>> {
	cache.builtins ??= gitValue(pi, cwd, ["--list-cmds=builtins,main"]).then(text => new Set([...text.split("\n"), "lfs"]));
	return cache.builtins;
}
async function aliasActions(pi: ExecApi, cache: SessionCache, action: GitAction): Promise<GitAction[] | undefined> {
	const [name, ...rest] = action.args;
	if (!action.cwd || !action.command.startsWith("git ") || !name || name.startsWith("-")) return undefined;
	if ((await gitBuiltins(pi, cache, action.cwd)).has(name)) return undefined;
	const result = await pi.exec("git", ["config", "--get", `alias.${name}`], { cwd: action.cwd, timeout: SUBPROCESS_TIMEOUT_MS });
	if (result.killed) throw new Error(`git config --get alias.${name} was killed`);
	const expansion = result.code === 0 ? result.stdout.trim() : "";
	if (!expansion) throw new RailError("git-external-command", `git ${name} is neither a Git command nor an alias; external git-* programs run outside the rails`);
	const words = rest.map(shellWord).join(" ");
	if (expansion.startsWith("!")) return gitActions(`${expansion.slice(1)} ${words}`, action.cwd);
	const config = action.config.map(entry => `-c ${shellWord(entry)}`).join(" ");
	return gitActions(`git ${config} ${expansion} ${words}`, action.cwd);
}
async function subagentReason(map: Mapping, event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Promise<Refusal | undefined> {
	if (!map.editTools.includes(event.toolName) || ctx.agent.kind === "main") return undefined;
	return subagentPathReason([...pathArguments(event, map), ...(event.input.path === map.resolveDevice ? state.proposal : [])]);
}
function commitFailure(root: string, result: { code: number; killed?: boolean; stdout: string; stderr: string }, log: string): Refusal {
	if (result.killed) return refuse("harness-checks", `Agent rails: harness checks (guardrails) did not finish within the commit rail's ${COMMIT_CHECKS_TIMEOUT_MS / 1000}s budget in ${root}; resolve the timeout, then commit again.`);
	const output = `${result.stdout}\n${result.stderr}`.trim();
	const failed = `Agent rails: harness checks (guardrails) failed in ${root} (exit ${result.code})`;
	const shown = output.length > commitOutputLimit ? `…${output.slice(-commitOutputLimit)}` : output;
	return refuse("harness-checks", `${failed}; the failing step is at the end; full output: ${log}\n` +
		`fix every finding in the repo, then commit again:\n${shown}\n${harnessOnlyNote}`, failed);
}
const mergedOutput = (argv: string[]) => ["sh", "-c", 'exec "$@" 2>&1', "sh", ...argv];
// A GitHub token in a command lets any program call the API outside the rails.
function tokenReason(command: string): Refusal | undefined {
	return /\$\{?(?:GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN)\b/.test(command)
		? refuse("github-token", "Agent rails: commands may not read the GitHub token; use gh and git directly so the rails check them.")
		: undefined;
}
type Trust = { snapshot: Snapshot; defaults: DefaultBranches; protection: Protection };
// The checks run before the command, so a commit must be the bash call's only change.
function committedTreeReason(action: GitAction, root: string, call: BashCall): Refusal | undefined {
	const others = call.actions.filter(other => other !== action && !READ_ONLY_GIT.test(other.command));
	const commands = call.executables.filter(command => command !== "git" && !COMMIT_COMPANIONS.includes(command));
	return others.length || commands.length
		? refuse("commit-alone", `Agent rails: run git commit in ${root} as its own bash command (stage in an earlier call) so the commit checks see the tree being committed. ${COMMIT_FORM}`)
		: undefined;
}
// commands.commit runs on the working tree, so it must match what git commit records.
async function unstagedReason(pi: ExecApi, action: GitAction, root: string): Promise<Refusal | undefined> {
	if (action.args.slice(1).some(arg => arg === "--all" || /^-[^-]*a/.test(arg))) return undefined;
	const diff = await pi.exec("git", ["diff", "--name-only"], { cwd: root, timeout: SUBPROCESS_TIMEOUT_MS });
	if (diff.code !== 0 || diff.killed) throw new Error(`git diff failed: ${diff.stderr}`);
	return diff.stdout.trim()
		? refuse("commit-unstaged", `Agent rails: unstaged changes in ${root} would reach the commit checks but not the commit; stage or stash them first:\n${diff.stdout.trim()}`,
			`Agent rails: unstaged changes in ${root} would reach the commit checks but not the commit; stage or stash them first.`)
		: undefined;
}
function evalToolReason(trust: Trust, event: ToolEvent): Refusal | undefined {
	return event.toolName === "eval" ? coded("eval-refused", evalReason(event.input.code ?? "", trust.protection)) : undefined;
}
function protectedEditReason(guard: { map: Mapping | undefined; protection: Protection; storeOnly: boolean }, event: ToolEvent, cwd: string, state: ExtensionState): Refusal | undefined {
	const { map, protection, storeOnly } = guard;
	if (!map?.editTools.includes(event.toolName)) return undefined;
	const targets = [...paths(event, map, cwd), ...(event.input.path === map.resolveDevice ? state.proposal : [])];
	for (const target of targets) {
		const reason = coded("protected-path", protectedPathReason(target, protection, storeOnly));
		if (reason) return reason;
	}
	return undefined;
}
function toolPolicyError(error: Error): Refusal {
	return error instanceof OriginError ? unresolvedRefusal(error.message)
		: refuse(error instanceof RailError ? error.code : "policy-error", `Agent rails: policy could not be evaluated: ${String(error)}`);
}
// The rail state a session trusts: each reached repository's origin. The repo's agent-rails config is
// not snapshotted: agents cannot write it, and the rails re-read it on every action. Whether it was
// captured; notify is given at session start only, where an unreadable origin refuses until a restart.
// Reached later, an unreadable origin is left uncaptured so the next call retries it.
async function captureState(snapshot: Snapshot, cwd: string, notify?: (text: string, level: "error") => void): Promise<boolean> {
	const root = await repoRoot(cwd);
	if (!root) return true;
	const key = `the origin remote of ${root}`;
	const read = async () => `${await repoSlug(root)}`;
	try { await snapshot.capture(key, read); return true; }
	catch (error) {
		if (!(error instanceof OriginError)) throw error;
		if (!notify) return false;
		// No trusted origin: later git and gh actions are refused until the owner restarts omp.
		snapshot.unread(key, read, error.message);
		notify(`Agent rails: could not read ${key} at session start (${error.message}); git and gh actions are refused until the owner restarts omp.`, "error");
		return true;
	}
}
async function driftOutcome(snapshot: Snapshot): Promise<{ reason?: Refusal | undefined; unresolved?: OriginError | undefined }> {
	try { return { reason: coded("rail-state-drift", await snapshot.driftReason()) }; }
	catch (error) {
		if (error instanceof OriginError) return { unresolved: error };
		throw error;
	}
}
function notedUnresolved(reason: Refusal | undefined, unresolved: OriginError | undefined, state: ExtensionState, ctx: ExtensionContext): Refusal | undefined {
	if (!reason && unresolved) note(state, ctx, unresolvedText(unresolved.message));
	return reason;
}
function mergeAloneReason(actions: GitAction[], executables: string[]): Refusal | undefined {
	const companions = executables.filter(name => !["cd", "pushd", "popd"].includes(name));
	return (actions.length > 1 || companions.length > 1) && actions.some(action =>
		/^gh pr merge\b/.test(action.command) && (actions.length > 1 || !mergeFormatReason(action.args)))
		? refuse("merge-alone", "Agent rails: run gh pr merge as its own bash command, so the head the rails check is the head gh merges.")
		: undefined;
}
// unresolved: the origin remote could not be read for this bash call, so every git or gh write in it is refused.
type Step = { action: GitAction; staged: boolean; unresolved?: OriginError | undefined };
// The staged checks (handoff, commit checks, implementation-integrity) read the index before the command runs,
// so the committed tree must be that index.
function committedIndexReason(step: Step, scope: RailsScope): Refusal | undefined {
	if (step.staged) return refuse("commit-after-staging", `Agent rails: run git commit in a command of its own after staging; the rails check the index as it is before the command runs. ${COMMIT_FORM}`);
	const argument = scope.kind === "governed" ? commitScopeArgument(step.action.args) : undefined;
	return argument === undefined ? undefined
		: refuse("commit-scope", `Agent rails: commits commit the staged index only, which the commit checks see; stage with git add, then run git commit without -a, -i, -o, -p or paths (got ${argument}). ${COMMIT_FORM}`);
}
// Git writes through tools other than bash cannot be checked: eval code that starts git or gh, github tool writes.
function otherToolReason(event: ToolEvent): Refusal | undefined {
	if (event.toolName === "eval" && event.input.code !== undefined && codeRunsGit(event.input.code)) {
		return refuse("eval-git", "Agent rails: eval code that runs git or gh cannot be checked; run Git and GitHub commands through bash.");
	}
	if (event.toolName === "github" && GITHUB_TOOL_WRITES.includes(event.input.op ?? "")) {
		return refuse("github-tool-write", `Agent rails: the github tool's ${event.input.op} writes outside the Git rails; run git or gh through bash.`);
	}
	return undefined;
}

type AgentRailsOptions = {
	configPath: string; configRoot: string; guardrailsCommand: string[]; guardrailsConfigCheckCommand: string[];
	guardrailsIndexCommand: string[]; guardrailsStructureCommand: string[];
	reviewTransport: ReviewTransport | undefined;
	ompCommand: string[]; extensionDir: string; reviewsPath: string; obligationSources: ObligationSource[];
	/** The decision store the rails ledger writes (lib/rails-ledger.ts); never a repository. */
	storePath: string;
	decideCommand: string[];
	/** The judge transport for judged rails; omp's judge role unless a test stubs it. */
	judge: ((ctx: ExtensionContext) => JudgeTransport) | undefined;
};
function defaultOptions(): AgentRailsOptions {
	return {
		configPath: join(import.meta.dir, "rails.yml"),
		configRoot: configRoot(),
		guardrailsCommand: defaultGuardrailsCommand,
		guardrailsConfigCheckCommand: defaultConfigCheckCommand,
		guardrailsIndexCommand: defaultIndexCommand,
		guardrailsStructureCommand: engineRun(guardrailsProject, ["--quiet", "guardrails"]),
		reviewTransport: undefined,
		ompCommand: ["omp"],
		extensionDir: import.meta.dir,
		// The omp agent dir, by the same rule as the judgment call log; never a repository.
		reviewsPath: defaultReviewsPath(),
		storePath: storePath(),
		obligationSources: [],
		decideCommand: defaultDecideCommand,
		judge: undefined,
	};
}

export default function agentRails(pi: AgentRailsApi, options: Partial<AgentRailsOptions> = {}): void {
	const {
		configPath, guardrailsCommand, guardrailsConfigCheckCommand, guardrailsIndexCommand, guardrailsStructureCommand, reviewTransport, ompCommand, extensionDir,
		reviewsPath, obligationSources, decideCommand, judge, ...locations
	}: AgentRailsOptions = { ...defaultOptions(), ...options };
	// A ledger row's repository at cwd; one that cannot be resolved (no origin) is recorded as null.
	const ledger = new RailsLedger(locations.storePath, async cwd => {
		const root = await repoRoot(cwd).catch(() => undefined);
		return { repo: root ? await repoSlug(root).catch(() => null) : null };
	}), states = new Map<string, ExtensionState>(), session: SessionCache = {}, approvals = new Approvals(), trust: Trust = {
		snapshot: new Snapshot(), defaults: new Map(),
		protection: {
			reviewsFile: reviewsPath, storeFile: locations.storePath, extensionDir: dirname(configPath),
			harnessConfig: resolve(dirname(configPath), "../../config.yml"),
		},
	};
	let map: Mapping;
	let loadError: string | undefined;
	try {
		map = loadMapping(configPath);
	} catch (error) {
		loadError = `Agent rails: cannot load rails.yml: ${String(error)}`;
	}
	const stateFor = (ctx: Pick<ExtensionContext, "sessionManager">) => {
		const id = ctx.sessionManager.getSessionId();
		let state = states.get(id);
		if (!state) {
			state = fresh();
			states.set(id, state);
		}
		return state;
	};
	const autonomyApprovals = (ctx: ExtensionContext, state: ExtensionState): AutonomyApprovals => ({
		has: key => approvals.has(ctx.sessionManager.getSessionId(), key),
		use: key => { state.autonomyUses.push(key); },
	});
	const sessionRail = sessionRails(pi, {
		configRoot: locations.configRoot, extensionDir, reviewsPath, sources: [...obligationSources],
		commonDir: cwd => commonDir(pi, cwd),
		decide: registryDecide(pi, decideCommand, judge ?? ompJudge(pi.pi.settings)),
		approvals,
		askFirst: part => !loadError && new RegExp(map.askFirstCommand).test(part),
		governed: async (ctx, cwd) => {
			const scope = await railsScope(ctx, cwd);
			if (scope.kind === "unresolved") throw new OriginError(scope.reason);
			return scope.kind === "governed";
		},
		railsOn: (ctx, cwd) => railsOn(ctx, cwd),
		inGitRepo: async cwd => await repoRoot(cwd) !== undefined,
		configOf: root => acceptedConfig(pi, root),
		prConfigOf: root => publishConfig(pi, root),
		reviewTransport,
		storePath: locations.storePath,
		repoRun: (argv, cwd, timeout) => repoExec(pi, argv, cwd, timeout),
		checks: { config: guardrailsConfigCheckCommand, check: guardrailsCommand, index: guardrailsIndexCommand, structure: guardrailsStructureCommand },
		loadError: () => loadError,
	});
	// The owner's surface for the repo config: /agentrails, the agentrails_config tool and the $approve/$revoke lines.
	registerOwnerSurface(pi, {
		check: { argv: defaultConfigCheckCommand }, review: { argv: engineRun(guardrailsProject, ["guardrails", "shadow-review"]) },
		engineDir: guardrailsProject, skillsDir: join(import.meta.dir, "skills"), session: stateFor,
	});
	// The rails' scope for the repository holding cwd: the config state, and onboarding in progress in this session.
	async function railsScope(ctx: ExtensionContext, cwd: string): Promise<RailsScope> {
		const state = await configAt(pi, cwd);
		if (state.kind === "outside") return { kind: "outside" };
		if (state.kind === "unresolved") return { kind: "unresolved", reason: state.reason };
		if (state.kind === "ok") return { kind: "governed", config: state.config, main: state.main };
		return unconfiguredScope(ctx, state);
	}
	// A missing or invalid config: outside the rails when missing and not onboarding (opt-in), else onboarding or invalid.
	async function unconfiguredScope(ctx: ExtensionContext, state: Extract<ConfigState, { kind: "missing" | "invalid" }>): Promise<RailsScope> {
		const onboarding = stateFor(ctx).onboarding.has(state.main);
		if (state.kind === "missing" && !onboarding) return { kind: "outside" };
		let slug: string | null;
		try { slug = await originSlug(pi, state.main); }
		catch (error) { return { kind: "unresolved", reason: error instanceof Error ? error.message : String(error) }; }
		if (slug === null) return { kind: "unresolved", reason: `${state.main} lost its GitHub origin remote` };
		if (onboarding) return { kind: "onboarding", slug, main: state.main };
		return state.kind === "invalid" ? { kind: "invalid", slug, problems: state.problems } : { kind: "outside" };
	}
	// Whether any rail runs for the repository holding cwd: its main checkout has .agentrails/config.json
	// (valid or not, whatever its origin), the owner is onboarding it in this session, or its scope cannot
	// be resolved (so git and gh writes refuse). A config with no GitHub origin runs the fixed guards.
	async function railsOn(ctx: ExtensionContext, cwd: string): Promise<boolean> {
		if ((await railsScope(ctx, cwd)).kind !== "outside") return true;
		const main = await mainCheckout(pi, cwd).catch(() => undefined);
		return main !== undefined && await access(configPathFor(main)).then(() => true, () => false);
	}
	// The repositories the rails run for that a tool call touches: its cwd, its path targets and the cwd
	// of each git or gh action it runs. "unknown" when an action's cwd cannot be resolved. A call that
	// touches none passes untouched: no rail, no ledger row.
	async function callReach(event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Promise<string[] | "unknown"> {
		const cwd = toolCwd(event, ctx);
		const places = [cwd];
		if (!loadError) {
			places.push(...paths(event, map, ctx.cwd));
			if (event.input.path === map.resolveDevice) places.push(...state.proposal);
		}
		if (event.toolName === "bash" && event.input.command !== undefined) {
			const actions = await gitActions(event.input.command, cwd).catch((): GitAction[] => []);
			// An action whose cwd the scan cannot resolve may target any repository: the rails check it.
			if (actions.some(action => !action.cwd)) return "unknown";
			places.push(...actions.flatMap(action => action.cwd ?? []));
		}
		const roots = new Set<string>();
		for (const place of places) {
			const root = await repoRoot(place).catch(() => undefined);
			if (root) roots.add(root);
		}
		const reached: string[] = [];
		for (const root of roots) if (await railsOn(ctx, root)) reached.push(root);
		return reached;
	}
	// Rail state is armed the first time the rails reach a repository, whichever repository the session
	// started in: the rails' tools, the pinned omp settings, and each reached repository's origin for drift checks.
	async function armRails(ctx: ExtensionContext, roots: string[], atStart: boolean): Promise<void> {
		await activateRailTools(pi);
		pinSettings(pi.pi.settings);
		const { armed } = stateFor(ctx);
		for (const root of roots) {
			if (!atStart && armed.has(root)) continue;
			if (await captureState(trust.snapshot, root, atStart ? (text, level) => ctx.ui.notify(text, level) : undefined)) armed.add(root);
		}
	}
	// Whether the rails run for a tool call, arming them for each repository it reaches.
	async function reachesRails(event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Promise<boolean> {
		const reach = await callReach(event, ctx, state).catch((): "unknown" => "unknown");
		if (reach !== "unknown" && !reach.length) return false;
		if (!loadError) await armRails(ctx, reach === "unknown" ? [] : reach, false);
		return true;
	}
	// For actions that write nothing through git or gh: an unresolved scope is noted, and the action
	// goes on under the fixed guards. Git and gh writes refuse it instead.
	async function notedScope(ctx: ExtensionContext, cwd: string): Promise<RailsScope> {
		const scope = await railsScope(ctx, cwd);
		if (scope.kind === "unresolved") note(stateFor(ctx), ctx, unresolvedText(scope.reason));
		return scope;
	}
	// The refusal for an edit target inside a repository whose config is invalid.
	async function onboardingEditReason(event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Promise<Refusal | undefined> {
		if (!map.editTools.includes(event.toolName)) return undefined;
		const targets = event.input.path === map.resolveDevice ? state.proposal : paths(event, map, ctx.cwd);
		for (const path of targets) {
			const root = await repoRoot(path);
			const scope = root ? await notedScope(ctx, root) : undefined;
			if (scope?.kind === "invalid") return invalidRefusal(scope);
		}
		return undefined;
	}
	// The refusal for an askFirst command run inside a repository whose config is invalid.
	async function onboardingAskFirstReason(event: ToolEvent, ctx: ExtensionContext): Promise<Refusal | undefined> {
		const cwd = event.input.cwd ?? ctx.cwd;
		if (!await sessionRail.judged.askFirstCommand(event, cwd)) return undefined;
		const root = await repoRoot(absolute(cwd, ctx.cwd) ?? ctx.cwd);
		const scope = root ? await notedScope(ctx, root) : undefined;
		return scope?.kind === "invalid" ? invalidRefusal(scope) : undefined;
	}
	async function runPathCheck(canonicalRoot: string, changed: string[]): Promise<void> {
		const result = await repoExec(pi, [...harnessPathCommand, "--repo", canonicalRoot, "--event", "edit", ...changed], canonicalRoot, SUBPROCESS_TIMEOUT_MS);
		if (result.code !== 0 || result.killed) throw new Error(`${result.stdout}\n${result.stderr}`.trim());
	}
	async function checkPaths(root: string, changed: string[], state: ExtensionState): Promise<string | undefined> {
		let pending = changed;
		try {
			const canonicalRoot = await realpath(root);
			pending = await canonicalCandidates(root, canonicalRoot, pending);
			const added = await statusAdditions(pi, canonicalRoot);
			pending = pending.filter(path => added.has(relative(canonicalRoot, path)));
			if (pending.length) await runPathCheck(canonicalRoot, pending);
			state.pathFailures.delete(root);
			return undefined;
		} catch (error) {
			state.pathFailures.set(root, pending);
			return `Agent rails: path check failed in ${root}: ${String(error)}`;
		}
	}
	// gates.pathCheck runs the staged path check; gates.commitChecks runs the harness checks.
	async function commitChecksReason(root: string, config: AgentRailsConfig): Promise<Refusal | undefined> {
		const { gates } = config;
		if (gates.pathCheck) {
			const pathResult = await repoExec(pi, [...harnessPathCommand, "--repo", root, "--event", "staged"], root, SUBPROCESS_TIMEOUT_MS);
			if (pathResult.code !== 0 || pathResult.killed) {
				return refuse("staged-path-check", `Agent rails: staged path check failed in ${root}: ${pathResult.stdout}\n${pathResult.stderr}\nFix the findings, then commit again.`,
					`Agent rails: staged path check failed in ${root}`);
			}
		}
		if (!gates.commitChecks) return undefined;
		const argv = [...guardrailsCommand, "--repo", root];
		const result = await repoExec(pi, mergedOutput(argv), root, COMMIT_CHECKS_TIMEOUT_MS);
		if (result.code === 0 && !result.killed) return undefined;
		const log = join(await commonDir(pi, root), "agent-rails", "harness-checks.log");
		await mkdir(dirname(log), { recursive: true });
		await writeFile(log, `${result.stdout}\n${result.stderr}`);
		return commitFailure(root, result, log);
	}
	async function checkGroups(groups: Map<string, string[]>, ctx: ExtensionContext, state: ExtensionState, tool: string): Promise<Refusal[]> {
		const errors: Refusal[] = [];
		for (const [root, changedPaths] of groups) {
			const scope = await notedScope(ctx, root);
			if (scope.kind !== "governed") continue;
			if (!scope.config.gates.pathCheck) {
				state.pathFailures.delete(root);
				continue;
			}
			const pending = [...new Set([...(state.pathFailures.get(root) ?? []), ...changedPaths])];
			const error = await ledger.path(ctx, state, root, { code: "path-check", tool }, await checkPaths(root, pending, state));
			if (!error) continue;
			errors.push(error);
			await ledger.write(ctx, state, root, [blockLine("context", tool, error)]);
		}
		return errors;
	}
	async function recordResult(event: ToolEvent, ctx: ExtensionContext, state: ExtensionState, runCheck: boolean) {
		recordRead(event, state);
		if (event.isError || proposalOnly(map, event, ctx, state) || !map.editTools.includes(event.toolName)) return undefined;
		const groups = await groupByRoot(editedPaths(map, event, ctx, state));
		const errors = runCheck ? await checkGroups(groups, ctx, state, event.toolName) : [];
		return errors.length ? { additionalContext: errors.map(error => error.reason).join("\n") } : undefined;
	}
	async function replayEntry(entry: ReturnType<ExtensionContext["sessionManager"]["getBranch"]>[number], calls: Map<string, ToolEvent>, ctx: ExtensionContext, state: ExtensionState): Promise<void> {
		if (entry.type === "compaction") { state.reads.clear(); return; }
		if (entry.type !== "message") return;
		const message = entry.message;
		if (message.role === "assistant") for (const block of message.content) {
			if (block.type !== "toolCall") continue;
			calls.set(block.id, policyEvent({ type: "tool_call", toolName: block.name, toolCallId: block.id, input: block.arguments }));
		}
		if (message.role !== "toolResult") return;
		const call = calls.get(message.toolCallId);
		if (call) await recordResult({ ...call, isError: message.isError, details: detailsSchema.parse(message.details) }, ctx, state, false);
	}
	async function rebuild(_event: SessionStartEvent | SessionSwitchEvent | SessionBranchEvent | SessionTreeEvent, ctx: ExtensionContext): Promise<void> {
		const state = carried(states.get(ctx.sessionManager.getSessionId()));
		states.set(ctx.sessionManager.getSessionId(), state);
		if (loadError) { note(state, ctx, loadError); return; }
		const calls = new Map<string, ToolEvent>();
		for (const entry of ctx.sessionManager.getBranch()) await replayEntry(entry, calls, ctx, state);
	}
	pi.on("session_start", async (event, ctx) => {
		await rebuild(event, ctx);
		if (loadError) return;
		// Opt-in: a session started outside a repository the rails run for is armed when a call first reaches one.
		const root = await repoRoot(ctx.cwd);
		if (root && await railsOn(ctx, root)) await armRails(ctx, [root], true);
	});
	pi.on("session_switch", rebuild);
	pi.on("session_branch", rebuild);
	pi.on("session_tree", rebuild);
	pi.on("session_compact", (_event, ctx) => {
		const state = stateFor(ctx);
		state.reads.clear();
	});
	// A governed repository's commit checks: one change over a fully staged index, then the gates and implementation-integrity.
	async function commitActionReason(action: GitAction, scope: RailsScope, ctx: ExtensionContext, call: BashCall): Promise<Refusal | undefined> {
		if (!action.cwd) return refuse("cwd-unresolved", "Agent rails: cannot resolve the command's effective cwd; use an explicit existing directory before git commit.");
		if (scope.kind === "onboarding") ctx.ui.notify(`Agent rails: ${scope.slug} is onboarding; commit checks run once .agentrails/config.json exists.`, "info");
		const root = await repoRoot(action.cwd);
		if (!root || scope.kind !== "governed") return undefined;
		return committedTreeReason(action, root, call) ?? (await unstagedReason(pi, action, root)) ??
			(await requiredHookReason(pi, root)) ?? (await commitChecksReason(root, scope.config)) ??
			coded("judged-integrity", await sessionRail.judged.commitReason(root, action, ctx));
	}
	// Qualify the same head in order before consuming a merge approval.
	async function mergeActionReason(action: GitAction, state: ExtensionState, ctx: ExtensionContext): Promise<Refusal | undefined> {
		if (!action.cwd) throw new Error("cannot resolve PR action cwd");
		const merge = prMerge(action.args);
		const head = merge.heads[0];
		if (!head) throw new Error("cannot resolve the merge head");
		const selector = merge.selectors[0];
		const pr = await sessionRail.pr.read(action.cwd, selector);
		if (!("head" in pr)) return pr.reason;
		return await sessionRail.pr.beforeJudgments(action.cwd, action.args, head, pr) ??
			await sessionRail.judged.mergeReason(action.cwd, pr.view, ctx) ??
			pr.ciReason ??
			await sessionRail.pr.reviewThreadsReason(action.cwd, pr) ??
			autonomyReason({ action: "merge", subject: String(pr.number) }, pr.config, autonomyApprovals(ctx, state));
	}
	// Publishing: git push (default-branch block, then autonomy.branch), gh pr create (autonomy.pr) and
	// gh pr merge (refused while the repository onboards, else the merge checks with autonomy.merge).
	async function publishActionReason(action: GitAction, scope: RailsScope, state: ExtensionState, ctx: ExtensionContext): Promise<Refusal | undefined> {
		if (!action.cwd) return refuse("cwd-unresolved", "Agent rails: cannot resolve the command's effective cwd; use an explicit existing directory before git push or gh pr create/merge.");
		const approved = autonomyApprovals(ctx, state);
		const config = scope.kind === "governed" ? scope.config : undefined;
		if (/^git push\b/.test(action.command)) {
			return (await pushReason(pi, action, trust.defaults)) ?? onboardingReason(scope) ?? branchAutonomyReason(pi, action, config, approved);
		}
		if (/^gh pr create\b/.test(action.command)) return onboardingReason(scope) ?? prCreateReason(action, config, approved);
		return mergeFormatReason(action.args) ?? onboardingMergeReason(scope) ?? mergeActionReason(action, state, ctx);
	}
	async function prCreateReason(action: GitAction, config: AgentRailsConfig | undefined, approved: AutonomyApprovals): Promise<Refusal | undefined> {
		return config?.autonomy.pr === "ask" ? autonomyReason({ action: "pr", subject: await prCreateBranch(pi, action) }, config, approved) : undefined;
	}
	// The scope a git or gh action runs under; skip for a repository outside the rails, which is not
	// theirs to check even beside one they govern. An action with no resolved cwd is checked as outside.
	async function actionScope(action: GitAction, ctx: ExtensionContext): Promise<RailsScope | "skip"> {
		if (!action.cwd) return { kind: "outside" };
		return await railsOn(ctx, action.cwd) ? railsScope(ctx, action.cwd) : "skip";
	}
	async function gitActionReason(step: Step, state: ExtensionState, ctx: ExtensionContext, call: BashCall): Promise<Refusal | undefined> {
		const { action } = step;
		const bypass = hookBypassReason(action) ?? routeReason(action) ?? await configWriteReason(action);
		if (!bypass && !new RegExp(map.gitCommand).test(action.command)) return undefined;
		const scope = await actionScope(action, ctx);
		if (scope === "skip") return undefined;
		if (bypass) return bypass;
		if (step.unresolved) return unresolvedRefusal(step.unresolved.message);
		if (scope.kind === "unresolved") return unresolvedRefusal(scope.reason);
		return coded("extension-review", await sessionRail.gitWriteReason(action, ctx)) ?? gitWriteKindReason(step, scope, state, ctx, call);
	}
	async function gitWriteKindReason(step: Step, scope: RailsScope, state: ExtensionState, ctx: ExtensionContext, call: BashCall): Promise<Refusal | undefined> {
		const { action } = step;
		if (/^git worktree add\b/.test(action.command)) return worktreeReason(pi, ompCommand, action);
		if (/^git commit\b/.test(action.command)) {
			return commitHookReason(action) ?? committedIndexReason(step, scope) ?? coded("handoff-staged", await sessionRail.commitReason(action)) ??
				onboardingReason(scope) ?? await commitActionReason(action, scope, ctx, call);
		}
		return PUBLISHES.test(action.command) ? publishActionReason(action, scope, state, ctx) : undefined;
	}
	// at: the alias depth, the bash call, and whether an earlier action in it changed the index.
	async function actionsReason(actions: GitAction[], state: ExtensionState, ctx: ExtensionContext, at: { depth: number; call: BashCall; staged: boolean; unresolved?: OriginError | undefined }): Promise<Refusal | undefined> {
		const { depth, call, unresolved } = at;
		if (depth > ALIAS_DEPTH) return refuse("alias-depth", `Agent rails: Git and gh aliases nest deeper than ${ALIAS_DEPTH} levels; run the command itself.`);
		let indexChanged = at.staged;
		for (const action of actions) {
			const route = routeReason(action);
			if (route) return route;
			const expanded = await aliasActions(pi, session, action);
			const reason = expanded
				? await actionsReason(expanded, state, ctx, { depth: depth + 1, call, staged: indexChanged, unresolved })
				: await gitActionReason({ action, staged: indexChanged, unresolved }, state, ctx, call);
			if (reason) return reason;
			indexChanged ||= INDEX_WRITES.test(action.command) || (expanded ?? []).some(item => INDEX_WRITES.test(item.command));
		}
		return undefined;
	}
	async function bashReason(event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Promise<Refusal | undefined> {
		if (event.toolName !== "bash" || event.input.command === undefined) return otherToolReason(event);
		const scan = { commands: [], executables: [], source: event.input.command };
		const actions = await gitActions(event.input.command, toolCwd(event, ctx), scan);
		const stateReason = coded("rail-state-write", shellStateReason(event.input.command, trust.protection)) ?? tokenReason(event.input.command);
		if (stateReason || !actions.length) return stateReason;
		// An origin remote that cannot be read now refuses every git or gh write in the call; the rest go on, notified.
		const drift = await driftOutcome(trust.snapshot);
		return mergeAloneReason(actions, scan.executables) ?? drift.reason ?? notedUnresolved(
			await actionsReason(actions, state, ctx, { depth: 0, call: { actions, executables: scan.executables }, staged: false, unresolved: drift.unresolved }),
			drift.unresolved, state, ctx);
	}

	function storeWriteReason(event: ToolEvent, ctx: ExtensionContext, state: ExtensionState): Refusal | undefined {
		try {
			if (event.toolName === "bash" && event.input.command !== undefined) {
				return coded("rail-state-write", shellStateReason(event.input.command, trust.protection, true));
			}
			if (event.toolName === "eval") return coded("eval-refused", evalReason(event.input.code ?? "", trust.protection, true));
			return protectedEditReason({ map, protection: trust.protection, storeOnly: true }, event, ctx.cwd, state);
		} catch (error) {
			return toolPolicyError(error instanceof Error ? error : new Error(String(error)));
		}
	}

	async function callReason(event: ToolEvent, input: Parameters<typeof policyEvent>[0]["input"], ctx: ExtensionContext, state: ExtensionState): Promise<Refusal | undefined> {
		if (loadError) return refuse("rails-config", loadError);
		const scope = scopeInputSchema.parse(input);
		return (await bashReason(event, ctx, state)) ?? evalToolReason(trust, event) ??
			protectedEditReason({ map, protection: trust.protection, storeOnly: false }, event, ctx.cwd, state) ?? (await subagentReason(map, event, ctx, state)) ??
			(await onboardingEditReason(event, ctx, state)) ?? (await onboardingAskFirstReason(event, ctx)) ??
			coded("judged-scope", await sessionRail.judged.scopeReason(event, scope, ctx));
	}
	pi.on("tool_call", async (runtimeEvent, ctx) => {
		const event = policyEvent(runtimeEvent);
		const state = stateFor(ctx);
		// The shared decision store is protected even outside a governed repository.
		let refusal = storeWriteReason(event, ctx, state);
		if (!refusal && !await reachesRails(event, ctx, state)) return undefined;
		state.calls++;
		state.autonomyUses = [];
		refusal ??= await callReason(event, runtimeEvent.input, ctx, state).catch(toolPolicyError);
		// An owner's autonomy approval covers one allowed action: a refused call leaves it for the retry.
		if (!refusal) for (const key of state.autonomyUses) approvals.consume(ctx.sessionManager.getSessionId(), key);
		state.autonomyUses = [];
		await ledger.call(map, event, ctx, state, refusal);
		return refusal ? { block: true, reason: refusal.reason } : undefined;
	});
	pi.on("tool_result", async (runtimeEvent, ctx) => {
		const event = policyEvent(runtimeEvent);
		const state = stateFor(ctx);
		// A load error reaches only calls that touch a repository the rails run for.
		if (loadError) return await reachesRails(event, ctx, state) ? { additionalContext: loadError } : undefined;
		try {
			return await recordResult(event, ctx, state, true);
		}
		catch (error) {
			const failure = refuse("post-edit-error", `Agent rails: post-edit policy failed: ${String(error)}`);
			await ledger.write(ctx, state, ctx.cwd, [blockLine("context", event.toolName, failure)]);
			return { additionalContext: failure.reason };
		}
	});
	async function handoffReasons(ctx: ExtensionContext, state: ExtensionState): Promise<Refusal[]> {
		const reasons: Refusal[] = [];
		for (const root of state.pathFailures.keys()) {
			// A removed worktree took its failing paths with it: nothing is left to check or commit.
			if (!await access(root).then(() => true, () => false)) {
				state.pathFailures.delete(root);
				continue;
			}
			const scope = await railsScope(ctx, root);
			if (scope.kind === "unresolved") reasons.push(unresolvedRefusal(scope.reason));
			if (scope.kind !== "governed") continue;
			if (!scope.config.gates.pathCheck) state.pathFailures.delete(root);
			const failedPaths = state.pathFailures.get(root);
			const error = failedPaths
				? await ledger.path(ctx, state, root, { code: "handoff-path-check", tool: "session_stop" }, await checkPaths(root, failedPaths, state))
				: undefined;
			if (error) reasons.push(error);
		}
		return reasons;
	}
	pi.on("session_stop", async (_event, ctx) => {
		const state = stateFor(ctx);
		let refusals: Refusal[];
		let reason: string | undefined;
		// A load error blocks handoff only in a session where a call reached a repository the rails run for.
		if (loadError && !state.calls) return undefined;
		if (loadError) [refusals, reason] = [[refuse("rails-config", loadError)], loadError];
		else try {
			refusals = await handoffReasons(ctx, state);
			if (refusals.length) reason = `Agent rails: ${refusals.map(refusal => refusal.reason).join("; ")}, then retry handoff.`;
		} catch (error) {
			const failure = error instanceof OriginError
				? unresolvedRefusal(error.message) : refuse("handoff-error", `Agent rails: handoff policy failed: ${String(error)}`);
			[refusals, reason] = [[failure], failure.reason];
		}
		await ledger.handoff(ctx, state, refusals);
		return reason === undefined ? undefined : { decision: "block", reason };
	});
	const agentRailsToolParams = z.object({
		rollout: z.literal(true).optional().describe("true when the user asked to roll this work out to every device"),
		acknowledge: z.literal(true).optional().describe("true once you reviewed an agent-rails extension change the rails asked you to review"),
	});
	pi.registerTool({
		name: "agentrails",
		label: "Agent rails",
		description: "Opt this work into device rollout, or acknowledge a reviewed extension change. " +
			"Pass rollout only when the user asked for it in this conversation, in any wording; never on your own initiative. " +
			"Pass acknowledge only after reviewing an extension change the rails asked you to review.",
		parameters: agentRailsToolParams,
		loadMode: "essential",
		defaultInactive: true,
		approval: "write",
		async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
			if (loadError) return toolReply(loadError);
			if (ctx.agent.kind !== "main") return toolReply("Agent rails: only the main agent can call the agentrails tool.");
			const { rollout, acknowledge } = agentRailsToolParams.parse(params);
			const replies = [
				rollout ? await sessionRail.optInRollout(ctx) : undefined,
				acknowledge ? await sessionRail.acknowledge(ctx) : undefined,
			].filter(reply => reply !== undefined);
			return toolReply(replies.join("\n") || "Agent rails: pass rollout or acknowledge.");
		},
	});
	pi.registerCommand("extension-health-agent-rails", {
		description: "Agent rails registration marker",
		handler: async (_args, ctx) => { ctx.ui.notify(loadError ?? "Agent rails registered", loadError ? "error" : "info"); },
	});
}
