import assert from "node:assert/strict";
import { test } from "bun:test";
import { ciGate, ciHead, forbidGh, greenCi, harness, isBlocked, mockPrCi, originRemote, reasonOf } from "./agent-rails-seams.harness.ts";

test("a merge with CI disabled can proceed while a check is red", async () => {
	const h = harness();
	try {
		h.govern();
		mockPrCi(h, [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "FAILURE" }], { selector: "3" });
		assert.equal(await h.call("bash", { command: `gh pr merge 3 --rebase --match-head-commit ${ciHead}` }), undefined);
	} finally { h.cleanup(); }
});

test("a merge in a repository with no config is outside the rails; one that is onboarding is refused without querying GitHub", async () => {
	const h = harness();
	try {
		forbidGh(h);
		const merge = `gh pr merge 3 --rebase --match-head-commit ${ciHead}`;
		assert.equal(await h.call("bash", { command: merge }), undefined);
		await h.onboard();
		assert.ok(reasonOf(await h.call("bash", { command: merge })).includes("the owner merges the bootstrap PR"));
	} finally { h.cleanup(); }
});

test("PR URL selector accepts the checkout repository case-insensitively", async () => {
	const h = harness();
	try {
		await originRemote(h, "git@github.com:OWNER/REPO.git");
		h.config(ciGate);
		h.govern();

		const url = "https://github.com/owner/repo/pull/3";
		mockPrCi(h, [{ __typename: "StatusContext", context: "gate", state: "SUCCESS" }], { head: ciHead, selector: url });
		assert.equal(await h.call("bash", { command: `gh pr merge ${url} --rebase --match-head-commit ${ciHead}` }), undefined);
	} finally { h.cleanup(); }
});

test("PR query contract: requests the PR URL", async () => {
	const h = harness();
	try {
		await originRemote(h);
		h.govern();

		mockPrCi(h, greenCi, { head: ciHead, selector: "3" });
		const exec = h.api.exec.bind(h.api);
		let fields: string | undefined;
		h.api.exec = async (command, args, options) => {
			if (command === "gh" && args[0] === "pr" && args[1] === "view") fields ??= args.at(-1);
			return exec(command, args, options);
		};
		assert.equal(await h.call("bash", { command: `gh pr merge 3 --rebase --match-head-commit ${ciHead}` }), undefined);
		assert.equal(fields, "number,title,body,state,headRefOid,baseRefOid,url,files,statusCheckRollup,baseRefName,headRefName");
	} finally { h.cleanup(); }
});

test("a merge reports a gh failure while reading the PR", async () => {
	const h = harness();
	try {
		h.govern();

		mockPrCi(h, [], { head: ciHead, selector: "3", failure: "not authenticated" });
		const result = await h.call("bash", { command: `gh pr merge 3 --rebase --match-head-commit ${ciHead}` });
		assert.ok(reasonOf(result).includes("cannot read PR head/CI via gh: not authenticated"), String(result?.reason));
	} finally { h.cleanup(); }
});

test("autonomy.merge ask refuses a structured merge until the owner approves that PR number, once", async () => {
	const h = harness();
	try {
		h.config({ ...ciGate, autonomy: { merge: "ask" } });
		h.govern();

		mockPrCi(h, [{ __typename: "StatusContext", context: "gate", state: "SUCCESS" }], { head: ciHead, selector: "agent/test" });
		const command = `gh pr merge agent/test --rebase --match-head-commit ${ciHead}`;
		const refused = reasonOf(await h.call("bash", { command }));
		assert.ok(refused.includes("sets autonomy.merge to ask, so merging PR #3 needs the owner's approval"), refused);
		assert.ok(refused.includes("`$approve autonomy:merge:3`"), refused);
		await h.emit("before_agent_start", { reason: "prompt", prompt: "$approve autonomy:merge:4" });
		assert.ok(reasonOf(await h.call("bash", { command })).includes("autonomy:merge:3"), "another PR's approval does not cover this one");
		await h.emit("before_agent_start", { reason: "prompt", prompt: "$approve autonomy:merge:3" });
		assert.equal(await h.call("bash", { command }), undefined);
		assert.ok(reasonOf(await h.call("bash", { command })).includes("autonomy:merge:3"), "the merge consumed the approval");
	} finally { h.cleanup(); }
});

test("structured merges refuse --admin before reading the PR", async () => {
	const h = harness();
	try {
		h.govern();
		forbidGh(h);
		for (const flag of ["--admin", "--admin=true"]) {
			const refused = await h.call("bash", { command: `gh pr merge 3 --rebase ${flag} --match-head-commit ${ciHead}` });
			assert.ok(reasonOf(refused).includes("--admin bypasses"), flag);
		}
	} finally { h.cleanup(); }
});

test("without a matching merge policy a merge must rebase", async () => {
	const h = harness();
	try {
		h.govern();
		mockPrCi(h, greenCi, { head: ciHead, selector: "3" });
		for (const flags of ["", "--merge", "--squash", "-s", "--rebase --merge"]) {
			const refused = await h.call("bash", { command: `gh pr merge 3 ${flags} --match-head-commit ${ciHead}` });
			assert.ok(reasonOf(refused).includes("the default policy merges with --rebase"), flags);
		}

		assert.equal(await h.call("bash", { command: `gh pr merge 3 -r --match-head-commit ${ciHead}` }), undefined);
	} finally { h.cleanup(); }
});

test("matching sync and bot merge policies set the method", async () => {
	const h = harness();
	try {
		h.govern();
		h.config({
			ci: { enabled: true, runner: "github-actions", requiredContext: "test" },
			commands: { ci: ["true"] },
			mergePolicies: [
				{ base: "nuc-config", headPrefix: "agent/nuc-sync-", method: "merge" },
				{ base: "main", headPrefix: "dependabot/", method: "rebase" },
			],
		});
		const merge = (flags: string) => h.call("bash", { command: `gh pr merge 3 ${flags} --match-head-commit ${ciHead}` });
		const sync = { selector: "3", base: "nuc-config", headRef: "agent/nuc-sync-update", head: ciHead };
		mockPrCi(h, greenCi, sync);
		assert.equal(await merge("--merge"), undefined);
		assert.ok(reasonOf(await merge("--rebase")).includes("merges with --merge"));
		mockPrCi(h, [], sync);
		assert.ok(reasonOf(await merge("--merge")).includes('required CI context "test" is missing'));
		mockPrCi(h, greenCi, { ...sync, base: "main", headRef: "dependabot/npm/update" });
		assert.equal(await merge("--rebase"), undefined);
		for (const pr of [{ ...sync, base: "main" }, { ...sync, headRef: "agent/feature" }]) {
			mockPrCi(h, greenCi, pr);
			assert.equal(await merge("--rebase"), undefined);
		}
	} finally { h.cleanup(); }
});

test.each(["git@github.com:OWNER/REPO.git", "https://github.com/owner/repo.git"])("PR URL repository: %s", async remote => {
	const h = harness();
	try {
		await originRemote(h, remote);
		h.config(ciGate);
		h.govern();

		const url = "https://github.com/other/checkout/pull/3";
		mockPrCi(h, [{ __typename: "StatusContext", context: "gate", state: "SUCCESS" }], { head: ciHead, selector: url, url });
		const result = await h.call("bash", { command: `gh pr merge ${url} --rebase --match-head-commit ${ciHead}` });
		assert.equal(isBlocked(result), true, "cross-repo URL must not use checkout policy");
		assert.ok(reasonOf(result).includes("run from a checkout of other/checkout"), result?.reason ?? "missing refusal reason");
	} finally { h.cleanup(); }
});

test.each(["head mismatch", "red CI", "green CI"])("merge CI gate: %s", async scenario => {
	const h = harness();
	try {
		h.config({ ci: { enabled: true, runner: "github-actions", requiredContext: "test" } });
		h.govern();

		const head = scenario === "head mismatch" ? "b".repeat(40) : ciHead;
		mockPrCi(h, scenario === "red CI"
			? [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "FAILURE" }] : greenCi, { head, selector: "3" });
		const result = await h.call("bash", { command: `gh pr merge 3 --rebase --match-head-commit ${ciHead}` });
		if (scenario === "green CI") assert.equal(result, undefined);
		else {
			assert.equal(isBlocked(result), true);
			const fragment = scenario === "head mismatch" ? `PR head is ${head}, not ${ciHead}; merge the current head` : 'required CI context "test" is FAILURE';
			assert.equal(reasonOf(result).includes(fragment), true, fragment);
			if (scenario === "red CI") {
				assert.ok(reasonOf(result).includes(`wait github-actions owner/repo ${ciHead} --context test --pr 3`));
			}
		}
	} finally { h.cleanup(); }
});

test.each([
	{ name: "missing flag", args: "", fragment: "requires --match-head-commit <40-hex verified SHA>" },
	{ name: "bare variable", args: "--match-head-commit $H", fragment: "received unexpanded shell text `$H`; rails check the literal command, so pass the 40-hex SHA itself" },
	{ name: "quoted variable", args: '--match-head-commit "$H"', fragment: "received unexpanded shell text `$H`; rails check the literal command, so pass the 40-hex SHA itself" },
	{ name: "non-hex", args: "--match-head-commit nope", fragment: "must be a lowercase 40-hex SHA, got nope" },
])("merge diagnostics gate: $name", async scenario => {
	const h = harness();
	try {
		h.govern();
		mockPrCi(h, greenCi, { head: ciHead, selector: "3" });
		const result = await h.call("bash", { command: `gh pr merge 3 ${scenario.args}` });
		assert.equal(isBlocked(result), true);
		assert.equal(reasonOf(result).includes(scenario.fragment), true, scenario.fragment);
	} finally { h.cleanup(); }
});
