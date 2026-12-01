import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { Settings, z, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import agentRailsExtension from "../agent/extensions/agent-rails/index";
import { parseOrigin } from "../agent/extensions/agent-rails/lib/git-paths.ts";
import type { AfterMerge, AgentRailsConfig, Autonomy, Ci, Commands, Gates, JudgmentOverride, MergePolicy } from "../agent/extensions/agent-rails/lib/repo-config.ts";

/** Shared seam harness for the agent-rails seam test files; it registers no tests, so importing it never re-runs another file's tests. */

/** The sections a test sets on the harness's agent-rails config; the rest come from the S1a minimal fixture. */
type ConfigPatch = {
	autonomy?: Partial<Autonomy>; ci?: Ci; gates?: Partial<Gates>; commands?: Partial<Commands>; mergePolicies?: MergePolicy[]; afterMerge?: AfterMerge;
	judgments?: Record<string, JudgmentOverride>;
};
const configFixture = resolve(import.meta.dir, "fixtures/agentrails/valid/minimal.json");
/**
 * A valid .agentrails/config.json for slug, built from the S1a minimal fixture: every autonomy
 * permission allowed, CI off, every gate on, no judgment overrides, commands.commit `true`, then the test's patch.
 */
function harnessConfig(slug: string, patch: ConfigPatch = {}): AgentRailsConfig {
	const base: AgentRailsConfig = JSON.parse(readFileSync(configFixture, "utf8"));
	const config: AgentRailsConfig = {
		...base,
		repo: { ...base.repo, slug },
		autonomy: { branch: "allowed", pr: "allowed", merge: "allowed", ...patch.autonomy },
		ci: patch.ci ?? { enabled: false },
		gates: { ...base.gates, ...patch.gates },
		commands: { commit: ["true"], ...patch.commands },
		mergePolicies: patch.mergePolicies ?? [],
		judgments: patch.judgments ?? {},
	};
	if (patch.afterMerge) config.afterMerge = patch.afterMerge;
	return config;
}
/** Every publishing action needs the owner's approval. */
const askAutonomy: ConfigPatch = { autonomy: { branch: "ask", pr: "ask", merge: "ask" } };
type Input = {
	path?: string; paths?: string[]; input?: string; content?: string; command?: string; cwd?: string; questions?: { question: string }[]; intent?: string;
	code?: string; op?: string; language?: string;
};
type Details = { applied?: boolean; files?: string[]; totalReplacements?: number };
type Event = {
	type: string; cwd?: string; toolName?: string; toolCallId?: string; input?: Input;
	details?: Details; isError?: boolean; reason?: string;
	agent?: string; patterns?: string[]; modelRole?: string; invocationKind?: string; prompt?: string; willContinue?: boolean;
};
type Result = { block?: boolean; reason?: string; decision?: string; additionalContext?: string; message?: object; model?: string[] };
type Handler = Function;
type FixtureContext = {
	cwd: string; agent: ExtensionContext["agent"];
	ui: { notify(message: string, level?: string): void };
	sessionManager: { getSessionId(): string; getBranch(): object[] };
};
type Tool = { name: string; execute: Function };
/** The parameters a test passes to a registered tool: agentrails (rollout, acknowledge), handoff (content) or agentrails_config. */
type ToolParams = { rollout?: true; acknowledge?: true; content?: string; section?: string; value?: object; scope?: { kind: string } };
type Command = { handler: Handler };
const toolResultSchema = z.object({ content: z.array(z.object({ text: z.string() })) });
const execFailureSchema = z.object({
	code: z.number().optional().catch(undefined),
	killed: z.boolean().optional(),
	stdout: z.string().optional(),
	stderr: z.string().optional(),
});
type ExecuteOptions = { cwd?: string; timeout?: number };
function execute(command: string, args: string[], options: ExecuteOptions = {}): Promise<{ stdout: string; stderr: string }> {
	return new Promise((done, fail) => {
		execFile(command, args, { ...options, encoding: "utf8" }, (error, stdout, stderr) => {
			if (error) fail(Object.assign(error, { stdout, stderr }));
			else done({ stdout, stderr });
		});
	});
}

const wrappedPublishing = [
	"sudo git push", "sudo -u root git push", "env git push", "env -i git push", "env FOO=x git push",
	"time git push", "command git push", "nohup git push", "nice -n 5 git push", "exec git push",
	"timeout 5 git push", "/usr/bin/git push",
	"if x; then git push; fi", "{ git push; }", "true; do git push; done", "false; else git push",
	"! git push", "bash -c 'git push'", 'sh -c "git push"', "zsh -lc 'git push'",
	"sudo env -i sh -c 'git push'",
	"env -S 'git push'", "env --split-string='git push'", "env -S git push",
];

const railsConfig = join(import.meta.dir, "../agent/extensions/agent-rails/rails.yml");
const defaultOrigin = "git@github.com:owner/repo.git";

function repoCommand(command: string, args: string[]): [string, string[]] {
	// An engine command sets the engine's environment, outside the extension's source folders.
	const engine = resolve(import.meta.dir, "../agent/extensions/agent-rails/engine");
	const environment = `UV_PROJECT_ENVIRONMENT=${resolve(engine, "../../../../.venv-engine")}`;
	if (command === "env" && args[0] !== environment) {
		assert.deepEqual(args.slice(0, 5), ["-u", "AGENT", "-u", "UV_PROJECT_ENVIRONMENT", "--"], "repo commands run without the harness variables");
		const [inner, ...rest] = args.slice(5);
		assert.ok(inner, "env runs a command");
		[command, args] = [inner, rest];
	}
	if (command === "sh" && args[0] === "-c" && args[1] === 'exec "$@" 2>&1') {
		const [inner, ...rest] = args.slice(3);
		assert.ok(inner, "commit checks run a command with stderr merged into stdout");
		[command, args] = [inner, rest];
	}
	if (command === "env" && args[0] === environment) {
		const [inner, ...rest] = args.slice(1);
		assert.ok(inner, "env runs a command");
		[command, args] = [inner, rest];
	}
	if (command === "uv" && args[4] === "path-check") {
		assert.deepEqual(args.slice(0, 6), ["run", "--project", engine, "guardrails", "path-check", "--repo"]);
		return ["path-check", args.slice(7)];
	}
	return [command, args];
}

type ExtensionOptions = NonNullable<Parameters<typeof agentRailsExtension>[1]>;
type CommandChoices = { configPath: string | undefined; ompCommand: string[] | undefined; guardrailsCommand: string[] | "default"; registry: Registry };

// Judged rails run the real judgment registry under the root uv project; only the judge transport is stubbed.
const decideScript = resolve(import.meta.dir, "../agent/extensions/agent-rails/lib/decide.py");
const decideCommand = ["uv", "run", "--locked", "--project", resolve(import.meta.dir, ".."), "python", decideScript];
const judgeModel = "typesafe/jev-1.14.0";
type JudgeStub = { scores: Record<string, number>; calls: { question: string; state: unknown }[]; model: string; failure?: string | undefined };
function judgeStub(): JudgeStub { return { scores: {}, calls: [], model: judgeModel }; }

// The rails' escalate branches need a band, which no shipped judgment has: this registry
// double runs the same bridge with every bool decision widened to 0.3-0.7, as a band with a fallback judge would be.
const bandedBridge = [
	"import dataclasses, importlib.util, os, sys",
	"spec = importlib.util.spec_from_file_location('agent_rails_kernel', sys.argv[1])",
	"kernel = importlib.util.module_from_spec(spec)",
	"sys.modules[spec.name] = kernel",
	"spec.loader.exec_module(kernel)",
	"shipped = kernel.load_judgment",
	"band = {'no_at_most': 0.3, 'yes_at_least': 0.7, 'fallback': 'seam-fallback'}",
	"def banded(name):",
	"    judgment = shipped(name)",
	"    widen = lambda ident, d: {**{k: v for k, v in d.items() if k != 'threshold'}, **band} if judgment.questions[ident]['type'] == 'bool' else d",
	"    return dataclasses.replace(judgment, decisions={ident: widen(ident, d) for ident, d in judgment.decisions.items()})",
	"kernel.load_judgment = banded",
	"sys.exit(kernel.rail_bridge(sys.argv[2:], os.getcwd()))",
].join("\n");
const kernelScript = resolve(import.meta.dir, "../agent/extensions/agent-rails/lib/rails_kernel.py");
const bandedDecideCommand = ["uv", "run", "--locked", "--project", resolve(import.meta.dir, ".."), "python", "-c", bandedBridge, kernelScript];
// No shipped judgment runs in shadow mode yet: this registry double runs the same bridge with every
// bool decision in shadow mode, as thresholds.json declares it for a judgment whose precision is unmeasured.
const shadowBridge = [
	"import dataclasses, importlib.util, os, sys",
	"spec = importlib.util.spec_from_file_location('agent_rails_kernel', sys.argv[1])",
	"kernel = importlib.util.module_from_spec(spec)",
	"sys.modules[spec.name] = kernel",
	"spec.loader.exec_module(kernel)",
	"shipped = kernel.load_judgment",
	"def shadowed(name):",
	"    judgment = shipped(name)",
	"    shadow = lambda ident, d: {**d, 'mode': 'shadow', 'shadow_exit': {'labelled_flags': 10}} if judgment.questions[ident]['type'] == 'bool' else d",
	"    return dataclasses.replace(judgment, decisions={ident: shadow(ident, d) for ident, d in judgment.decisions.items()})",
	"kernel.load_judgment = shadowed",
	"sys.exit(kernel.rail_bridge(sys.argv[2:], os.getcwd()))",
].join("\n");
const shadowDecideCommand = ["uv", "run", "--locked", "--project", resolve(import.meta.dir, ".."), "python", "-c", shadowBridge, kernelScript];
// A shadow judgment ships enforced once labels measure it: this registry double runs the same bridge
// with every decision enforced, as thresholds.json declares it after tuning.
const enforcedBridge = [
	"import dataclasses, importlib.util, os, sys",
	"spec = importlib.util.spec_from_file_location('agent_rails_kernel', sys.argv[1])",
	"kernel = importlib.util.module_from_spec(spec)",
	"sys.modules[spec.name] = kernel",
	"spec.loader.exec_module(kernel)",
	"shipped = kernel.load_judgment",
	"def enforced(name):",
	"    judgment = shipped(name)",
	"    on = lambda d: {key: value for key, value in {**d, 'mode': 'enforced'}.items() if key != 'shadow_exit'}",
	"    return dataclasses.replace(judgment, decisions={ident: on(d) for ident, d in judgment.decisions.items()})",
	"kernel.load_judgment = enforced",
	"sys.exit(kernel.rail_bridge(sys.argv[2:], os.getcwd()))",
].join("\n");
const enforcedDecideCommand = ["uv", "run", "--locked", "--project", resolve(import.meta.dir, ".."), "python", "-c", enforcedBridge, kernelScript];
type Registry = "shipped" | "banded" | "shadow" | "enforced";
const registryCommands = {
	shipped: decideCommand, banded: bandedDecideCommand, shadow: shadowDecideCommand, enforced: enforcedDecideCommand,
} satisfies Record<Registry, string[]>;

function extensionOptions(machine: string, configDir: string, choices: CommandChoices, judged: JudgeStub): ExtensionOptions {
	const options: ExtensionOptions = {
		configRoot: configDir,
		// The registry's decision store rows go to this harness's machine dir, never ~/.omp/agent.
		decideCommand: ["sh", "-c", 'PI_CODING_AGENT_DIR="$0" exec "$@"', machine, ...registryCommands[choices.registry]],
		judge: () => async (state, questions) => {
			if (judged.failure) throw new Error(judged.failure);
			const answers = Object.fromEntries(Object.keys(questions).map(question => {
				judged.calls.push({ question, state });
				return [question, { type: "bool" as const, bool: judged.scores[question] ?? 0 }];
			}));
			return { answers, model: judged.model };
		},
		reviewsPath: join(machine, "reviews.json"), extensionDir: join(machine, "extension"), guardrailsConfigCheckCommand: ["true"],
		// The duplication proposer, stubbed to propose nothing unless a test replaces it.
		guardrailsIndexCommand: ["sh", "-c", 'printf \'{"pairs": [], "library_pairs": []}\'', "index"],
		// The rails ledger goes to this harness's machine dir (its decision store), never ~/.omp/agent.
		storePath: join(machine, "agent-rails", "agent-rails.db"),
		ompCommand: choices.ompCommand ?? ["sh", "-c", 'cat "$1"', "omp", join(machine, "worktree-base")],
	};
	if (choices.configPath !== undefined) options.configPath = choices.configPath;
	if (choices.guardrailsCommand !== "default") options.guardrailsCommand = choices.guardrailsCommand;
	return options;
}

function harness({ configPath, configRoot, remote = defaultOrigin, guardrailsCommand = ["true"], ompCommand, registry = "shipped", extra = {} }: {
	configPath?: string; configRoot?: string; remote?: string; guardrailsCommand?: string[] | "default"; ompCommand?: string[];
	registry?: Registry; extra?: Partial<ExtensionOptions>;
} = {}) {
	const root = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-guards-")));
	const machine = mkdtempSync(join(tmpdir(), "agent-rails-guards-machine-"));
	const ownedConfigDir = configRoot === undefined;
	const configDir = configRoot ?? realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-guards-config-")));
	execFileSync("git", ["init", "-b", "agent/test", root]);
	execFileSync("git", ["remote", "add", "origin", remote], { cwd: root });
	execFileSync("git", ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"], { cwd: root });
	// Onboarding keeps the config directory out of Git through the shared info/exclude.
	appendFileSync(join(root, ".git", "info", "exclude"), "/.agentrails/\n");
	writeFileSync(join(root, "existing.ts"), "export const answer = 42;\n");
	const handlers = new Map<string, Handler[]>();
	const tools = new Map<string, Tool>();
	const commands = new Map<string, Command>();
	const notes: string[] = [];
	const errors: string[] = [];
	const branch: object[] = [];
	let sessionId = "first";
	let pathFailure: string | undefined;
	let activeTools: string[] = [];
	const identity: ExtensionContext["agent"] = { kind: "main", id: root, name: "main", depth: 0 };
	const context: FixtureContext = {
		cwd: root,
		agent: identity,
		ui: { notify(message: string, level?: string) { notes.push(message); if (level === "error") errors.push(message); } },
		sessionManager: { getSessionId: () => sessionId, getBranch: () => branch },
	};
	const api = {
		pi: { settings: Settings.isolated() },
		on(name: string, handler: Handler) {
			const registered = handlers.get(name) ?? [];
			registered.push(handler);
			handlers.set(name, registered);
		},
		registerCommand(name: string, command: Command) { commands.set(name, command); },
		registerTool(tool: Tool) { tools.set(tool.name, tool); },
		getActiveTools: () => [...activeTools],
		async setActiveTools(names: string[]) { activeTools = names; },
		async sendUserMessage() {},
		async exec(command: string, args: string[], options: { cwd: string; timeout?: number }) {
			const [name, paths] = repoCommand(command, args);
			if (name === "path-check") {
				assert.equal(command, "env");
				assert.deepEqual(args, ["-u", "AGENT", "-u", "UV_PROJECT_ENVIRONMENT", "--",
					"env", `UV_PROJECT_ENVIRONMENT=${resolve(import.meta.dir, "../.venv-engine")}`,
					"uv", "run", "--project", resolve(import.meta.dir, "../agent/extensions/agent-rails/engine"), "guardrails", "path-check",
					"--repo", options.cwd, ...paths]);
				return { code: pathFailure ? 1 : 0, killed: false, stdout: "",
					stderr: pathFailure ? `${paths.join("\n")}: ${pathFailure}` : "" };
			}
			try {
				const { stdout, stderr } = await execute(command, args, options);
				return { code: 0, killed: false, stdout, stderr };
			} catch (error) {
				const failure = execFailureSchema.parse(error);
				return { code: failure.code ?? 1, killed: failure.killed ?? false,
					stdout: failure.stdout ?? "", stderr: failure.stderr ?? String(error) };
			}
		},
	};
	const judged = judgeStub();
	const options = { ...extensionOptions(machine, configDir, { configPath, ompCommand, guardrailsCommand, registry }, judged), ...extra };
	writeFileSync(join(machine, "worktree-base"), "(not set)\n");
	mkdirSync(join(machine, "extension"));
	writeFileSync(join(machine, "extension", "index.ts"), "export {};\n");
	agentRailsExtension(api, options);
	let patch: ConfigPatch = {};
	let slug = parseOrigin(remote);
	const repoConfigPath = join(root, ".agentrails", "config.json");
	const writeConfigText = (text: string) => {
		mkdirSync(dirname(repoConfigPath), { recursive: true });
		writeFileSync(repoConfigPath, text);
	};
	const writeConfig = () => {
		assert.ok(slug, "the harness origin names the config's repo.slug");
		writeConfigText(`${JSON.stringify(harnessConfig(slug, patch), null, 2)}\n`);
	};
	let id = 0;
	async function emit(name: string, event: Omit<Event, "type"> = {}) {
		let combined: Result | undefined;
		for (const handler of handlers.get(name) ?? []) {
			const result: Result | void = await handler({ type: name, ...event }, context);
			if (result?.block || result?.decision === "block") return result;
			if (result) combined = mergeResults(combined, result);
		}
		return combined;
	}
	return {
		root, notes, errors, branch, context, emit, api, options, configDir, repoConfigPath, judged,
		pathFailure(message?: string) { pathFailure = message; },
		cleanup() { for (const dir of [root, machine, ...(ownedConfigDir ? [configDir] : [])]) rmSync(dir, { recursive: true, force: true }); },
		setSession(value: string) { sessionId = value; },
		machine,
		async tool(name: string, params: ToolParams) {
			const tool = tools.get(name);
			assert.ok(tool, `missing tool ${name}`);
			return toolResultSchema.parse(await tool.execute("tool-1", params, undefined, undefined, context)).content.map(part => part.text).join("");
		},
		/** Writes the repo's .agentrails/config.json: the minimal fixture with this patch (see harnessConfig). */
		config(value: ConfigPatch = {}) { patch = value; writeConfig(); },
		worktreeBase(value: string) { writeFileSync(join(machine, "worktree-base"), `${value}\n`); },
		/** Governs the repository: writes its config with the current patch. */
		govern() { writeConfig(); },
		/** The tools the extension switched on for the agent (setActiveTools). */
		activeTools: () => activeTools,
		/** Removes the repository's config: the rails then refuse ordinary work until the owner onboards. */
		unconfigure() { rmSync(repoConfigPath, { force: true }); },
		/** The owner runs /agentrails onboard in this session, which starts onboarding a repository with no valid config. */
		async onboard() {
			const command = commands.get("agentrails");
			assert.ok(command, "the extension registers /agentrails");
			await command.handler("onboard", { ...context, hasUI: true, ui: { ...context.ui, select: async () => undefined, confirm: async () => false, input: async () => undefined } });
		},
		rawConfig(text: string) { writeConfigText(text); },
		configText() { return readFileSync(repoConfigPath, "utf8"); },
		// A new origin renames the repository: an existing harness config follows it.
		async origin(url: string) {
			await execute("git", ["remote", "set-url", "origin", url], { cwd: root });
			slug = parseOrigin(url);
			if (existsSync(repoConfigPath) && slug) writeConfig();
		},
		async read(...urls: string[]) {
			for (const path of urls) await emit("tool_result", {
				toolName: "read", toolCallId: `read-${++id}`, input: { path }, isError: false,
			});
		},
		async call(toolName: string, input: Input, details: Details = {}, isError = false) {
			const event = { toolName, toolCallId: `call-${++id}`, input };
			const blocked = await emit("tool_call", event);
			if (blocked?.block) return blocked;
			return emit("tool_result", { ...event, details, isError });
		},
	};
}

type Harness = ReturnType<typeof harness>;


async function checkDestinationRepository(h: Harness, other: Harness, action: string): Promise<void> {
	h.config();
	for (const prefix of [`cd '${other.root}'`, `pushd '${other.root}'`, `cd '${relative(h.root, other.root)}' && cd .`]) {
		assert.equal(await bashBlocked(h, `${prefix} && ${action}`), true, prefix);
	}
	for (const launcher of ["env -C", "sudo -D"]) {
		assert.equal(await bashBlocked(h, `${launcher} '${other.root}' ${action}`), true, launcher);
	}
	h.config(askAutonomy);
	other.config();
	assert.equal(await h.call("bash", { command: `cd '${other.root}' && ${action}` }), undefined);
	for (const launcher of ["env -C", "sudo -D"]) {
		assert.equal(await h.call("bash", { command: `${launcher} '${other.root}' ${action}` }), undefined, launcher);
	}
	other.config(askAutonomy);
	for (const prefix of ["cd", "cd -", "cd missing-dir", 'cd "$TARGET"']) {
		assertBlocked(await h.call("bash", { command: `${prefix} && ${action}` }), "effective cwd", prefix);
	}
}

function reasonOf(result: Result | undefined): string {
	return result?.reason ?? "";
}

function isBlocked(result: Result | undefined): boolean {
	return result?.block === true;
}

function mergeResults(combined: Result | undefined, result: Result): Result {
	const merged = { ...combined, ...result };
	const previousContext = combined?.additionalContext;
	if (previousContext && result.additionalContext) merged.additionalContext = `${previousContext}\n${result.additionalContext}`;
	// omp delivers every handler's before_agent_start message.
	if (combined?.message && result.message) merged.message = { messages: [combined.message, result.message] };
	return merged;
}

function assertBlocked(result: Result | undefined, fragment: string, label?: string): string {
	assert.equal(isBlocked(result), true, label ?? fragment);
	assert.ok(reasonOf(result).includes(fragment), String(label ?? result?.reason));
	return result?.reason ?? "";
}

async function bashReason(h: Harness, command: string): Promise<string> {
	return (await h.call("bash", { command }))?.reason ?? "";
}

async function bashBlocked(h: Harness, command: string): Promise<boolean> {
	return (await h.call("bash", { command }))?.block === true;
}

function restoreEnvironment(name: string, previous: string | undefined): void {
	if (previous === undefined) delete process.env[name];
	else process.env[name] = previous;
}

const ciHead = "a".repeat(40);
const commitForm = "Allowed form: git add <paths> (or -A) in one bash call, then git commit -m \"<message>\" alone in the next.";
const greenCi = [
	{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "SUCCESS" },
	{ __typename: "CheckRun", name: "optional", status: "COMPLETED", conclusion: "NEUTRAL" },
	{ __typename: "CheckRun", name: "unused", status: "COMPLETED", conclusion: "SKIPPED" },
	{ __typename: "StatusContext", context: "external", state: "SUCCESS" },
];

type PrCiHarness = {
	root: string;
	api: {
		exec(command: string, args: string[], options: { cwd: string; timeout?: number }):
			Promise<{ code: number; killed: boolean; stdout: string; stderr: string }>;
	};
};

type PrView = {
	head?: string; baseHead?: string; selector?: string; failure?: string; url?: string; base?: string; headRef?: string; state?: string; body?: string; files?: object[];
	author?: { login: string; is_bot: boolean };
	/** The PR's commits as `gh api …/pulls/<n>/commits` reports them: author login and whether GitHub verified the signature. */
	commits?: { login: string; verified: boolean }[];
};
// The base branch's tip a PR view reports.
const ciBase = "b".repeat(40);
// A PR whose description has the request and evidence sections the completion pre-checks read.
const prBody = "## Summary\n\nFixes the answer.\n\n## Evidence\n\n- `bun test` passed on the head.";
const prFiles = [{ path: "existing.ts", additions: 1, deletions: 0, changeType: "MODIFIED" }];

const ownerAuthor = { login: "owner", is_bot: false };
// `gh api …/pulls/<n>/commits` with the jq the rails pass: one `<login>\t<verified>` row per commit; undefined for other gh calls.
function commitsReply(args: string[], view: PrView) {
	if (args[0] !== "api" || !/\/pulls\/\d+\/commits$/.test(args[1] ?? "")) return undefined;
	return { code: 0, killed: false, stdout: (view.commits ?? []).map(commit => `${commit.login}\t${commit.verified}\n`).join(""), stderr: "" };
}
function mockPrCi(h: PrCiHarness, rollup: object[], view: PrView = {}) {
	const { head = ciHead, baseHead = ciBase, selector, failure, url = "https://github.com/owner/repo/pull/3", base = "main", headRef = "agent/test", state = "OPEN",
		body = prBody, files = prFiles } = view;
	const exec = h.api.exec.bind(h.api);
	h.api.exec = async (command, args, options) => {
		if (command !== "gh") return exec(command, args, options);
		if (args[0] === "repo") return { code: 0, killed: false, stdout: JSON.stringify({ name: "repo", description: "a fixture repository" }), stderr: "" };
		const commits = commitsReply(args, view);
		if (commits) return commits;
		assert.equal(options.cwd, h.root);
		assert.equal(options.timeout, 20000);
		assert.deepEqual(args.slice(0, -1), ["pr", "view", ...(selector ? [selector] : []), "--json"]);
		assert.ok(args.at(-1)?.split(",").includes("headRefOid"));
		assert.ok(args.at(-1)?.split(",").includes("statusCheckRollup"));
		return failure
			? { code: 1, killed: false, stdout: "", stderr: failure }
			: { code: 0, killed: false, stdout: JSON.stringify({
				number: 3, title: "Fix the answer", body, commits: [{ messageHeadline: "fix: the answer" }], files,
				headRefOid: head, baseRefOid: baseHead, baseRefName: base, headRefName: headRef, state, author: view.author ?? ownerAuthor, statusCheckRollup: rollup, url,
			}), stderr: "" };
	};
}

function forbidGh(h: PrCiHarness) {
	const exec = h.api.exec.bind(h.api);
	h.api.exec = async (command, args, options) => {
		assert.notEqual(command, "gh", "plain publishing must not query gh");
		return exec(command, args, options);
	};
}

// CI routed to the NUC ci-gate runner: an exact-head required context and the commands.ci it runs.
const ciGate: ConfigPatch = { ci: { enabled: true, runner: "ci-gate", requiredContext: "gate" }, commands: { ci: ["make", "ci"] } };
const ciRunner = resolve(import.meta.dir, "../scripts/ci_runner.py");
async function originRemote(h: { origin(url: string): Promise<void> }, remote = defaultOrigin) {
	await h.origin(remote);
}

type EvidenceHarness = { root: string; emit(name: string, event: Omit<Event, "type">): Promise<Result | undefined> };
let evidenceCall = 0;

// Writes proof evidence the way prove() and structure_review() do: inside an eval cell the rails watch.
async function watchedProofCall(h: EvidenceHarness, write: () => void, code = "prove(repo, parent, head, frozen, objective, target_ref='origin/main')") {
	const event = { toolName: "eval", toolCallId: `proof-${++evidenceCall}`, input: { code } };
	assert.equal(await h.emit("tool_call", event), undefined, "the proof cell itself is allowed");
	write();
	await h.emit("tool_result", { ...event, isError: false });
}

async function proveResult(h: EvidenceHarness, head = ciHead, status = "pass") {
	await watchedProofCall(h, () => {
		mkdirSync(join(h.root, ".git/omp-prove"), { recursive: true });
		writeFileSync(join(h.root, ".git/omp-prove", `${head}.result.json`), JSON.stringify({ status, head, blocking: [] }));
	});
}

async function structureResult(h: EvidenceHarness, head = ciHead) {
	await watchedProofCall(h, () => {
		mkdirSync(join(h.root, ".git/omp-structure"), { recursive: true });
		writeFileSync(join(h.root, ".git/omp-structure", `${head}.json`),
			JSON.stringify({ head, halt: false, status: "pass", findings: [] }));
	}, "await structure_review(repo, parent, head)");
}

export { commitForm, configFixture, harnessConfig, askAutonomy, toolResultSchema, execFailureSchema, execute, wrappedPublishing, railsConfig, defaultOrigin, repoCommand, decideScript, decideCommand, judgeModel, judgeStub, bandedBridge, kernelScript, bandedDecideCommand, shadowBridge, shadowDecideCommand, enforcedBridge, enforcedDecideCommand, registryCommands, extensionOptions, harness, checkDestinationRepository, reasonOf, isBlocked, mergeResults, assertBlocked, bashReason, bashBlocked, restoreEnvironment, ciHead, greenCi, ciBase, prBody, prFiles, mockPrCi, forbidGh, ciGate, ciRunner, originRemote, evidenceCall, watchedProofCall, proveResult, structureResult };
export type { ConfigPatch, Input, Details, Event, Result, Handler, FixtureContext, Tool, ToolParams, Command, ExecuteOptions, ExtensionOptions, CommandChoices, JudgeStub, Registry, Harness, PrCiHarness, PrView, EvidenceHarness };
