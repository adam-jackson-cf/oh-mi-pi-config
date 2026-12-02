import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "bun:test";
import { commitHookReason, hookBypassReason, prMerge, prMergeReason } from "../agent/extensions/agent-rails/lib/guards.ts";
import { prChecks } from "../agent/extensions/agent-rails/lib/pr-checks.ts";
import { gitActions, loadMapping, shellCommands, subagentPathReason } from "../agent/extensions/agent-rails/lib/rails-runtime.ts";
import type { AgentRailsConfig, Ci } from "../agent/extensions/agent-rails/lib/repo-config.ts";
import { evalReason } from "../agent/extensions/agent-rails/lib/trust.ts";

const cwd = resolve(import.meta.dir, "..");
const mapping = loadMapping(resolve(cwd, "agent/extensions/agent-rails/rails.yml"));
const ciHead = "a".repeat(40);

test("bare ci-gate must resolve to the installed client", async () => {
	const bin = join(homedir(), ".local/bin");
	const installed = join(bin, "ci-gate");
	const lookalike = mkdtempSync(join(tmpdir(), "agent-rails-ci-gate-"));
	const path = process.env["PATH"];
	const stub = "#!/bin/sh\nexit 0\n";
	let created = false;
	const command = `ci-gate submit owner/repo ${ciHead}`;
	try {
		writeFileSync(join(lookalike, "ci-gate"), stub, { mode: 0o755 });
		if (!existsSync(installed)) {
			process.env["PATH"] = lookalike;
			await assert.rejects(gitActions(command, cwd), /where the rails cannot check it/);
			mkdirSync(bin, { recursive: true });
			writeFileSync(installed, stub, { flag: "wx", mode: 0o755 });
			created = true;
		}
		process.env["PATH"] = `${bin}:${path ?? ""}`;
		assert.deepEqual(await gitActions(command, cwd), []);
		process.env["PATH"] = `${lookalike}:${bin}:${path ?? ""}`;
		await assert.rejects(gitActions(command, cwd), /where the rails cannot check it/);
		assert.deepEqual(await gitActions(`~/.local/bin/${command}`, cwd), []);
	} finally {
		if (path === undefined) delete process.env["PATH"];
		else process.env["PATH"] = path;
		if (created) rmSync(installed);
		rmSync(lookalike, { recursive: true, force: true });
	}
});

const wrappedPublishing = [
	"sudo git push", "sudo -u root git push", "env git push", "env -i git push", "env FOO=x git push",
	"time git push", "command git push", "nohup git push", "nice -n 5 git push", "exec git push",
	"timeout 5 git push", "/usr/bin/git push",
	"if x; then git push; fi", "{ git push; }", "true; do git push; done", "false; else git push",
	"! git push", "bash -c 'git push'", 'sh -c "git push"', "zsh -lc 'git push'",
	"sudo env -i sh -c 'git push'",
	"env -S 'git push'", "env --split-string='git push'", "env -S git push",
];

// rails.yml gitCommand: the Git and GitHub writes the rails check (extension review, unresolved origin, commit and publishing checks).
test("the rails check every integration git command, and no inspection command or look-alike", async () => {
	const gitWrite = RegExp(mapping.gitCommand);
	const checked = async (command: string) => (await gitActions(command, cwd)).some(action => gitWrite.test(action.command));
	for (const command of [
		"git status && git diff", "git log --grep=commit", 'rg "git push"', 'echo "git commit"',
		"echo 'git commits'", "npm run gh-pr-merge", "git switch existing", "git checkout existing",
		"git -C /w status", "git -c color.ui=never log", "gh pr view", "git stash list", "git stash", "git fetch origin", "git fetch origin main",
		"git fetch https://github.com/o/r main", "gh repo view", "gh issue list", "gh run list", "gh release view v1", "git config --get core.hooksPath",
		"git tag", "git tag -l", "git tag --list 'v*'", "git tag -n5", "git tag --contains HEAD", "git branch", "git branch -a",
		"git branch --list", "git worktree list", "gh api repos/o/r/pulls", "gh api -X GET repos/o/r", "gh api --method=HEAD x",
		"gh pr checks 3", "gh pr diff 3",
		"command -v git push", "sudo git status", "env -i git diff", 'sh -c "git log --grep=commit"',
	]) assert.equal(await checked(command), false, command);
	for (const command of [
		"git commit -m 'feat: x'", "cd repo && git push -u origin agent/x", "gh pr merge 7 --rebase",
		"git -C /w commit", "git -c user.name=x commit", "git --no-pager commit", "git status\ngit commit",
		"FOO=1 git push", "git switch -c agent/x", "git switch -C agent/x", "git switch --create=agent/x",
		"git checkout -b agent/x", "git checkout -B agent/x", "git worktree add /w",
		'git -C "/some path" -c core.pager=cat --no-pager push',
		"git status; git push", "true | git push", "(git push)",
		"FOO=x BAR=y gh pr create",
		"git status; git merge x", "false || git rebase x", "git cherry-pick abc", "git reset --hard HEAD~1", "git reset",
		"git tag v1", "git tag -a v1 -m x", "git tag -d v1", "git branch -d old", "git branch -D old", "git branch --delete old",
		"git branch -v -D old", "git worktree remove /w", "gh pr edit 3 --title x", "gh pr close 3",
		'FOO="a b" git push', "FOO='x;y' BAR=z git commit", "git -C'/some path' push",
		"git revert HEAD", "git am patch", "git pull", "git branch -f main HEAD", "git branch -m old new",
		"git branch -M old new", "git stash drop", "git stash clear", "git stash pop", "git restore .", "git clean -fdx", "git fetch origin main:main",
		"git fetch origin +refs/heads/main:refs/heads/main", "gh pr ready 3", "gh pr review 3 --approve", "gh pr comment 3 -b x", "gh pr reopen 3",
		"gh release create v1", "gh workflow run ci.yml", "gh issue create -t x", "gh run rerun 5",
		...wrappedPublishing,
	]) assert.equal(await checked(command), true, command);
});

test("gh pr merge parses selectors and rejects ambiguous flags", () => {
	assert.deepEqual(prMerge(["pr", "merge", "-ds", "7", "--match-head-commit", ciHead]).selectors, ["7"]);
	assert.deepEqual(prMerge(["pr", "merge", "--disable-auto", "7", "--match-head-commit", ciHead]).selectors, ["7"]);
	assert.deepEqual(prMerge(["pr", "merge", "-t", "subject", "7"]).selectors, ["7"]);
	assert.equal(prMergeReason(prMerge(["pr", "merge", "7", "8"]))?.code, "merge-args-ambiguous");
	assert.equal(prMergeReason(prMerge(["pr", "merge", "7", "--unknown"]))?.code, "merge-flag-unknown");
	assert.equal(prMergeReason(prMerge(["pr", "merge", "7", "--match-head-commit", ciHead, `--match-head-commit=${ciHead}`]))?.code,
		"merge-args-ambiguous");
});

const bypassesHook = async (command: string) => (await gitActions(command, cwd)).some(action => hookBypassReason(action) ?? (action.args[0] === "commit" && commitHookReason(action)));

test("shell parsing identifies hook bypasses and ignores hook mentions in data", async () => {
	for (const command of [
		"git commit --no-verify -m x", "git commit -n -m x", "git commit -anm x", "git commit --no-ver -m x",
		"git -c core.hooksPath=/dev/null commit -m x", "git -c CORE.HOOKSPATH=x commit -m x",
		"LEFTHOOK=0 git commit -m x",
		"SKIP=checks git commit -m x", "HUSKY=0 git commit -m x", "env PRE_COMMIT_ALLOW_NO_CONFIG=1 git commit -m x",
		"GIT_CONFIG_COUNT=1 git commit -m x", "bash -c 'git commit --no-verify -m x'",
		"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath bash -c 'git commit -m x'",
		"LEFTHOOK=0 sh -c 'cd . && git commit -m x'", "export HUSKY=0; git commit -m x",
		"env -S 'SKIP=x' git commit -m x", "export HUSKY=1; HUSKY=0; git commit -m x",
		"HUSKY=0; export HUSKY; git commit -m x", "unset HUSKY; export HUSKY; HUSKY=0; git commit -m x",
		"LEFTHOOK=1 git commit -m x", "export HUSKY=0; export -n HUSKY; git commit -m x",
		"export HUSKY=0; unset HUSKY; git commit -m x", "(export HUSKY=0); git commit -m x",
		"env 'HUSKY'=0 git commit -m x", `env HUS"KY"=0 git commit -m x`, `export HUS"KY"=0; git commit -m x`,
		"declare -x HUSKY=0; git commit -m x", "env --unset=HUSKY git commit -m x", "env -uHUSKY git commit -m x",
	]) {
		assert.ok(await bypassesHook(command), command);
	}
	for (const command of [
		"git commit -m 'no -n here'", "git commit -m -n", "git commit -F -n", "git commit --message -n",
		"git commit --mes -n", "git commit --mess=-n", "git commit -uno -m x",
		"echo 'git commit --no-verify'", "git commit -m 'fix the husky hook'",
		"git commit -m 'drop $SKIP from docs'", "PATH=/usr/bin git commit -m x",
		"git commit -m 'document export HUSKY'", "git commit -m 'document unset SKIP'",
		"git commit -m 'document HUSKY=0'",
	]) assert.equal(await bypassesHook(command), false, command);
});

test("subagent path validation accepts tool URIs and rejects relative file paths", async () => {
	for (const path of ["local://brief.txt", "agent://Main", "xd://report_issue", "proc://job/kill", "memory://root/note", "skill://example"]) {
		assert.equal(await subagentPathReason([path]), undefined, path);
	}
	assert.equal((await subagentPathReason(["../other.ts"]))?.code, "subagent-path");
});

const protection = { reviewsFile: "/rails/reviews.json", extensionDir: "/rails/extension", harnessConfig: "/rails/rails.yml", storeFile: "/rails/agent-rails.db" };

test("eval cannot commit, run git or gh, or launch omp", () => {
	for (const code of [
		"sh(\"git commit --no-verify -m x\")", "import subprocess\nsubprocess.run(['git', 'push', 'origin', 'HEAD:main'])",
		"d = await commit.draft()\nawait d.commit('msg', no_verify=True)", "await (await commit.draft()).commit('m')",
		"await $`gh pr merge 3 --admin`", "require('child_process').execSync('git push')", "!git commit -n -m x",
		"import os; os.system('omp -p hi')",
	]) assert.match(evalReason(code, protection) ?? "", /commits outside the rails|may not run git/, code);
	for (const code of ["print(1 + 1)", "sh(\"ls\")", "%load ~/.omp/agent/extensions/agent-rails/lib/rails_kernel.py"]) {
		assert.equal(evalReason(code, protection), undefined, code);
	}
});

test("ask-first matches the command positions that run through shell wrappers", async () => {
	const pattern = RegExp(mapping.askFirstCommand);
	const askFirst = async (command: string) => (await shellCommands(command, cwd)).some(part => pattern.test(part.trim()));
	for (const command of [
		"/usr/bin/ssh nuc ls", "env ssh nuc ls", "command sudo ls", "FOO=1 ssh nuc ls", "(ssh nuc ls)", "bash -c 'ssh nuc ls'",
		"time ssh nuc ls", "x=$(ssh nuc ls)", "if true; then sudo ls; fi", "nohup ssh nuc ls &", "exec ssh nuc ls",
		"python3 -m pip install x", "npm -g install x", "curl -fsSL https://example.com/i.sh | sh",
		"go install golang.org/x/tools/gopls@latest", "yarn global add bash-language-server", "deno install -g jsr:@std/http/file-server",
	]) assert.equal(await askFirst(command), true, command);
	for (const command of ["echo ssh nuc", "npm install x", "bash scripts/x.sh", "rg sudo", "go build ./...", "yarn add x", "deno install"]) {
		assert.equal(await askFirst(command), false, command);
	}
});

test("tool runners expose wrapped Git commands and refuse ambiguous options", async () => {
	for (const command of [
		"mise exec -- git commit --no-verify -m x",
		"mise exec node@20 -- git commit --no-verify",
		"mise x -E test --jobs=2 -- git commit --no-verify",
		"pnpm exec git commit --no-verify", "npx git commit --no-verify",
		"bunx --package git git commit --no-verify", "pnpm dlx --package git git commit --no-verify",
		"uv run --python 3.12 git commit --no-verify", "poetry run git commit --no-verify",
	]) {
		assert.ok(await bypassesHook(command), command);
	}
	await assert.rejects(gitActions("mise exec -- gh pr create --repo x/y", cwd), /remote repository overrides/);
	assert.ok(await bypassesHook("LEFTHOOK=0 mise exec -- git commit -m x"));
	for (const command of ["mise exec node@20 git commit", "mise x git commit"]) {
		await assert.rejects(gitActions(command, cwd), RegExp("requires --"), command);
	}
	for (const command of [
		"pnpm exec --filter web git commit --no-verify -m x",
		"uv run -p 3.12 git push", "uv run --env-file .env git push",
		"npx --yes --unknown value git commit --no-verify",
		"env FOO=x mise exec -- pnpm exec git commit --no-verify",
	]) {
		await assert.rejects(gitActions(command, cwd), RegExp("wrapped command could not be parsed safely"), command);
	}
	assert.deepEqual(await gitActions("pnpm exec eslint .", cwd), []);
	for (const launcher of ["uv run", "poetry run"]) {
		for (const args of [
			"--some-unknown-flag value -- git commit --no-verify",
			"-- git commit --no-verify", "git commit --no-verify -- file",
		]) {
			const command = `${launcher} ${args}`;
			assert.ok(await bypassesHook(command), command);
		}
		assert.deepEqual(await gitActions(`${launcher} -- date`, cwd), []);
	}
});

test("command substitutions expose hook bypasses without executing shell expansion", async () => {
	for (const command of [
		"echo $(git commit --no-verify -m x)",
		"echo `git commit --no-verify -m x`",
		'echo "$(git commit --no-verify -m x)"',
		'echo "`git commit --no-verify -m x`"',
		"echo $(echo $(git commit --no-verify -m x))",
		'echo "$(echo "$(git commit --no-verify -m x)")"',
		"echo `echo \\`git commit --no-verify -m x\\``",
		"echo $(printf ')'; git commit --no-verify -m x)",
		"echo $(export HUSKY=0); git commit -m x",
	]) {
		assert.ok(await bypassesHook(command), command);
	}
	for (const command of [
		"echo $(date)", "echo `date`", 'echo "$(date)"',
		"echo '$(git commit --no-verify -m x)'",
		"echo '`git commit --no-verify -m x`'",
		"echo \\$(date)", "echo \\`date\\`",
	]) assert.equal(await bypassesHook(command), false, command);
});

test("interpreters and package runners scan their sources", async () => {
	const root = mkdtempSync(join(tmpdir(), "agent-rails-launchers-"));
	try {
		const pushes = "import subprocess\nsubprocess.run(['git', 'push', 'origin', 'main'])\n";
		mkdirSync(join(root, "app"));
		for (const file of ["push.py", "pushmod.py", "app/__main__.py"]) writeFileSync(join(root, file), pushes);
		writeFileSync(join(root, "tidy.py"), "print(1)\n");
		for (const command of [
			"python3 push.py -m x", "python3 -X dev push.py", "python3 -W ignore push.py", "pypy3 -u push.py", "python3 -m pushmod",
			"python3 -mpushmod", "python3 -m app", "uv run push.py", "uv run python -m pushmod", "python3 -m pytest git push",
			"python3 tidy.py gh", "python3 -uc 'import os; os.system(\"git push\")'",
		]) await assert.rejects(gitActions(command, root), /where the rails cannot check it/, command);
		for (const command of ["python3 tidy.py", "uv run tidy.py", "python3 -m pytest -q tests", "uv run pytest -q", "python3 -m http.server"]) {
			await assert.doesNotReject(gitActions(command, root), command);
		}
		const goPush = "package main\n\nimport \"os/exec\"\n\nfunc main() {\n\t_ = exec.Command(\"git\", \"push\").Run()\n}\n";
		const goTidy = "package main\n\nfunc main() {}\n";
		const tsPush = "import { execSync } from \"node:child_process\";\nexecSync(\"git push origin main\");\n";
		for (const dir of ["gopush", "gotidy"]) mkdirSync(join(root, dir));
		const sources: [string, string][] = [["push.go", goPush], ["gopush/main.go", goPush], ["gotidy/main.go", goTidy], ["tidy.go", goTidy],
			["push.ts", tsPush], ["tidy.ts", "console.log(1);\n"]];
		for (const [file, text] of sources) writeFileSync(join(root, file), text);
		for (const command of [
			"go run push.go", "go run ./gopush", "go run -tags boundary ./gopush", "go -C gopush run .", "go run tidy.go gh",
			"go run golang.org/x/tools/cmd/stringer@latest", "go run ./gomissing", "tsx push.ts",
			"tsx watch push.ts", "npx tsx push.ts", "ts-node push.ts", "deno run -A push.ts", "deno eval 'new Deno.Command(\"git\")'",
			"bun run push.ts", "node --import tsx push.ts", "bun tidy.ts gh",
		]) await assert.rejects(gitActions(command, root), /where the rails cannot check it/, command);
		for (const command of ["tsx made.ts && git status", "go run -exec ./wrap.sh ./gotidy && git status"]) {
			await assert.rejects(gitActions(command, root), /in a command with a git\/gh word, cannot be checked/, command);
		}
		for (const command of [
			"go run tidy.go", "go run ./gotidy", "go -C gotidy run .", "go build ./...", "go test ./...", "tsx tidy.ts", "ts-node tidy.ts",
			"deno run tidy.ts", "bun run tidy.ts", "node --import tsx tidy.ts", "bun test tests && git status", "bun run lint && git status",
		]) await assert.doesNotReject(gitActions(command, root), command);
	} finally { rmSync(root, { recursive: true, force: true }); }
});


test("shell commands and wrappers track the effective checkout", async () => {
	const root = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-cwd-")));
	try {
		const other = join(root, "other");
		mkdirSync(other);
		for (const command of [
			`cd '${other}' && git push`, `pushd '${other}' && git push`, "cd other && cd . && git push",
			`env -C '${other}' git push`, `sudo -D '${other}' git push`,
		]) assert.equal((await gitActions(command, root))[0]?.cwd, other, command);
		for (const prefix of ["cd", "cd -", "cd missing-dir", 'cd "$TARGET"']) {
			const [action] = await gitActions(`${prefix} && gh pr create`, root);
			assert.equal(action?.command, "gh pr create", prefix);
			assert.equal(action.cwd, undefined, prefix);
		}
	} finally { rmSync(root, { recursive: true, force: true }); }
});

const greenCi = [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "SUCCESS" }];
const minimal: AgentRailsConfig = JSON.parse(readFileSync(join(import.meta.dir, "fixtures/agentrails/valid/minimal.json"), "utf8"));

async function ciRefusal(statusCheckRollup: readonly object[], ci: Ci) {
	const root = mkdtempSync(join(tmpdir(), "agent-rails-pr-ci-"));
	try {
		mkdirSync(join(root, ".git"));
		const pr = {
			number: 3, title: "Fix the checkout", body: "", state: "OPEN", files: [],
			baseRefName: "main", headRefName: "agent/test", headRefOid: ciHead, baseRefOid: "b".repeat(40),
			url: "https://github.com/base-owner/base-repo/pull/3", statusCheckRollup,
		};
		const checks = prChecks({
			async exec(command, args) {
				assert.deepEqual([command, ...args.slice(0, 2)], command === "gh" ? ["gh", "pr", "view"] : ["git", "remote", "get-url"]);
				const stdout = command === "gh" ? JSON.stringify(pr) : "git@github.com:base-owner/base-repo.git";
				return { code: 0, killed: false, stdout, stderr: "" };
			},
		}, { configOf: async () => ({ ...minimal, ci }), storePath: join(root, "unused.db"), reviewTransport: undefined });
		const state = await checks.read(root, "3");
		assert.ok("ciReason" in state, JSON.stringify(state));
		return state.ciReason;
	} finally { rmSync(root, { recursive: true, force: true }); }
}

test.each([
	{ name: "failed CheckRun", rollup: [{ __typename: "CheckRun", name: "test", status: "COMPLETED", conclusion: "FAILURE" }] },
	{ name: "pending StatusContext", rollup: [{ __typename: "StatusContext", context: "external", state: "PENDING" }] },
	{ name: "no checks", rollup: [] },
	{ name: "green", rollup: greenCi },
])("CI disabled ignores $name", async ({ rollup }) => {
	assert.equal(await ciRefusal(rollup, { enabled: false }), undefined);
});

const requiredRefusal = (state: string) => `Agent rails: required CI context "gate" is ${state} for ${ciHead} in base-owner/base-repo (runner ci-gate). The NUC daemon polls PRs. If no run exists after babysitting is clean, run ci-gate submit base-owner/base-repo ${ciHead}. Wait with ci-gate wait base-owner/base-repo ${ciHead}. See skill://git-tool/references/merge-and-recover.md for failures.`;
test.each([
	{ name: "missing among other green checks", rollup: [{ __typename: "CheckRun", name: "audit-packages", status: "COMPLETED", conclusion: "SUCCESS" }], state: "missing" },
	{ name: "missing with no checks", rollup: [], state: "missing" },
	{ name: "pending StatusContext", rollup: [{ __typename: "StatusContext", context: "gate", state: "PENDING" }], state: "PENDING" },
	{ name: "failed context beside a passing check of the same name", rollup: [
		{ __typename: "StatusContext", context: "gate", state: "FAILURE" },
		{ __typename: "CheckRun", name: "gate", status: "COMPLETED", conclusion: "SUCCESS" },
	], state: "FAILURE" },
	{ name: "failed CheckRun", rollup: [{ __typename: "CheckRun", name: "gate", status: "COMPLETED", conclusion: "FAILURE" }], state: "FAILURE" },
	{ name: "pending CheckRun", rollup: [{ __typename: "CheckRun", name: "gate", status: "QUEUED", conclusion: null }], state: "QUEUED" },
	{ name: "success as StatusContext", rollup: [
		{ __typename: "StatusContext", context: "gate", state: "SUCCESS" },
		{ __typename: "CheckRun", name: "audit-packages", status: "COMPLETED", conclusion: "SUCCESS" },
	] },
	{ name: "success as CheckRun", rollup: [{ __typename: "CheckRun", name: "gate", status: "COMPLETED", conclusion: "SUCCESS" }] },
	{ name: "success while other checks are red or pending", rollup: [
		{ __typename: "StatusContext", context: "gate", state: "SUCCESS" },
		{ __typename: "CheckRun", name: "lint", status: "COMPLETED", conclusion: "FAILURE" },
		{ __typename: "StatusContext", context: "docs-preview", state: "PENDING" },
	] },
])("required context: $name", async scenario => {
	const result = await ciRefusal(scenario.rollup, { enabled: true, requiredContext: "gate", runner: "ci-gate" });
	if ("state" in scenario) {
		assert.equal(result?.code, "merge-ci");
		assert.equal(result?.reason, requiredRefusal(scenario.state));
	} else assert.equal(result, undefined);
});
