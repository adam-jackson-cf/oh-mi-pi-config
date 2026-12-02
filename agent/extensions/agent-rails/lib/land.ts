import { accessSync, constants, statSync } from "node:fs";
import { basename } from "node:path";
import { z, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { directCommandWords } from "./obligations.ts";
import { gitActions, installedNucClient, isPrLanderWorker, PR_LANDER_CLI } from "./rails-runtime.ts";

type LandApi = Pick<ExtensionAPI, "exec" | "on" | "registerCommand" | "sendUserMessage">;
type Command = { verb: string; args: string[]; target: string[] };
export type LandSubmitted = (ctx: ExtensionContext, cwd: string, job: Job) => Promise<void>;
export type LandLocally = (ctx: ExtensionContext, pr: string | undefined) => Promise<void>;
type Options = ReadonlyMap<string, RegExp | null>;

const REPO = /^[a-z\d][a-z\d-]*\/(?!\.{1,2}$)[\w.-]+$/i;
const POSITIVE_INT = /^[1-9]\d*$/;
const DURATION = /^[1-9]\d*[smh]$/;
const COST = /^(?:\d+(?:\.\d+)?|\.\d+)$/;
const SUBMIT_OPTIONS: Options = new Map<string, RegExp | null>([
	["--approve-merge", null], ["--force", null], ["--max-rounds", POSITIVE_INT],
	["--max-time", DURATION], ["--max-cost", COST], ["--model", /^\S+$/], ["--note", /\S/], ["--caller-session", /\S/],
]);
const OPTIONS: ReadonlyMap<string, Options> = new Map([
	["submit", SUBMIT_OPTIONS],
	["inbox", new Map([["--all", null], ["--ack", null]])],
	["logs", new Map([["--tail", POSITIVE_INT]])],
]);
const SUBCOMMANDS = new Set(["status", "jobs", "inbox", "cancel", "logs"]);
const INBOX_INTERVAL_MS = 15_000;
const INBOX_TIMEOUT_MS = 600;
const COMMAND_TIMEOUT_MS = 15_000;
const MISSING_CLIENT = "pr-lander is unavailable at ~/.local/bin/pr-lander. Use /land --local or install pr-lander.";
const LAND_RUNBOOK = "skill://git-tool/references/land-pr.md";
const MERGE_RUNBOOK = "skill://git-tool/references/merge-and-recover.md";

function words(input: string): string[] {
	if (/[\0\r\n]/.test(input)) throw new Error("Enter the command on one line.");
	const args: string[] = [];
	for (const word of input.matchAll(/((?:[^\s"'\\]|"(?:[^"\\]|\\.)*"|'[^']*'|\\.)+)(?=\s|$)|(\S)/g)) {
		if (word[2]) throw new Error("Unclosed quote or escape in argument.");
		args.push((word[1] ?? "").replace(/"((?:[^"\\]|\\.)*)"|'([^']*)'|\\(.)/g,
			(_match, double: string | undefined, single: string | undefined, escaped: string | undefined) =>
				double?.replace(/\\(["\\])/g, "$1") ?? single ?? escaped ?? ""));
	}
	return args;
}

function validateTarget(verb: string, target: string[]): void {
	if (!target.length) return;
	if (["jobs", "inbox"].includes(verb)) throw new Error("/land " + verb + " takes no repository or PR.");
	const first = target[0] ?? "";
	if (target.length === 1 && POSITIVE_INT.test(first)) return;
	if (verb === "--local") throw new Error("Use /land --local [PR] with a positive PR number.");
	if (target.length <= 2 && REPO.test(first) && target.slice(1).every(arg => POSITIVE_INT.test(arg))) return;
	throw new Error("Expected [OWNER/REPO] [PR] with a positive PR number.");
}

function commandOf(verb: string, argv: string[]): Command {
	const tokens = argv.values();
	const target: string[] = [];
	const args: string[] = [];
	const allowed = OPTIONS.get(verb);
	const seen = new Set<string>();
	for (const token of tokens) {
		if (!token.startsWith("-")) {
			target.push(token);
			continue;
		}
		const equal = token.indexOf("=");
		const flag = equal < 0 ? token : token.slice(0, equal);
		const pattern = allowed?.get(flag);
		if (pattern === undefined || seen.has(flag)) throw new Error("Unexpected or repeated argument. Use the options for /land " + verb + ".");
		seen.add(flag);
		if (pattern === null) {
			if (equal >= 0) throw new Error(flag + " takes no value.");
			args.push(flag);
		} else {
			const value = equal < 0 ? tokens.next().value : token.slice(equal + 1);
			args.push(...optionValue(flag, value, equal >= 0, pattern));
		}
	}
	validateTarget(verb, target);
	return { verb, args, target };
}

function optionValue(flag: string, value: string | undefined, attached: boolean, pattern: RegExp): string[] {
	if (!value || (!attached && value.startsWith("--")) || !pattern.test(value)) throw new Error("Invalid or missing value for " + flag + ".");
	return value.startsWith("-") ? [flag + "=" + value] : [flag, value];
}

function parse(input: string): Command {
	const tokens = words(input);
	const first = tokens[0] ?? "";
	const verb = first === "--local" || SUBCOMMANDS.has(first) ? tokens.shift() ?? "" : "submit";
	return commandOf(verb, tokens);
}

export async function verifiedSubmit(command: string, cwd: string): Promise<boolean> {
	const [bin, verb, ...args] = directCommandWords(command) ?? [];
	if (!bin || basename(bin) !== PR_LANDER_CLI || verb !== "submit") return false;
	try {
		await gitActions(command, cwd);
		commandOf(verb, args);
		return true;
	} catch {
		return false;
	}
}

export function installedLander(): string | undefined {
	try {
		const path = installedNucClient(PR_LANDER_CLI);
		if (!statSync(path).isFile()) return undefined;
		accessSync(path, constants.X_OK);
		return path;
	} catch {
		return undefined;
	}
}

const positiveId = z.number().int().positive().max(Number.MAX_SAFE_INTEGER);
const prIdentityFields = {
	repo: z.string().regex(REPO),
	pr: positiveId,
};
const terminalStates = ["merged", "blocked", "failed", "cancelled"] as const;
const acceptedState = z.enum(["queued", "running", "merged"]);
const jobSchema = z.object({ ...prIdentityFields, state: z.enum(["queued", "running", ...terminalStates]) });
export type Job = z.infer<typeof jobSchema>;
export type AcceptedJob = Pick<Job, "repo" | "pr"> & { state: z.infer<typeof acceptedState> };

export function parseJob(stdout: string): Job | undefined {
	try {
		const parsed = jobSchema.safeParse(JSON.parse(stdout));
		return parsed.success ? parsed.data : undefined;
	} catch {
		return undefined;
	}
}

export function acceptedJob(job: Job | undefined): job is AcceptedJob {
	return job !== undefined && acceptedState.safeParse(job.state).success;
}

const inbox = z.object({ notifications: z.array(z.unknown()) });
const notification = z.object({
	...prIdentityFields,
	id: positiveId,
	state: z.enum(terminalStates),
	summary: z.string(),
	blocker: z.string().nullable().optional(),
	read: z.boolean(),
});
const oneLine = (text: string) => text.replace(/[\p{Cc}\s]+/gu, " ").trim();

function unreadNotifications(stdout: string) {
	const result = inbox.parse(JSON.parse(stdout));
	return result.notifications.flatMap(item => {
		const parsed = notification.safeParse(item);
		if (!parsed.success || parsed.data.read) return [];
		const { id, repo, pr, state, summary, blocker } = parsed.data;
		const detail = blocker && blocker !== summary ? " (" + oneLine(blocker) + ")" : "";
		const next = state === "merged" ? " (pull the base branch locally when ready)" : "";
		return [{ id: String(id), line: "[pr-lander] " + repo + "#" + pr + " [" + state + "] " + oneLine(summary) + detail + next }];
	});
}

function reportCommand(ctx: ExtensionContext, verb: string, result: Awaited<ReturnType<LandApi["exec"]>>): void {
	if (result.code !== 0 || result.killed) {
		const detail = result.stderr.trim() || result.stdout.trim() || (result.killed ? "timed out" : "exit " + result.code);
		ctx.ui.notify("pr-lander " + verb + " failed: " + detail, "error");
		return;
	}
	ctx.ui.notify(result.stdout.trim() || "pr-lander " + verb + " completed.", "info");
}

export function registerLand(pi: LandApi, submitted?: LandSubmitted, locally?: LandLocally): void {
	async function reportSubmit(ctx: ExtensionContext, stdout: string): Promise<void> {
		const job = parseJob(stdout);
		if (!acceptedJob(job)) {
			const detail = job ? `The existing pr-lander job for ${job.repo}#${job.pr} is ${job.state}.`
				: "Could not verify the pr-lander handoff from its response. Check /land status.";
			ctx.ui.notify(detail + " Retry with /land --force for the same PR.", "warning");
		} else {
			ctx.ui.notify(`pr-lander handoff accepted for ${job.repo}#${job.pr} (${job.state}).\nCheck progress with /land status or /land jobs.`, "info");
		}
		if (job) await submitted?.(ctx, ctx.cwd, job);
	}

	async function runCommand(input: string, ctx: ExtensionContext): Promise<void> {
		const { verb, args, target } = parse(input);
		if (verb === "--local") {
			await locally?.(ctx, target[0]);
			const pr = target[0] ? "PR #" + target[0] : "the open PR for the current branch";
			await pi.sendUserMessage("Land " + pr + " in this session. Read " + LAND_RUNBOOK + " and " + MERGE_RUNBOOK +
				", then follow the bounded landing loop and agent-rails policy.");
			return;
		}
		if (verb === "submit" && isPrLanderWorker()) {
			ctx.ui.notify("This pr-lander worker lands in its own session. Use /land --local.", "warning");
			return;
		}
		const bin = installedLander();
		if (!bin) {
			ctx.ui.notify(MISSING_CLIENT, "warning");
			return;
		}
		const result = await pi.exec(bin, [verb, ...target, ...args], { cwd: ctx.cwd, timeout: COMMAND_TIMEOUT_MS });
		if (verb === "submit" && result.code === 0 && !result.killed) await reportSubmit(ctx, result.stdout);
		else reportCommand(ctx, verb, result);
	}

	pi.registerCommand("land", {
		description: "Hand a PR to pr-lander, land locally, or check landing jobs",
		async handler(input, ctx) {
			try { await runCommand(input, ctx); }
			catch (error) { ctx.ui.notify("/land: " + (error instanceof Error ? error.message : String(error)), "error"); }
		},
	});

	const lastPoll = new Map<string, number>();
	function poll(ctx: ExtensionContext): void {
		if (ctx.hasUI === false || process.env["PR_LANDER_WORKER"]) return undefined;
		const id = ctx.sessionManager.getSessionId();
		const now = Date.now();
		if (now - (lastPoll.get(id) ?? -Infinity) < INBOX_INTERVAL_MS) return;
		const bin = installedLander();
		if (!bin) return;
		lastPoll.set(id, now);
		void readInbox(bin, ctx);
	}

	async function readInbox(bin: string, ctx: ExtensionContext): Promise<void> {
		const delivered = new Set<string>();
		const options = { cwd: ctx.cwd, timeout: INBOX_TIMEOUT_MS };
		try {
			const result = await pi.exec(bin, ["inbox", "--json"], options);
			if (result.killed || result.code !== 0) return;
			for (const { id, line } of unreadNotifications(result.stdout)) {
				if (delivered.has(id)) continue;
				ctx.ui.notify(line, "info");
				delivered.add(id);
			}
		} catch {
			// Inbox delivery is best-effort and may never delay the session.
		}
		if (delivered.size) await pi.exec(bin, ["ack", ...delivered], options).catch(() => undefined);
	}

	pi.on("session_start", (_event, ctx) => { poll(ctx); });
	pi.on("before_agent_start", (_event, ctx) => { poll(ctx); });
}
