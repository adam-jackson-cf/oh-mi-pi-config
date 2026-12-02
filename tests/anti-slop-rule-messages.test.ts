import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { escapeHatchRules } from "../tools/oxlint/anti-slop/escape-hatch-rules.ts";
import { typeContractRules } from "../tools/oxlint/anti-slop/type-contract-rules.ts";

const remediation = /^Root cause: (?<cause>.+?)\. Fix: (?<fix>.+)\.$/;
const placeholder = /\b(todo|tbd|tbc|fixme|xxx|placeholder|lorem)\b|\.\.\./i;
const minimumWords = 8;

function messageProblems(message: string): string[] {
	const parts = remediation.exec(message)?.groups;
	if (parts === undefined) {
		return ["message must read 'Root cause: <cause>. Fix: <fix>.'"];
	}
	const problems: string[] = [];
	for (const [label, text] of [
		["root cause", parts["cause"] ?? ""],
		["fix", parts["fix"] ?? ""],
	] as const) {
		if (text.split(/\s+/).length < minimumWords) {
			problems.push(`${label} must state at least ${minimumWords} words`);
		} else if (placeholder.test(text)) {
			problems.push(`${label} holds placeholder text`);
		}
	}
	return problems;
}

const rules = { ...escapeHatchRules, ...typeContractRules };
const messages = Object.entries(rules).flatMap(([name, rule]) =>
	Object.values(rule.meta?.messages ?? {}).map(message => ({ name, message })),
);

describe("anti-slop rule messages", () => {
	test("every rule message states its root cause and a holistic fix", () => {
		assert.equal(messages.length >= Object.keys(rules).length, true);
		for (const { name, message } of messages) {
			assert.deepEqual(messageProblems(message), [], name);
		}
		const texts = messages.map(item => item.message);
		assert.equal(new Set(texts).size, texts.length);
	});

});
