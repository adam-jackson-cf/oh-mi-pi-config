// Review on restart: each repository stores the last agent-rails extension revision a session
// acknowledged, under the omp agent dir. A newer revision asks for a review of the change first.
import { createHash, randomUUID } from "node:crypto";
import { readdir, readFile, rename, writeFile } from "node:fs/promises";
import { join, relative } from "node:path";
import { z, type ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { SUBPROCESS_TIMEOUT_MS, absentFile } from "./rails-runtime.ts";
import { agentDir } from "./decision-store.ts";

/** The review state under the omp agent dir, by the decision store's rule (PI_CODING_AGENT_DIR). */
export const defaultReviewsPath = (): string => join(agentDir(), "agent-rails-reviews.json");

type ExecApi = Pick<ExtensionAPI, "exec">;
// Not extension behaviour: installed packages, caches and build output.
const IGNORED = new Set(["node_modules", "__pycache__", ".venv", "build"]);
const reviewsSchema = z.object({ schemaVersion: z.literal(1), repos: z.record(z.string(), z.string().min(1)) }).strict();

async function gitText(pi: ExecApi, cwd: string, args: string[]): Promise<string | undefined> {
	const result = await pi.exec("git", args, { cwd, timeout: SUBPROCESS_TIMEOUT_MS });
	return result.code === 0 && !result.killed ? result.stdout.trim() : undefined;
}

async function contentHash(dir: string): Promise<string> {
	const hash = createHash("sha256");
	const walk = async (at: string): Promise<void> => {
		const entries = (await readdir(at, { withFileTypes: true })).toSorted((left, right) => left.name.localeCompare(right.name));
		for (const entry of entries) {
			if (IGNORED.has(entry.name)) continue;
			const path = join(at, entry.name);
			if (entry.isDirectory()) await walk(path);
			else if (entry.isFile()) hash.update(`${relative(dir, path)}\0`).update(await readFile(path)).update("\0");
		}
	};
	await walk(dir);
	return `sha256:${hash.digest("hex")}`;
}

/** git:<last commit touching the extension> in a Git config root, else sha256:<content hash>. */
export async function extensionRevision(pi: ExecApi, configRoot: string, extensionDir: string): Promise<string> {
	const top = await gitText(pi, configRoot, ["rev-parse", "--show-toplevel"]);
	if (top !== undefined) {
		const path = relative(top, extensionDir);
		const sha = await gitText(pi, top, ["log", "-1", "--format=%H", "--", path]);
		if (sha) return `git:${sha}`;
	}
	return contentHash(extensionDir);
}

/** The extension-path diff between two git revisions, when both are git revisions. */
const SETUP_PATHS = [
	"rails.yml", "lib/repo-config.ts", "lib/onboarding.ts", "lib/questionnaire.ts", "lib/merge-settings.ts", "lib/judgment-settings.ts",
	"lib/settings-commands.ts", "engine/data/config-template.json", "engine/data/guardrail-rules.json",
	"engine/guardrails/context/config", "engine/guardrails/commands/init",
];
export async function extensionDiff(pi: ExecApi, configRoot: string, extensionDir: string, range: { from: string; to: string }): Promise<string | undefined> {
	const [from, to] = [range.from, range.to].map(revision => revision.startsWith("git:") ? revision.slice(4) : undefined);
	if (!from || !to) return undefined;
	const top = await gitText(pi, configRoot, ["rev-parse", "--show-toplevel"]);
	if (top === undefined) return undefined;
	const path = relative(top, extensionDir);
	const setup = SETUP_PATHS.map(item => join(path, item));
	const [listed, names] = await Promise.all([
		gitText(pi, top, ["diff", "--stat", from, to, "--", ...setup]),
		gitText(pi, top, ["diff", "--name-only", from, to, "--", path, ...setup.map(item => `:(exclude)${item}`)]),
	]);
	if (listed === undefined || names === undefined) return undefined;
	const others = names.split("\n").filter(Boolean).length;
	return [listed.trim(), others ? `${others} other files changed (no config schema, rails, commit check or onboarding change)` : ""].filter(Boolean).join("\n");
}

export async function storedRevision(path: string, slug: string): Promise<string | undefined> {
	const text = await readFile(path, "utf8").catch(absentFile);
	if (text === null) return undefined;
	const parsed = reviewsSchema.safeParse(JSON.parse(text));
	if (!parsed.success) throw new Error(`the review state ${path} is invalid: ${parsed.error.message}`);
	return parsed.data.repos[slug];
}

export async function storeRevision(path: string, slug: string, revision: string): Promise<void> {
	const text = await readFile(path, "utf8").catch(absentFile);
	const repos = text === null ? {} : reviewsSchema.parse(JSON.parse(text)).repos;
	const temp = `${path}.${randomUUID()}.tmp`;
	await writeFile(temp, `${JSON.stringify({ schemaVersion: 1, repos: { ...repos, [slug]: revision } }, null, 2)}\n`);
	await rename(temp, path);
}
