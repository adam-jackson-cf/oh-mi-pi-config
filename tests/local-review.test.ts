import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "bun:test";
import { localReview } from "../agent/extensions/agent-rails/lib/local-review.ts";
import { withStore } from "../agent/extensions/agent-rails/lib/decision-store.ts";

const target = {
	cwd: "/checkout", repo: "owner/repo", pr: 17, base: "a".repeat(40), head: "b".repeat(40),
	title: "Restore checkout", body: "Keep the basket when payment is cancelled.",
};
const git = { exec: async (_command: string, args: string[]) => ({
	code: 0, killed: false, stdout: `${args[1]}\n`, stderr: "",
}) };
const reviewWith = (path: string, transport: NonNullable<Parameters<typeof localReview>[1]>) => localReview(path, transport, git);
const pass = { status: "pass", summary: "Checkout and cancellation still work", findings: [] };
const finding = {
	file: "src/checkout.ts", line: 18, journey_impact: "Customers lose their basket after cancellation",
	problem: "The cancellation handler clears the basket", fix: "Clear the basket only after confirmed payment",
};
const findings = { status: "findings", summary: "Cancellation loses the basket", findings: [finding] };

async function atStore(use: (path: string) => Promise<void>) {
	const scratch = mkdtempSync(join(tmpdir(), "agent-rails-review-"));
	try { await use(join(scratch, "rails.db")); }
	finally { rmSync(scratch, { recursive: true, force: true }); }
}

function reviews(path: string) {
	return withStore(db => db.query<{ status: string }, []>("SELECT repo, pr, head_sha, base_sha, model, status, summary, findings_json FROM pr_reviews ORDER BY id").all(), path);
}

test("local review sends the exact diff and objective, persists a pass, and reuses it after restart", () => atStore(async path => {
	const review = reviewWith(path, async request => {
		assert.equal(request.cwd, target.cwd);
		assert.match(request.prompt, new RegExp(`git diff ${target.base}\\.\\.${target.head} --`));
		assert.ok(request.prompt.includes(target.title) && request.prompt.includes(target.body));
		assert.ok(request.prompt.includes("observable outcome") && request.prompt.includes("private wiring"));
		const schema = readFileSync(request.schemaPath, "utf8");
		assert.match(schema, /"additionalProperties": false/);
		return JSON.stringify(pass);
	});
	assert.equal(await review(target), undefined);
	assert.deepEqual(reviews(path), [{
		repo: target.repo, pr: target.pr, head_sha: target.head, base_sha: target.base,
		model: "gpt-6.1-sol", status: "pass", summary: pass.summary, findings_json: "[]",
	}]);
	const restarted = reviewWith(path, async () => JSON.stringify(findings));
	assert.equal(await restarted(target), undefined);
	assert.match(await restarted({ ...target, repo: "other/repo" }) ?? "", /Fix: Clear the basket only after confirmed payment/);
	assert.match(await restarted({ ...target, head: "c".repeat(40) }) ?? "", /Customers lose their basket/);
}));

test("local review persists actionable findings and retries a nonpassing result", () => atStore(async path => {
	const review = reviewWith(path, async () => JSON.stringify(findings));
	assert.match(await review(target) ?? "", /src\/checkout\.ts:18.*cancellation handler clears/);
	assert.deepEqual(reviews(path), [{
		repo: target.repo, pr: target.pr, head_sha: target.head, base_sha: target.base,
		model: "gpt-6.1-sol", status: "findings", summary: findings.summary, findings_json: JSON.stringify([finding]),
	}]);
	assert.equal(await reviewWith(path, async () => JSON.stringify(pass))(target), undefined);
	assert.equal(await review(target), undefined);
}));

test.each([
	{ name: "transport failure", transport: async () => { throw new Error("reviewer unavailable"); } },
	{ name: "empty findings", transport: async () => JSON.stringify({ ...findings, findings: [] }) },
	{ name: "pass with findings", transport: async () => JSON.stringify({ ...pass, findings: [finding] }) },
	{ name: "unexpected fields", transport: async () => JSON.stringify({ ...pass, approval: true }) },
])("local review fails closed and records $name", ({ transport }) => atStore(async path => {
	assert.match(await reviewWith(path, transport)(target) ?? "", /local gpt-6\.1-sol review.*failed/);
	assert.deepEqual(reviews(path).map(row => row.status), ["error"]);
}));

test("the TypeScript store upgrades v3 and keeps existing review-independent records", () => atStore(async path => {
	withStore(db => {
		db.exec(`INSERT INTO rail_events (ts, session, tool, kind, code, machine)
			VALUES ('test', 'test', 'bash', 'block', 'merge-ci', 'test')`);
		db.exec("DROP TABLE pr_reviews");
		db.exec("PRAGMA user_version = 3");
	}, path);
	assert.equal(await reviewWith(path, async () => JSON.stringify(pass))(target), undefined);
	assert.deepEqual(withStore(db => db.query("SELECT code FROM rail_events").all(), path), [{ code: "merge-ci" }]);
}));
