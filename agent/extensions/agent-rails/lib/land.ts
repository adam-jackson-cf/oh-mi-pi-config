import { accessSync, constants, statSync } from "node:fs";
import { basename } from "node:path";
import { z, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { directCommandWords } from "./obligations.ts";
import { gitActions, installedNucClient, isPrLanderWorker, PR_LANDER_CLI } from "./rails-runtime.ts";

type LandApi = Pick<ExtensionAPI, "exec" | "on" | "registerCommand" | "sendUserMessage">;
type Command = { verb: string; args: string[]; target: string[] };
export type LandSubmitted = (ctx: ExtensionContext, cwd: string, target: string[]) => Promise<void>;
type Options = ReadonlyMap<string, RegExp | null>;

const REPO = /^[a-z\d][a-z\d-]*\/(?!\.{1,2}$)[\w.-]+$/i;
const POSITIVE_INT = /^[1-9]\d*$/;
const DURATION = /^(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|[smhd]))+$|^\d+(?:\.\d+)?$/;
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

export async function verifiedSubmit(command: string, cwd: string): Promise<string[] | undefined> {
	const [bin, verb, ...args] = directCommandWords(command) ?? [];
	if (!bin || basename(bin) !== PR_LANDER_CLI || verb !== "submit") return undefined;
	try {
		await gitActions(command, cwd);
		return commandOf(verb, args).target;
	} catch {
		return undefined;
	}
}

function installedLander(): string | undefined {
	try {
		const path = installedNucClient(PR_LANDER_CLI);
		if (!statSync(path).isFile()) return undefined;
		accessSync(path, constants.X_OK);
		return path;
	} catch {
		return undefined;
	}
}

const inbox = z.object({
	notifications: z.array(z.unknown()),
});
const notification = z.object({
	repo: z.string().regex(REPO),
	pr: z.number().int().positive(),
	state: z.enum(["merged", "blocked", "failed", "cancelled"]),
	summary: z.string(),
	blocker: z.string().nullable().optional(),
	read: z.boolean(),
});
const oneLine = (text: string) => text.replace(/[\p{Cc}\s]+/gu, " ").trim().slice(0, 240);

function inboxLines(stdout: string): string[] {
	const result = inbox.parse(JSON.parse(stdout));
	return result.notifications.flatMap(item => {
		const parsed = notification.safeParse(item);
		if (!parsed.success || parsed.data.read) return [];
		const { repo, pr, state, summary, blocker } = parsed.data;
		const detail = blocker && blocker !== summary ? " (" + oneLine(blocker) + ")" : "";
		const next = state === "merged" ? " (pull the base branch locally when ready)" : "";
		return ["[pr-lander] " + repo + "#" + pr + " [" + state + "] " + oneLine(summary) + detail + next];
	});
}

function reportCommand(ctx: ExtensionContext, verb: string, target: string[], result: Awaited<ReturnType<LandApi["exec"]>>): void {
	if (result.code !== 0 || result.killed) {
		const detail = result.stderr.trim() || result.stdout.trim() || (result.killed ? "timed out" : "exit " + result.code);
		ctx.ui.notify("pr-lander " + verb + " failed: " + detail, "error");
		return;
	}
	const output = result.stdout.trim();
	if (verb === "submit") {
		const requested = target.length === 2 ? " for " + target.join("#") : "";
		ctx.ui.notify("pr-lander handoff accepted" + requested + (output ? "\n" + output : "") +
			"\nCheck progress with /land status or /land jobs.", "info");
		return;
	}
	ctx.ui.notify(output || "pr-lander " + verb + " completed.", "info");
}

type InboxState = { lastPoll: number; pending: string[] };

export function registerLand(pi: LandApi, submitted?: LandSubmitted): void {
	async function recordSubmit(ctx: ExtensionContext, verb: string, target: string[], result: Awaited<ReturnType<LandApi["exec"]>>): Promise<void> {
		if (verb === "submit" && result.code === 0 && !result.killed) await submitted?.(ctx, ctx.cwd, target);
	}

	pi.registerCommand("land", {
		description: "Hand a PR to pr-lander, land locally, or check landing jobs",
		async handler(input, ctx) {
			try {
				const { verb, args, target } = parse(input);
				if (verb === "--local") {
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
				reportCommand(ctx, verb, target, result);
				await recordSubmit(ctx, verb, target, result);
			} catch (error) {
				ctx.ui.notify("/land: " + (error instanceof Error ? error.message : String(error)), "error");
			}
		},
	});

	const sessions = new Map<string, InboxState>();
	function poll(ctx: ExtensionContext): InboxState | undefined {
		if (ctx.hasUI === false || process.env["PR_LANDER_WORKER"]) return undefined;
		const id = ctx.sessionManager.getSessionId();
		const state = sessions.get(id) ?? { lastPoll: -Infinity, pending: [] };
		const now = Date.now();
		if (now - state.lastPoll < INBOX_INTERVAL_MS) return state;
		const bin = installedLander();
		if (!bin) return state;
		state.lastPoll = now;
		sessions.set(id, state);
		void readInbox(bin, ctx, state);
		return state;
	}

	async function readInbox(bin: string, ctx: ExtensionContext, state: InboxState): Promise<void> {
		try {
			const result = await pi.exec(bin, ["inbox", "--json", "--ack"], { cwd: ctx.cwd, timeout: INBOX_TIMEOUT_MS });
			if (result.killed || result.code !== 0) return;
			for (const line of inboxLines(result.stdout)) {
				state.pending.push(line);
				ctx.ui.notify(line, "info");
			}
		} catch {
			// Inbox delivery is best-effort and may never delay the session.
		}
	}

	pi.on("session_start", (_event, ctx) => { poll(ctx); });
	pi.on("before_agent_start", (_event, ctx) => {
		// Deliver completed polls without waiting for the NUC on the prompt path.
		const pending = poll(ctx)?.pending.splice(0);
		if (!pending?.length) return undefined;
		return { message: { customType: "agent-rails", content: pending.join("\n"), display: false, attribution: "agent" as const } };
	});
}
