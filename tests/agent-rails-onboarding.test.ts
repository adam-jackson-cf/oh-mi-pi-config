import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { test } from "bun:test";
import { onboardingInstruction } from "../agent/extensions/agent-rails/lib/onboarding.ts";

const ENGINE = resolve(import.meta.dir, "../agent/extensions/agent-rails/engine");
const SLUG = "example-owner/ledger";

test("the onboarding instruction maps each skill's outputs to its sections and leaves each language pack's settings to the engine", () => {
	const text = onboardingInstruction(SLUG, "/repo", ["commands", "tests"], "/rails/setup/code-index.sh");
	for (const fragment of [
		"still missing: commands, tests", "skill://setup-repo-proofs", "commands: the repository's commit, ci and audit entry points",
		"commit is the check entrypoint its hook runs", "checkers, structure and houseStyle", "--list-rules", "skill://test-guidance", "translate its tier map, adoption choice and signed plan into the tests section schema", "engine/data/config-template.json, tests", "guardrails init --repo /repo --out", "language packs", "bash /rails/setup/code-index.sh --repo /repo", "DUPLICATION.code-index", "/.agentrails/", "end your turn: the owner's Q&A form opens then",
	]) assert.ok(text.includes(fragment), fragment);
	const steps: Record<string, { packs: string[] }> = JSON.parse(readFileSync(join(ENGINE, "data", "check-steps.json"), "utf8")).steps;
	const packWords = Object.entries(steps).flatMap(([step, entry]) => entry.packs.length ? [step, ...entry.packs] : []);
	assert.ok(packWords.length, "check-steps.json declares pack-specific steps");
	for (const word of new Set(packWords)) assert.doesNotMatch(text, new RegExp(`\\b${word}\\b`, "i"), `the instruction names ${word}, one pack's step or pack`);
});
