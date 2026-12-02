import assert from "node:assert/strict";
import { describe, test } from "bun:test";
import { Approvals, registryDecide } from "../agent/extensions/agent-rails/lib/judge.ts";
import { applyOwnerLine, isOwnerLine, parseOwnerLine } from "../agent/extensions/agent-rails/lib/owner-approvals.ts";

describe("owner line parsers", () => {
	test("parse the four forms, and never a judge.ts approval line", () => {
		assert.deepEqual(parseOwnerLine("$approve exception NAME.conventions src/legacy/** check=child-repeats-parent -- vendored names"), {
			section: "exceptions", verb: "approve", key: { rule: "NAME.conventions", path: "src/legacy/**", check: "child-repeats-parent" }, reason: "vendored names",
		});
		assert.deepEqual(parseOwnerLine("  $revoke exception CODE.no-comments docs/x.py  "), {
			section: "exceptions", verb: "revoke", key: { rule: "CODE.no-comments", path: "docs/x.py" },
		});
		assert.deepEqual(parseOwnerLine("$approve approval skip tests/test_slow.py::test_a[b c] -- needs a container"), {
			section: "approvals", verb: "approve", key: { kind: "skip", target: "tests/test_slow.py::test_a[b c]" }, reason: "needs a container",
		});
		assert.deepEqual(parseOwnerLine("$revoke approval budget m-1"), { section: "approvals", verb: "revoke", key: { kind: "budget", target: "m-1" } });
		const judged = ["$approve in-scope:0123456789ab", "$approve autonomy:merge:7", "$approve completion-evidence:abcdefabcdef12"];
		for (const line of judged) {
			assert.equal(parseOwnerLine(line), undefined, line);
			assert.equal(isOwnerLine(line), false, line);
		}
		const approvals = new Approvals();
		assert.deepEqual(approvals.fromPrompt("s", judged.join("\n")), ["in-scope:0123456789ab", "autonomy:merge:7", "completion-evidence:abcdefabcdef12"]);
		assert.deepEqual(approvals.fromPrompt("s", "$approve exception CODE.no-comments x -- r\n$approve approval skip t -- r\n$revoke approval skip t"), []);
		for (const line of ["$approve exception CODE.no-comments x", "$approve approval forever t -- r", "$revoke exception", "$approve approval skip -- r"]) {
			assert.equal(isOwnerLine(line), true, line);
			assert.equal(parseOwnerLine(line), undefined, line);
		}
	});

	test("an approve adds or replaces its entry; a revoke removes it or finds nothing", () => {
		const signature = { approvedBy: "o", approvedAt: "2026-11-24T09:00:00Z" };
		const line = parseOwnerLine("$approve approval exemption tests.fast_tier_budget -- first");
		assert.ok(line);
		const once = applyOwnerLine({ exceptions: [], approvals: [] }, line, signature);
		const second = parseOwnerLine("$approve approval exemption tests.fast_tier_budget -- second");
		assert.ok(second);
		const again = once && applyOwnerLine(once, second, signature);
		assert.deepEqual(again?.approvals, [{ kind: "exemption", target: "tests.fast_tier_budget", reason: "second", ...signature }]);
		const revoke = parseOwnerLine("$revoke approval exemption tests.fast_tier_budget");
		assert.ok(revoke && again);
		assert.deepEqual(applyOwnerLine(again, revoke, signature)?.approvals, []);
		assert.equal(applyOwnerLine({ exceptions: [], approvals: [] }, revoke, signature), undefined);
	});
});

test("owner approvals are prompt lines per session; an empty registry command is refused", () => {
	const approvals = new Approvals();
	assert.deepEqual(approvals.fromPrompt("s", "ok\n$approve completion-evidence:abcdefabcdef12\n say $approve in-scope:x"), ["completion-evidence:abcdefabcdef12"]);
	assert.equal(approvals.has("s", "completion-evidence:abcdefabcdef12"), true);
	assert.equal(approvals.has("other", "completion-evidence:abcdefabcdef12"), false);
	assert.deepEqual(approvals.fromPrompt("s", [
		"$approve autonomy:branch:agent/x", "$approve autonomy:pr:agent/feature-2.1", "$approve autonomy:merge:42",
		"$approve autonomy:deploy:x", "$approve autonomy:merge:", "$approve autonomy:merge:4 2", "please $approve autonomy:merge:7",
	].join("\n")), ["autonomy:branch:agent/x", "autonomy:pr:agent/feature-2.1", "autonomy:merge:42"], "autonomy keys name a known action and one subject word");
	approvals.consume("s", "autonomy:merge:42");
	assert.equal(approvals.has("s", "autonomy:merge:42"), false, "an autonomy approval is one use");
	assert.equal(approvals.has("s", "completion-evidence:abcdefabcdef12"), true, "consuming one key leaves the others");
	assert.throws(() => registryDecide({ exec: async () => ({ code: 0, killed: false, stdout: "", stderr: "" }) }, [], () => async () => ({ answers: {}, model: "m" })), /empty/);
});
