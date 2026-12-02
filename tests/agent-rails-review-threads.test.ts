import assert from "node:assert/strict";
import { test } from "bun:test";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { reviewThreadsReason } from "../agent/extensions/agent-rails/lib/guards.ts";

const head = "a".repeat(40);
const target = { repository: "owner/repo", head, number: 8 };
const thread = { isResolved: false, isOutdated: false, path: "src/order.ts", line: null, comments: { nodes: [{ body: "Keep\n the order", author: null }] } };
type Thread = typeof thread;
type Pr = { headRefOid: string; state: string; reviewDecision: null | "CHANGES_REQUESTED"; reviewThreads: { nodes: Thread[]; pageInfo: { hasNextPage: boolean; endCursor: string | null } } };

function response(overrides: Partial<Pr> = {}): Pick<ExtensionAPI, "exec"> {
	const pullRequest = {
		headRefOid: head, state: "OPEN", reviewDecision: null,
		reviewThreads: { nodes: [], pageInfo: { hasNextPage: false, endCursor: null } },
		...overrides,
	};
	return { exec: async () => ({ code: 0, killed: false, stderr: "", stdout: JSON.stringify({ data: { repository: { pullRequest } } }) }) };
}

test("an active review thread without a line or author preserves its path and comment", async () => {
	const pi = response({ reviewThreads: { nodes: [thread], pageInfo: { hasNextPage: false, endCursor: null } } });
	const result = await reviewThreadsReason(pi, "/checkout", target);
	assert.equal(result?.code, "merge-unresolved-comments");
	assert.match(result?.reason ?? "", /src\/order\.ts \(@unknown\): Keep the order/);
});

test("review threads fail closed if GitHub repeats a cursor or reports a different head", async () => {
	const broken = response({ reviewThreads: { nodes: [], pageInfo: { hasNextPage: true, endCursor: "repeated" } } });
	assert.match((await reviewThreadsReason(broken, "/checkout", target))?.reason ?? "", /pagination did not advance/);
	const changed = response({ headRefOid: "b".repeat(40) });
	assert.equal((await reviewThreadsReason(changed, "/checkout", target))?.code, "merge-head-stale");
});

test("an empty review connection permits an open PR", async () => {
	assert.equal(await reviewThreadsReason(response(), "/checkout", target), undefined);
});

test("closed PRs and unreadable reviews fail closed while resolved and outdated threads are ignored", async () => {
	assert.match((await reviewThreadsReason(response({ state: "CLOSED" }), "/checkout", target))?.reason ?? "", /only an open PR can merge/);
	const failing = { exec: async () => ({ code: 1, killed: false, stdout: "", stderr: "offline" }) };
	assert.match((await reviewThreadsReason(failing, "/checkout", target))?.reason ?? "", /cannot verify GitHub review threads/);
	const resolved = response({ reviewThreads: {
		nodes: [{ ...thread, isResolved: true }, { ...thread, isOutdated: true }],
		pageInfo: { hasNextPage: false, endCursor: null },
	} });
	assert.equal(await reviewThreadsReason(resolved, "/checkout", target), undefined);
});
