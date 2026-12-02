import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "node:test";
import { loadExtensions } from "@oh-my-pi/pi-coding-agent/extensibility/extensions";

// The compiled omp binary serves extensions only the @oh-my-pi modules it bundles; any other
// @oh-my-pi path falls back to node_modules source the binary cannot resolve, and the extension
// fails to load. Plain bun resolves those paths, so only this check catches them before merge.
const root = join(import.meta.dir, "..");
const packageDir = join(root, "node_modules/@oh-my-pi/pi-coding-agent");
const RUNTIME_IMPORT = /^\s*(?:import|export)\s+(?!type\s)(?:[^;]*?\sfrom\s+)?["'](@oh-my-pi\/[^"']+)["']/gm;

// omp builds the bundled list with this script; loaded by path so the type check skips its source.
const collector = join(packageDir, "scripts/legacy-pi-virtual-module.ts");
type Collect = (layout: { packageDir: string; repoRoot: string }) => Promise<{ key: string }[]>;

async function bundled(): Promise<Set<string>> {
	const { collectBundledPiEntries }: { collectBundledPiEntries: Collect } = await import(collector);
	const entries = await collectBundledPiEntries({ packageDir, repoRoot: join(root, "no-monorepo") });
	return new Set(entries.map(entry => entry.key));
}

async function runtimeImports(): Promise<string[]> {
	const found: string[] = [];
	for await (const file of new Bun.Glob("agent/extensions/**/*.{ts,tsx}").scan({ cwd: root })) {
		if (file.includes("node_modules")) continue;
		const source = await readFile(join(root, file), "utf8");
		for (const match of source.matchAll(RUNTIME_IMPORT)) found.push(`${file} -> ${match[1]}`);
	}
	return found.toSorted();
}

describe("omp export surface", () => {
	test("every runtime @oh-my-pi import in extensions is a module the omp binary bundles", async () => {
		const keys = await bundled();
		const imports = await runtimeImports();
		assert.ok(imports.length > 0);
		assert.deepEqual(imports.filter(line => !keys.has(line.split(" -> ")[1] ?? "")), []);
	});
});

test("the Agent Rails shim warns until the configured standalone adapter exists", async () => {
	const scratch = await mkdtemp(join(tmpdir(), "omp-agent-rails-"));
	const previous = process.env["AGENT_RAILS_ROOT"];
	process.env["AGENT_RAILS_ROOT"] = scratch;
	const shim = join(root, "agent/extensions/agent-rails/index.ts");
	try {
		const missing = await loadExtensions([shim], scratch);
		assert.deepEqual(missing.errors, []);
		const start = missing.extensions[0]?.handlers.get("session_start")?.[0];
		assert.ok(start);
		const notices: string[][] = [];
		await start({}, { ui: { notify: (text: string, level: string) => notices.push([text, level]) } });
		assert.deepEqual(notices, [[`Agent Rails is unavailable. Install it at ${scratch} or set AGENT_RAILS_ROOT.`, "warning"]]);

		const directory = join(scratch, "src/adapters/omp");
		await mkdir(directory, { recursive: true });
		await writeFile(join(directory, "index.ts"), 'export default pi => pi.registerCommand("adapter", { handler: async () => {} });');
		const installed = await loadExtensions([shim], scratch);
		assert.deepEqual(installed.errors, []);
		assert.ok(installed.extensions[0]?.commands.has("adapter"));
	} finally {
		if (previous === undefined) delete process.env["AGENT_RAILS_ROOT"];
		else process.env["AGENT_RAILS_ROOT"] = previous;
		await rm(scratch, { recursive: true, force: true });
	}
});
