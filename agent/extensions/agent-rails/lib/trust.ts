// Rails-owned trust: the omp settings the rails pin, the paths no agent tool may write, the eval
// cells the rails refuse, and the rail state (the session repo's origin) seen at session start. A repository's agent-rails
// config (<main checkout>/.agentrails/) is rail state too: agents read it but never write it, and the
// rails re-read it on every action.
import { homedir } from "node:os";
import { isAbsolute, join, relative, sep } from "node:path";
import { z } from "@oh-my-pi/pi-coding-agent";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { canonicalPath, mentionsGit } from "./rails-runtime.ts";

// The harness checks get this long; omp's tool_call budget must exceed it.
const COMMIT_CHECKS_TIMEOUT_MS = 600_000;
const TOOL_CALL_TIMEOUT_MS = COMMIT_CHECKS_TIMEOUT_MS + 60_000;
// omp routes that land commits or pushes without a bash call: the eval commit prelude, the github
// tool's pr_push, and isolated tasks merged back as branches (cherry-picked without hooks).
const PINNED: [string, boolean | string][] = [["commit.enabled", false], ["github.enabled", false], ["task.isolation.merge", "patch"]];

type SettingsScope = Parameters<NonNullable<ReturnType<typeof lookup>>["get"]>[0];

function setting(id: string): NonNullable<ReturnType<typeof lookup>> {
	const found = lookup(id);
	if (!found) throw new Error(`Agent rails: omp setting ${id} is unavailable`);
	return found;
}

function pinSettings(settings: SettingsScope): void {
	for (const [id, value] of PINNED) setting(id).override(settings, value);
	const timeout = setting("extensionHandlers.toolCallTimeoutMs");
	if (z.number().catch(0).parse(timeout.get(settings)) < TOOL_CALL_TIMEOUT_MS) timeout.override(settings, TOOL_CALL_TIMEOUT_MS);
}

// reviewsFile: the restart-review acknowledgements.
type Protection = { reviewsFile: string; extensionDir: string; harnessConfig: string; storeFile: string };

function protectedRoots(protection: Protection, storeOnly: boolean): string[] {
	const store = [protection.storeFile, `${protection.storeFile}-wal`, `${protection.storeFile}-shm`];
	if (storeOnly) return store;
	const home = homedir();
	return [...store, protection.reviewsFile, protection.extensionDir, protection.harnessConfig,
		join(home, ".gitconfig"), join(home, ".config/git/config"), join(home, ".config/gh/config.yml")];
}

const inside = (path: string, root: string) => {
	const rel = relative(root, path);
	return rel === "" || !(rel === ".." || rel.startsWith(`..${sep}`) || isAbsolute(rel));
};

// The directory that holds a repository's agent-rails config, in any repository or worktree.
const CONFIG_SEGMENT = ".agentrails";

// Why an agent tool may not write path: Git internals (hooks, config, refs), a
// repository's agent-rails config, the review state, the live extension, the harness
// config, or Git and gh config.
function protectedPathReason(path: string, protection: Protection, storeOnly = false): string | undefined {
	const forms = [path, canonicalPath(path)];
	if (!storeOnly && forms.some(form => form.split(sep).includes(".git"))) {
		return `Agent rails: ${path} is inside Git's internal directory (hooks, config, refs); agents never write it.`;
	}
	if (!storeOnly && forms.some(form => form.split(sep).includes(CONFIG_SEGMENT))) {
		return `Agent rails: ${path} is inside a repository's agent-rails config (${CONFIG_SEGMENT}/); agents read it but never write it, and only the owner changes it.`;
	}
	const root = protectedRoots(protection, storeOnly).find(candidate => forms.some(form => inside(form, candidate) || inside(form, canonicalPath(candidate))));
	return root ? `Agent rails: ${path} is rail state (${root}); only the owner changes it.` : undefined;
}

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// Text naming rail state: Git internals and agent-rails configs anywhere, Git and gh
// config, and the review state, extension and harness config by absolute or ~/ path.
function markerPattern(protection: Protection, storeOnly = false): RegExp {
	const home = homedir();
	const roots = protectedRoots(protection, storeOnly).flatMap(root => root.startsWith(`${home}/`) ? [root, `~${root.slice(home.length)}`] : [root]);
	if (storeOnly) return new RegExp(`${roots.map(escape).join("|")}|agent-rails\\.db\\b`);
	return new RegExp(`(?:^|[\\s'"=:/(])\\.git(?:/|$|[\\s'";)])|\\.agentrails|agent-rails(?:-reviews\\.json|\\.db\\b)|\\.gitconfig|git/config\\b|gh/config\\.yml|${roots.map(escape).join("|")}`, "m");
}

const SHELL_WRITES = /(?<!<)>(?!&)|\b(?:tee|cp|mv|rm|ln|install|rsync|dd|truncate|chmod|chown|touch|mkdir|unlink|shred|patch|python[\d.]*|node|bun|perl|ruby|deno|sqlite3)\b|-delete\b|\bsed\s+(?:-[a-zA-Z]*i|--in-place)/;

function shellStateReason(command: string, protection: Protection, storeOnly = false): string | undefined {
	const marker = markerPattern(protection, storeOnly);
	return marker.test(command) && SHELL_WRITES.test(storeOnly ? command.replace(marker, "") : command)
		? "Agent rails: this command writes near rail state (Git internals, an agent-rails config, the decision store, the review state, the extension or Git/gh config); only the owner changes it."
		: undefined;
}

const EVAL_PROCESS = /\bsh\s*\(|\bsubprocess\b|\bos\s*\.\s*(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork\w*)\b|\bPopen\b|\bpty\b|\bBun\s*\.\s*(?:spawn\w*|\$)|\bchild_process\b|\$`|\bexecSync\b|\bspawnSync\b|\bexecFile\w*|^\s*!|%%?(?:sx|system|bash|sh|script|run|sc)\b|\bget_ipython\b|\bgetoutput\b/m;
const EVAL_WRITES = /\b(?:open|write_text|write_bytes|writeFile\w*|appendFile\w*|unlink\w*|rename\w*|remove\w*|rmtree|rmdir|shutil|copy\w*|move|symlink\w*|chmod|truncate|replace|mkdir|makedirs|touch|createWriteStream|sqlite3|Database|write)\b/;
const EVAL_COMMIT = /\bcommit\s*\.\s*draft\b|\bno_verify\b|\bnoVerify\b/;

// Why an eval cell is refused: the commit prelude, a process launch naming git/gh/hub/omp, a write
// near rail state.
function evalReason(code: string, protection: Protection, storeOnly = false): string | undefined {
	if (!storeOnly && EVAL_COMMIT.test(code)) return "Agent rails: the eval commit namespace commits outside the rails; commit with git commit in the bash tool.";
	if (!storeOnly && EVAL_PROCESS.test(code) && mentionsGit(code)) return "Agent rails: eval may not run git, gh, hub or omp; run them with the bash tool so the rails check them.";
	if (markerPattern(protection, storeOnly).test(code) && (EVAL_WRITES.test(code) || EVAL_PROCESS.test(code))) {
		return "Agent rails: eval may not write rail state (Git internals, an agent-rails config, the decision store, the review state, the extension or Git/gh config).";
	}
	return undefined;
}

// Rail state seen at session start (the session repo's origin): a change during the session refuses
// every git and gh action until the owner restores it or restarts omp. State that could not be read
// at session start has no trusted value, so it refuses them until the owner restarts omp. A reader
// that fails during the session throws: the caller decides what that refuses.
class Snapshot {
	readonly #seen = new Map<string, string>();
	readonly #readers = new Map<string, () => Promise<string>>();
	readonly #unread = new Map<string, string>();

	async capture(key: string, read: () => Promise<string>): Promise<void> {
		this.#readers.set(key, read);
		this.#unread.delete(key);
		this.#seen.set(key, await read());
	}

	/** key could not be read at session start: why. */
	unread(key: string, read: () => Promise<string>, why: string): void {
		this.#readers.set(key, read);
		this.#seen.delete(key);
		this.#unread.set(key, why);
	}

	async driftReason(): Promise<string | undefined> {
		for (const [key, why] of this.#unread) {
			return `Agent rails: ${key} could not be read at session start (${why}), so the rails have no trusted state for it; the owner restarts omp.`;
		}
		for (const [key, read] of this.#readers) {
			if (await read() !== this.#seen.get(key)) {
				return `Agent rails: ${key} changed during this session; rails trust the state seen at session start. Restore it, or the owner restarts omp after changing it.`;
			}
		}
		return undefined;
	}
}


export { COMMIT_CHECKS_TIMEOUT_MS, TOOL_CALL_TIMEOUT_MS, Snapshot, evalReason, pinSettings, protectedPathReason, shellStateReason };
export type { Protection };
