// How the rails run the guardrails engine: `uv run --project <engine>` with the engine's
// environment at the checkout root (.venv-engine, beside the root project's .venv). uv would
// otherwise create it as engine/.venv, inside the extension's source folders, where every
// scanner that walks them (coverage's unexecuted-file search above all) reads its installed
// packages as if the repository owned them.
import { realpathSync } from "node:fs";
import { resolve } from "node:path";

/** The engine's uv environment for the engine project at `engineDir`: one per checkout. A linked
 * engine (a test home's, say) resolves to the checkout it links to, so it reuses that environment. */
export function engineEnvironment(engineDir: string): string {
	return resolve(realpathSync(engineDir), "..", "..", "..", "..", ".venv-engine");
}

/** The argv that runs `args` (a guardrails or python command) in the engine project. */
export function engineRun(engineDir: string, args: string[], extras: string[] = []): string[] {
	return [
		"env", `UV_PROJECT_ENVIRONMENT=${engineEnvironment(engineDir)}`,
		"uv", "run", "--project", engineDir, ...extras.flatMap(extra => ["--extra", extra]), ...args,
	];
}
