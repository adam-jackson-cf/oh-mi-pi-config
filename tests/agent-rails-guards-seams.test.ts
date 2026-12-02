import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join, relative, resolve } from "node:path";
import { test } from "bun:test";
import { harnessConfig, askAutonomy, execute, railsConfig, harness, reasonOf, isBlocked, assertBlocked, bashReason, bashBlocked, restoreEnvironment, ciHead, forbidGh, type Input, type Harness } from "./agent-rails-seams.harness.ts";

	test("inspection and look-alikes pass, and the writes the rails cannot check are refused outright", async () => {
		const h = harness();
		try {
		h.govern();
			assert.equal(await h.call("bash", { command: "git status && git diff" }), undefined);
			// Writes the rails refuse outright.
			for (const command of ["gh api -X POST repos/o/r/issues", "gh api --method PATCH repos/o/r", "gh api --method=DELETE x", "gh api -XPUT x", "gh api repos/o/r/issues -f title=x", "gh api graphql -F query=@q.graphql", "gh api x --input body.json", "git update-ref refs/heads/main HEAD", "gh repo delete owner/repo", "gh secret set X"]) {
				assertBlocked(await h.call("bash", { command }), "Agent rails", command);
			}
		} finally { h.cleanup(); }
	});

	test("worktree creation uses the configured base and lowercase origin name", async () => {
		const h = harness({ remote: "git@github.com:Owner/RePo.git" });
		const previous = process.env["OMP_WORKTREE_DIR"];
		delete process.env["OMP_WORKTREE_DIR"];
		try {
			h.govern();
			const base = join(h.root, "Worktrees");
			h.worktreeBase(base);
			for (const args of [
				`-b agent/x '${base}/repo/x'`,
				`--detach '${base}/repo/detached' HEAD`,
				`--reason 'bounded experiment' --detach '${base}/repo/reason' HEAD`,
				`--reason=experiment -- '${base}/repo/explicit'`,
				`-B agent/x '${relative(h.root, base)}/repo/relative'`,
			]) assert.equal(await h.call("bash", { command: `git worktree add ${args}` }), undefined, args);
			for (const target of ["../repo-x", `${base}/x`, `${base}/other/x`, `${base}/repo/x/nested`]) {
				const blocked = await h.call("bash", { command: `git worktree add '${target}'` });
				assert.equal(isBlocked(blocked), true, target);
				assert.equal(blocked?.reason, `Agent rails: create worktrees at ${base}/repo/<slug>; got ${resolve(h.root, target)}.`);
			}
			for (const target of ["$HOME/worktrees/repo/x", "`pwd`/x"]) {
				assert.match(await bashReason(h, `git worktree add '${target}'`), /unexpanded shell text/);
			}
			h.worktreeBase("(not set)");
			assert.equal((await h.call("bash", { command: `git worktree add '${base}/repo/x'` }))?.reason,
				"Agent rails: worktree.base is unset; set it (agent/config.yml) before git worktree add.");
			h.worktreeBase(base);
			// The rails record a repository's origin when a session first reaches it, so each origin change starts a new session.
			await execute("git", ["remote", "remove", "origin"], { cwd: h.root });
			h.setSession("no-origin");
			assert.match(await bashReason(h, `git worktree add '${base}/repo/x'`), /no origin remote/);
			await execute("git", ["remote", "add", "origin", "https://example.com/owner/repo.git"], { cwd: h.root });
			h.setSession("other-host");
			assert.match(await bashReason(h, `git worktree add '${base}/repo/x'`), /not a GitHub/);
		} finally {
			restoreEnvironment("OMP_WORKTREE_DIR", previous);
			h.cleanup();
		}
	});

	test("worktree environment base overrides the setting and invalid env defers to it", async () => {
		const h = harness();
		const previous = process.env["OMP_WORKTREE_DIR"];
		try {
			h.govern();
			h.worktreeBase(join(h.root, "setting"));
			process.env["OMP_WORKTREE_DIR"] = join(h.root, "override");
			assert.equal(await h.call("bash", { command: `git worktree add '${h.root}/override/repo/x'` }), undefined);
			assert.equal(await bashBlocked(h, `git worktree add '${h.root}/setting/repo/x'`), true);
			process.env["OMP_WORKTREE_DIR"] = "relative";
			assert.equal(await h.call("bash", { command: `git worktree add '${h.root}/setting/repo/x'` }), undefined);
		} finally {
			restoreEnvironment("OMP_WORKTREE_DIR", previous);
			h.cleanup();
		}
	});

	test("worktree paths canonicalize through the filesystem's own spelling of the base", async () => {
		const h = harness();
		const previous = process.env["OMP_WORKTREE_DIR"];
		delete process.env["OMP_WORKTREE_DIR"];
		try {
			const base = join(h.root, "Worktrees");
			mkdirSync(join(base, "repo"), { recursive: true });
			symlinkSync(base, join(h.root, "alias"));
			h.worktreeBase(base);
			assert.equal(await h.call("bash", { command: `git worktree add '${h.root}/alias/repo/x'` }), undefined);
		} finally {
			restoreEnvironment("OMP_WORKTREE_DIR", previous);
			h.cleanup();
		}
	});

	test("worktree setting command errors fail closed", async () => {
		const h = harness({ ompCommand: ["sh", "-c", "exit 7"] });
		const previous = process.env["OMP_WORKTREE_DIR"];
		delete process.env["OMP_WORKTREE_DIR"];
		try {
			h.govern();
			assert.match(await bashReason(h, `git worktree add '${h.root}/repo/x'`),
				/policy could not be evaluated.*cannot read worktree.base/);
		} finally {
			restoreEnvironment("OMP_WORKTREE_DIR", previous);
			h.cleanup();
		}
	});

	const publishing = ["git push", "env -i git push", "gh pr create"];

	test("autonomy ask refuses pushes and PR creation unless allowed", async () => {
		const h = harness();
		try {
			forbidGh(h);
			h.config();
			for (const command of publishing) assert.equal(await h.call("bash", { command }), undefined, `autonomy allowed: ${command}`);
			h.config(askAutonomy);
			for (const command of publishing) {
				const action = command.includes("gh pr create") ? "pr" : "branch";
				const result = await h.call("bash", { command });
				assertBlocked(result, `sets autonomy.${action} to ask`, command);
				assertBlocked(result, `the exact line \`$approve autonomy:${action}:agent/test\``, command);
			}
			assertBlocked(await h.call("bash", { command: "gh pr merge 7" }), "merge requires --match-head-commit", "the merge format is checked before autonomy");
			assert.equal(await h.call("bash", { command: "git commit -m fix" }), undefined, "commits are not publishing");
		} finally { h.cleanup(); }
	}, 60_000);

	test("each autonomy permission is separate", async () => {
		const h = harness();
		try {
			forbidGh(h);
			h.config({ autonomy: { pr: "ask" } });
			assert.equal(await h.call("bash", { command: "git push" }), undefined, "each permission is separate");
			assertBlocked(await h.call("bash", { command: "gh pr create --head agent/other" }), "autonomy:pr:agent/other");
		} finally { h.cleanup(); }
	}, 60_000);

	test("autonomy follows git -C to the destination repository's own config", async () => {
		const h = harness();
		const other = harness({ configRoot: h.configDir, remote: "git@github.com:owner/other.git" });
		try {
			forbidGh(h);
			h.config(askAutonomy);
			other.config();
			assert.equal(await h.call("bash", { command: `git -C '${other.root}' push` }), undefined);
			other.config(askAutonomy);
			assert.equal(await bashBlocked(h, `git -C '${other.root}' push`), true);
			h.config();
			assertBlocked(await h.call("bash", { command: `cd '${other.root}' && gh pr create` }), "sets autonomy.pr to ask");
			other.config();
			assert.equal(await h.call("bash", { command: `env -C '${other.root}' gh pr create` }), undefined);
			assertBlocked(await h.call("bash", { command: "cd missing-dir && git push" }), "effective cwd");
		} finally { h.cleanup(); other.cleanup(); }
	}, 60_000);

	test("an owner's $approve autonomy line allows one matching action in its session and is consumed by it", async () => {
		const h = harness();
		try {
			forbidGh(h);
			h.config(askAutonomy);
			const push = "git push -u origin agent/test";
			const approve = async (line: string, kind: "main" | "sub" = "main") => {
				h.context.agent.kind = kind;
				const result = await h.emit("before_agent_start", { reason: "prompt", prompt: `carry on\n${line}` });
				h.context.agent.kind = "main";
				return JSON.stringify(result ?? {});
			};
			assertBlocked(await h.call("bash", { command: push }), "$approve autonomy:branch:agent/test");
			assert.equal(await approve("$approve autonomy:branch:agent/test", "sub"), "{}", "a subagent prompt grants nothing");
			assertBlocked(await h.call("bash", { command: push }), "$approve autonomy:branch:agent/test");
			assert.ok((await approve("$approve autonomy:branch:agent/test")).includes("the owner approved autonomy:branch:agent/test"));
			assertBlocked(await h.call("bash", { command: `${push} && gh pr create` }), "autonomy:pr:agent/test", "a refused call leaves the approval unused");
			assert.equal(await h.call("bash", { command: push }), undefined, "the approval allows the push");
			assertBlocked(await h.call("bash", { command: push }), "$approve autonomy:branch:agent/test", "the allowed push consumed the approval");
			await approve("$approve autonomy:pr:agent/test");
			h.setSession("other");
			assertBlocked(await h.call("bash", { command: "gh pr create --fill" }), "autonomy:pr:agent/test", "approvals belong to their session");
			h.setSession("first");
			assert.equal(await h.call("bash", { command: "gh pr create --fill" }), undefined);
			assertBlocked(await h.call("bash", { command: "gh pr create --fill" }), "autonomy:pr:agent/test");
			await approve("$approve autonomy:pr:agent/test extra words");
			assertBlocked(await h.call("bash", { command: "gh pr create --fill" }), "autonomy:pr:agent/test", "only the exact line approves");
		} finally { h.cleanup(); }
	});

	test("a governed commit rejects hook bypasses, pathspecs and additional commands", async () => {
		const h = harness();
		try {
		h.govern();
			assertBlocked(await h.call("bash", { command: "git commit --no-verify -m x" }), "pre-commit hook");
			assertBlocked(await h.call("bash", { command: "git commit -m x -- -n" }), "staged index only", "a -n pathspec is a path, not --no-verify");
			assertBlocked(await h.call("bash", { command: "export A=1; git commit -m x" }), "as its own bash command", "an unrelated export is no hook bypass");
		} finally { h.cleanup(); }
	});

	test("requires absolute subagent paths across mapped writes and edit payloads", async () => {
		const h = harness();
		try {
		h.govern();
			h.context.agent.kind = "sub";
			const calls: [string, Input][] = [
				["write", { path: "new.ts" }],
				["edit", { paths: [join(h.root, "existing.ts"), "../other.ts"] }],
				["ast_edit", { paths: ["./existing.ts"] }],
				["edit", { input: "*** Begin Patch\n[existing.ts#ABCD]\nREM\n*** End Patch\n" }],
				["edit", { input: `*** Begin Patch\n[${join(h.root, "existing.ts")}#ABCD]\nMV moved.ts\n*** End Patch\n` }],
			];
			for (const [tool, input] of calls) {
				const result = await h.call(tool, input);
				assert.equal(isBlocked(result), true, `${tool}: ${JSON.stringify(input)}`);
				assert.ok(reasonOf(result).includes("absolute path inside your assigned worktree"));
			}
			for (const path of ["local://brief.txt", "agent://Main", "xd://report_issue", "proc://job/kill", "memory://root/note", "skill://example"]) {
				assert.equal(await h.call("write", { path }), undefined, path);
			}
			assert.equal(await h.call("write", { path: `~/${relative(homedir(), join(h.root, "existing.ts"))}` }), undefined, "home-relative paths expand before the absolute-path check");
			assert.equal(await h.call("write", { path: join(tmpdir(), "agent-rails-guards-scratch.txt") }), undefined);
		} finally { h.cleanup(); }
	});

	test("contains subagent symlink writes within the lexical repo, including new descendants", async () => {
		const h = harness();
		const outside = mkdtempSync(join(tmpdir(), "agent-rails-guards-outside-"));
		try {
		h.govern();
			h.context.agent.kind = "sub";
			writeFileSync(join(outside, "existing.ts"), "outside\n");
			mkdirSync(join(outside, ".git"));
			symlinkSync(outside, join(h.root, "escape"));
			symlinkSync(join(outside, "existing.ts"), join(h.root, "escape-file.ts"));
			symlinkSync(join(h.root, "existing.ts"), join(h.root, "inside-file.ts"));
			mkdirSync(join(h.root, "owned"));
			symlinkSync(join(h.root, "owned"), join(h.root, "inside"));
			for (const suffix of ["escape/existing.ts", "escape/new/deep/file.ts", "escape-file.ts"]) {
				const path = join(h.root, suffix);
				for (const tool of ["write", "edit", "ast_edit"]) {
					const reason = assertBlocked(await h.call(tool, tool === "write" ? { path } : { paths: [path] }), path, `${tool}: ${suffix}`);
					assert.ok(reason.includes(realpathSync(outside)));
				}
			}
			for (const suffix of ["inside-file.ts", "inside/new/deep/file.ts"]) {
				assert.equal(await h.call("write", { path: join(h.root, suffix) }), undefined, suffix);
			}
			symlinkSync("loop", join(h.root, "loop"));
			assert.equal((await h.call("write", { path: join(h.root, "loop") }))?.block, true, "filesystem errors fail closed");
			h.context.agent.kind = "main";
			assert.equal(await h.call("write", { path: join(h.root, "escape-file.ts") }), undefined, "main sessions are unaffected");
		} finally { h.cleanup(); rmSync(outside, { recursive: true, force: true }); }
	});


test("pulling commits in (merge, rebase, cherry-pick, revert, am, pull) runs no harness check beyond hook-bypass flags", async () => {
	const h = harness();
	try {
		h.config({ commands: { commit: ["false"] } });
		h.govern();
		forbidGh(h);
		assert.equal(await h.call("bash", { command: "git merge-base HEAD HEAD" }), undefined);
		const writes = ["git cherry-pick -n HEAD", "git merge origin/main", "git rebase origin/main", "git revert HEAD", "git am patch", "git pull"];
		for (const command of writes) assert.equal(await h.call("bash", { command }), undefined, `no checks.commit run: ${command}`);
		for (const command of ["git merge --no-verify branch", "git pull --no-verify", "git rebase --no-ver main", "git -c core.hooksPath=/dev/null merge x"]) {
			const blocked = await h.call("bash", { command });
			assert.ok(reasonOf(blocked).includes("drop hook bypass"), `${command}: ${blocked?.reason}`);
		}
		assert.ok((await h.call("bash", { command: "HUSKY=0 git merge x" }))?.reason?.includes("hook environment mutation"));
	} finally { h.cleanup(); }
});


test("standalone hook environment changes and eval cannot bypass policy", async () => {
	const h = harness();
	try {
		h.govern();
		for (const command of ["HUSKY=0", "export SKIP=x", "declare -x LEFTHOOK=0", "unset HUSKY", "env -u HUSKY true", "eval 'export HUSKY=0'", "sh -c 'unset HUSKY'", "eval git commit -n"]) {
			assert.equal((await h.call("bash", { command }))?.block, true, command);
		}
		for (const command of ["echo 'export HUSKY=0'", "echo 'eval git commit -n'", "git commit -m 'export HUSKY=0'"]) {
			assert.equal(await h.call("bash", { command }), undefined, command);
		}
		h.config(askAutonomy);
		for (const command of ["eval git push", "eval 'gh pr merge 3'", "gh -R owner/other pr merge 3"]) {
			assert.equal((await h.call("bash", { command }))?.block, true, command);
		}
	} finally { h.cleanup(); }
});


test("shell indirection fails closed: stdin shells, variable command words, unknown launchers, scripts and inline code", async () => {
	const h = harness();
	try {
		h.govern();
		const refused: [string, string][] = [
			["echo 'gh pr merge 5 --rebase' | bash", "reading commands from stdin"],
			["bash <<< 'gh pr merge 5'", "reading commands from stdin"],
			["cat merge.txt | sh -s # gh", "reading commands from stdin"],
			["X=gh; $X pr merge 5", "variable or substitution"],
			["g=git; $g push origin main", "variable or substitution"],
			["$(echo gh) pr merge 5", "variable or substitution"],
			["`echo gh` pr merge 5", "variable or substitution"],
			["printf 'gh pr merge 5' > m.sh; bash m.sh", "does not exist before this command"],
			["printf 'gh pr merge 5' > m.sh && ./m.sh", "does not exist before this command"],
			["python3 -c 'import subprocess; subprocess.run([\"gh\", \"pr\", \"merge\", \"5\"])'", "inline python3 code"],
			["node -e 'require(\"child_process\").execSync(\"gh pr merge 5\")'", "inline node code"],
			["perl -e '`gh pr merge 5`'", "perl runs git, gh, hub or omp"],
			["python3 -c 'print(\"git\")'", "inline python3 code"],
			["curl -X PUT https://api.github.com/repos/owner/repo/pulls/5/merge", "writes to the GitHub API"],
			["curl -d '{}' https://api.github.com/repos/owner/repo/merges", "writes to the GitHub API"],
			["wget --method=PUT https://api.github.com/repos/owner/repo/pulls/5/merge", "writes to the GitHub API"],
			["http PUT https://api.github.com/repos/owner/repo/pulls/5/merge", "writes to the GitHub API"],
			["gh alias set mm 'pr merge'", "gh alias set defines a command"],
			["gh alias import aliases.yml", "gh alias import defines a command"],
		];
		for (const [command, fragment] of refused) assertBlocked(await h.call("bash", { command }), fragment, command);
		for (const command of ["dash -c 'gh pr merge 5'", "ksh -c 'gh pr merge 5'", "fish -c 'gh pr merge 5'", "mksh -c 'gh pr merge 5'"]) {
			assertBlocked(await h.call("bash", { command }), "merge requires --match-head-commit", command);
		}
		for (const command of [
			"find . -exec gh pr merge 5 \\;", "stdbuf -oL gh pr merge 5", "script -q /dev/null gh pr merge 5", "caffeinate -i gh pr merge 5",
			"arch -arm64 gh pr merge 5", "doas gh pr merge 5", "chronic gh pr merge 5", "ionice -c3 gh pr merge 5",
		]) assertBlocked(await h.call("bash", { command }), "where the rails cannot check it", command);
		writeFileSync(join(h.root, "merge.sh"), "#!/usr/bin/env bash\nset -e\nmerge() {\n  gh pr merge \"$1\" --rebase\n}\nmerge 5\n");
		chmodSync(join(h.root, "merge.sh"), 0o755);
		for (const command of ["./merge.sh", "bash merge.sh", "sh ./merge.sh", `${h.root}/merge.sh`, "source merge.sh", "timeout 60 bash merge.sh"]) {
			assert.equal(isBlocked(await h.call("bash", { command })), true, command);
		}
		writeFileSync(join(h.root, "commit.sh"), "#!/bin/sh\ngit commit --no-verify -m x\n");
		assertBlocked(await h.call("bash", { command: "sh commit.sh" }), "pre-commit hook");
		writeFileSync(join(h.root, "tidy.sh"), "#!/bin/sh\necho tidy\n");
		for (const command of [
			"echo 'gh pr merge 5'", "echo gh pr merge 5 | cat", "bash tidy.sh", "./tidy.sh", "bash -n tidy.sh", "printf x | bash",
			"$EDITOR notes.md", "python3 -c 'print(1)'", "node -e 'console.log(1)'",
			"curl https://api.github.com/repos/owner/repo/pulls/5", "curl -X PUT https://example.com/pulls/5/merge",
			"gh alias list", "rg git src", "which gh", "brew upgrade gh", "find . -name '*.ts'", "/usr/bin/true",
		]) assert.equal(await h.call("bash", { command }), undefined, command);
		const commitTier = join(import.meta.dir, "../scripts/run-ci-quality-gates.sh");
		assert.equal(isBlocked(await h.call("bash", { command: `bash ${commitTier} --tier commit` })), false, "the repository's own gate script parses");
		const testTier = join(import.meta.dir, "../scripts/run-test-tier.sh");
		for (const command of [`bash ${testTier} t1`, "# it's only a note\ngit status", "git status # it's clean", "cat <<'EOF'\nit's data, not $(gh pr merge 5)\nEOF\ngit status",
			"cat <<-EOF\n\tit's indented\n\tEOF\ngit status", "python3 - <<'EOF'\nprint('no process here')\nEOF\ngit status", "git log 2>&1 | head"]) {
			assert.equal(await h.call("bash", { command }), undefined, `comments and heredoc bodies are not shell code: ${command}`);
		}
		assert.equal(isBlocked(await h.call("bash", { command: "bash <<EOF\ngh pr merge 5\nEOF" })), true, "a shell's heredoc is checked as its commands");
		assertBlocked(await h.call("bash", { command: "python3 - <<'EOF'\nimport os; os.system('git push origin main')\nEOF" }), "where the rails cannot check it", "an interpreter's heredoc is its script");
		assert.equal(isBlocked(await h.call("bash", { command: "cat <<EOF\n$(gh pr merge 5)\nEOF" })), true, "an unquoted heredoc runs its substitutions");
	} finally { h.cleanup(); }
});

test("the bash rail only exempts known verbs on the trusted ci-gate client", async () => {
	const h = harness();
	const bin = join(homedir(), ".local/bin");
	const installed = join(bin, "ci-gate");
	const path = process.env["PATH"];
	const stub = "#!/bin/sh\nexit 0\n";
	let created = false;
	try {
		h.govern();
		if (!existsSync(installed)) {
			mkdirSync(bin, { recursive: true });
			writeFileSync(installed, stub, { flag: "wx", mode: 0o755 });
			created = true;
		}
		process.env["PATH"] = `${bin}:${path ?? ""}`;
		for (const [verb, args] of [
			...["submit", "wait", "status", "logs", "cancel"].map(action => [action, ` owner/repo ${ciHead}`]),
			["health", ""], ["jobs", ""],
		]) {
			for (const executable of ["ci-gate", "~/.local/bin/ci-gate", `"${installed}"`]) {
				const command = `${executable} ${verb}${args}`;
				assert.equal(await h.call("bash", { command }), undefined, command);
			}
		}
		const lookalike = join(h.root, "ci-gate");
		writeFileSync(lookalike, stub, { mode: 0o755 });
		const submit = `ci-gate submit owner/repo ${ciHead}`;
		for (const command of [
			`./${submit}`, `"${lookalike}" submit owner/repo ${ciHead}`, "ci-gate gh-anything", "'~/.local/bin/ci-gate' health",
			...["PATH=/tmp/fake:$PATH ", "env PATH=/tmp/fake:$PATH ", "export PATH=/tmp/fake:$PATH; ", "unset PATH; ", "env -u PATH ", "env -i "].map(prefix => prefix + submit),
			...["ci-gate() { ./ci-gate health; }; ", "alias ci-gate=./ci-gate; ", "hash -p ./ci-gate ci-gate; "].map(prefix => prefix + submit),
		]) assertBlocked(await h.call("bash", { command }), "where the rails cannot check it", command);
		writeFileSync(lookalike, "#!/usr/bin/env python3\nimport subprocess\nsubprocess.run(['git', 'push', 'origin', 'main'])\n");
		assertBlocked(await h.call("bash", { command: `python3 ./${submit}` }), "where the rails cannot check it");
		writeFileSync(lookalike, "#!/bin/sh\ngit commit --no-verify -m x\n");
		assertBlocked(await h.call("bash", { command: "sh ./ci-gate health" }), "pre-commit hook");
	} finally {
		restoreEnvironment("PATH", path);
		if (created) rmSync(installed);
		h.cleanup();
	}
});

// The rails refuse any gh command outside gh's built-in set without reading gh's config, so
// mm (an alias for pr merge), sm (a shell alias) and an extension are refused whether or not they exist.
test("gh aliases and extensions are refused: they run commands the rails cannot check", async () => {
	const h = harness();
	try {
		h.govern();
		for (const command of ["gh mm 5 --rebase", "gh sm 5", "gh unknown-extension"]) assertBlocked(await h.call("bash", { command }), "not a built-in gh command", command);
		assert.equal(await h.call("bash", { command: "gh pr view 5" }), undefined);
	} finally { h.cleanup(); }
});

test("Git writes through the eval and github tools are refused", async () => {
	const h = harness();
	try {
		h.govern();
		for (const code of [
			"import subprocess\nsubprocess.run(['gh', 'pr', 'merge', '5'])", "import os\nos.system('git push origin main')",
			"const { execSync } = require('node:child_process'); execSync('gh pr merge 5');", "await Bun.$`git push`", "!git commit --no-verify -m x",
		]) assertBlocked(await h.call("eval", { code }), "eval code that runs git or gh", code);
		for (const code of ["print('git is a tool')", "subprocess.run(['ls'])"]) assert.equal(await h.call("eval", { code }), undefined, code);
		for (const op of ["pr_create", "pr_push", "pr_checkout"]) assertBlocked(await h.call("github", { op }), `github tool's ${op}`, op);
		for (const op of ["repo_view", "search_prs", "run_watch"]) assert.equal(await h.call("github", { op }), undefined, op);
	} finally { h.cleanup(); }
});

test("git config hook-path and alias writes are refused; an in-repo hook directory and reads pass", async () => {
	const h = harness();
	try {
		h.govern();
		mkdirSync(join(h.root, ".githooks"));
		writeFileSync(join(h.root, ".githooks/pre-commit"), "#!/bin/sh\n");
		for (const command of [
			"git config core.hooksPath /dev/null", "git config core.hooksPath ''", "git config --global core.hooksPath .githooks",
			"git config --unset core.hooksPath", "git config core.hooksPath missing", "git config core.hooksPath ../elsewhere",
			"git config set core.hooksPath /tmp/hooks", "git config CORE.HOOKSPATH /tmp", "git config --local core.hooksPath ~/hooks",
			"git config --global alias.x 'commit --no-verify'", "git config alias.ci commit",
		]) assertBlocked(await h.call("bash", { command }), "git config", command);
		for (const command of [
			"git config core.hooksPath .githooks", "git config --get core.hooksPath", "git config --list", "git config --get alias.ci",
			"git config user.name x", `bash ${join(import.meta.dir, "../scripts/install-quality-gates.sh")}`,
		]) assert.equal(await h.call("bash", { command }), undefined, command);
	} finally { h.cleanup(); }
});

test("persistent aliases and functions containing git or gh fail closed", async () => {
	const h = harness();
	try {
		h.govern();
		for (const command of [
			"alias ci=$(printf git)",
			"alias ci='git commit -m x'", "alias review='gh pr view'",
			"alias -p ci='git status'", "alias ll='ls -l' ci='git status'",
			"ci() { git commit -m x; }", "ci(){ git status; }",
			"ci()\n{ git status; }", "if true; then ci() { git status; }; fi",
			"function ci { gh pr view; }", "function ci() { git status; }",
			"function ci {\nif true; then { echo git; }; fi\n}",
			"ci() { echo $(git status); }",
			'ci() { g"it" status; }', "alias ci='g\"it\" status'",
		]) {
			const reason = assertBlocked(await h.call("bash", { command }), "definition contains a git/gh word", command);
			assert.ok(reason.includes("cannot be parsed safely"), command);
		}
		for (const command of [
			"alias ll='ls -l'", "ll() { ls -l; }", "function ll { ls -l; }",
			"function ll() { echo $(date); }", "ll() { cd /missing; }; git commit -m x",
			"echo 'alias ci=git'", "echo 'ci() { git status; }'",
		]) assert.equal(await h.call("bash", { command }), undefined, command);
	} finally { h.cleanup(); }
});

test("uv and poetry separator commits pass the tool-call handler", async () => {
	for (const launcher of ["uv run", "poetry run"]) {
		const h = harness();
		try {
			h.govern();
			assert.equal(await h.emit("tool_call", {
				toolName: "bash", input: { command: `${launcher} -- git commit -m x` },
			}), undefined, launcher);
		} finally { h.cleanup(); }
	}
});

test("an invalid rails.yml mapping fails the load, and reaches only a repository the rails run for", async () => {
	const source = readFileSync(railsConfig, "utf8");
	const dir = mkdtempSync(join(tmpdir(), "agent-rails-guards-config-"));
	try {
		const configPath = join(dir, "rails.yml");
		writeFileSync(configPath, source.replace(/^gitCommand: .*$/m, "gitCommand: '('"));
		const h = harness({ configPath });
		try {
			await h.emit("session_start");
			assert.ok(h.notes.some(note => note.includes("cannot load rails.yml")), h.notes.join("; "));
			const edit = { toolName: "edit", toolCallId: "outside", input: { path: "existing.ts" }, isError: false };
			assert.equal(await h.emit("tool_result", edit), undefined, "a repository without a config gets no rails context");
			assert.equal(await h.emit("session_stop"), undefined, "nor a blocked handoff");
			h.govern();
			assert.ok(isBlocked(await h.call("edit", { path: "existing.ts" })));
			assert.match((await h.emit("tool_result", { ...edit, toolCallId: "governed" }))?.additionalContext ?? "", /cannot load rails.yml/);
			assert.match(reasonOf(await h.emit("session_stop")), /cannot load rails.yml/, "a governed repository still fails closed");
		} finally { h.cleanup(); }
	} finally { rmSync(dir, { recursive: true, force: true }); }
});

test("a repository with no config is outside the rails: nothing is refused, checked or recorded until the owner onboards it", async () => {
	const h = harness();
	try {
		h.pathFailure("must not run");
		await h.emit("session_start");
		forbidGh(h);
		const outsideCalls: [string, Input][] = [
			["write", { path: "tests/new.test.ts", content: "x" }], ["edit", { path: "existing.ts" }], ["edit", { paths: ["existing.ts", "another.ts"] }],
			["bash", { command: "git commit -m x" }], ["bash", { command: "git commit --no-verify -m x" }], ["bash", { command: "git push origin agent/test" }],
			["bash", { command: "git push origin main" }], ["bash", { command: "gh pr create --fill" }],
			["bash", { command: `gh pr merge 7 --rebase --match-head-commit ${ciHead}` }], ["bash", { command: "gh pr merge 7 --admin" }],
			["bash", { command: "sudo ls" }], ["bash", { command: "gh mm 5" }], ["read", { path: "existing.ts" }], ["bash", { command: "git status" }],
		];
		for (const [tool, input] of outsideCalls) assert.equal(await h.call(tool, input), undefined, `${tool} ${JSON.stringify(input)}`);
		assert.match(await h.tool("handoff", { content: "state" }), /handoff needs a repository the rails run for/);
		assert.equal(await h.emit("session_stop"), undefined, "no path check is asked of an unconfigured repository");
		assert.equal(await h.emit("before_agent_start", { reason: "prompt", prompt: "$rollout" }), undefined, "a rollout request gets no rails reply");
		assert.deepEqual(h.activeTools(), [], "no rail tool is offered to the agent");
		h.govern();
		await h.emit("session_start");
		assert.deepEqual(h.activeTools(), ["agentrails", "agentrails_config", "handoff"], "a repository with a config gets the rails' tools");
		assert.deepEqual(h.errors, []);
	} finally { h.cleanup(); }
});

test("an invalid config refuses ordinary work, naming the engine's problems, until the owner repairs it", async () => {
	const h = harness();
	try {
		h.rawConfig(JSON.stringify({ ...harnessConfig("owner/repo"), commands: { commit: "not an argv array" } }));
		for (const [tool, input] of [["edit", { path: "existing.ts" }], ["bash", { command: "git commit -m x" }], ["bash", { command: "git push origin agent/test" }]] as const) {
			const reason = reasonOf(await h.call(tool, input));
			assert.ok(reason.startsWith("Agent rails: owner/repo is not onboarded (invalid: ") && reason.includes("commands.commit: must be a non-empty argv array") &&
				reason.includes("/agentrails onboard"), reason);
		}
		h.govern();
		assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined, "a repaired config governs the next action");
	} finally { h.cleanup(); }
});

async function assertBypassesBlocked(h: Harness): Promise<void> {
	await execute("git", ["config", "alias.pp", "push"], { cwd: h.root });
	await execute("git", ["config", "alias.shellpush", "!git push origin main"], { cwd: h.root });
	for (const command of [
		"git push origin heads/main", "git push origin 'refs/heads/*:refs/heads/*'", "git push origin '+refs/heads/agent/*:refs/heads/*'",
		"git pp origin main", "git shellpush",
	]) {
		assertBlocked(await h.call("bash", { command }), "default branch main is blocked", command);
	}
	const routed: [string, string][] = [
		["git -c push.default=upstream push", "git -c push.default changes where git push sends commits"],
		["git -c remote.origin.push=HEAD:main push", "git -c remote.origin.push changes where git push sends commits"],
		["git -c alias.zz=push zz origin main", "git -c alias.zz defines a command the rails cannot check"],
		["git send-pack origin main", "git send-pack bypasses the push checks"],
		["gh api -X PUT repos/owner/repo/pulls/7/merge", "gh api PUT repos/owner/repo/pulls/7/merge is refused"],
		["gh api --method=put /repos/owner/repo/pulls/7/merge", "gh api PUT repos/owner/repo/pulls/7/merge is refused"],
		["gh api repos/owner/repo/merges -f base=main -f head=agent/test", "gh api POST repos/owner/repo/merges is refused"],
		["gh api -X PATCH repos/owner/repo/git/refs/heads/main -f sha=abc", "gh api PATCH repos/owner/repo/git/refs/heads/main is refused"],
		["gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'", "gh api graphql mutation mergePullRequest is outside"],
	];
	for (const [command, fragment] of routed) {
		assertBlocked(await h.call("bash", { command }), fragment, command);
	}
	for (const command of ["git pp origin agent/test", "gh api repos/owner/repo/pulls/7", "gh api graphql -f query='{ viewer { login } }'"]) {
		assert.equal(await h.call("bash", { command }), undefined, command);
	}
	await execute("git", ["config", "branch.agent/test.remote", "origin"], { cwd: h.root });
	await execute("git", ["config", "branch.agent/test.merge", "refs/heads/main"], { cwd: h.root });
	assertBlocked(await h.call("bash", { command: "git push" }), "default branch main", "a feature branch whose upstream is the default branch");
	await execute("git", ["config", "--unset", "branch.agent/test.merge"], { cwd: h.root });
	await execute("git", ["config", "push.default", "matching"], { cwd: h.root });
	assertBlocked(await h.call("bash", { command: "git push" }), "default branch main", "push.default matching pushes every branch");
	await execute("git", ["config", "--unset", "push.default"], { cwd: h.root });
	await execute("git", ["config", "remote.origin.push", "refs/heads/agent/test:refs/heads/main"], { cwd: h.root });
	assertBlocked(await h.call("bash", { command: "git push origin" }), "default branch main", "a configured push refspec");
	await execute("git", ["config", "--unset", "remote.origin.push"], { cwd: h.root });
	await execute("git", ["symbolic-ref", "HEAD", "refs/heads/main"], { cwd: h.root });
	assertBlocked(await h.call("bash", { command: "git push origin @" }), "default branch main", "@ names the current branch");
	await execute("git", ["symbolic-ref", "HEAD", "refs/heads/agent/test"], { cwd: h.root });
}

test("onboarding mode allows edits, commits, feature pushes and PR creation under the fixed guards; the owner merges", async () => {
	const h = harness({ guardrailsCommand: ["false"] });
	try {
		forbidGh(h);
		h.pathFailure("must not run");
		await h.onboard();
		assert.ok(h.notes.some(note => note.includes("onboarding owner/repo started")), h.notes.join("; "));
		const merge = reasonOf(await h.call("bash", { command: `gh pr merge 7 --rebase --match-head-commit ${ciHead}` }));
		assert.equal(merge, "Agent rails: owner/repo is onboarding, so gh pr merge is refused: the owner merges the bootstrap PR.");
		assert.equal(await h.call("write", { path: "tests/new.test.ts", content: "x" }), undefined, "no reference reads or path checks while onboarding");
		mkdirSync(join(h.root, "tests"));
		writeFileSync(join(h.root, "tests/new.test.ts"), "x\n");
		await execute("git", ["add", "tests/new.test.ts"], { cwd: h.root });
		assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined, "no commit checks run before the config exists");
		assert.ok(h.notes.some(note => note.includes("owner/repo is onboarding; commit checks run once .agentrails/config.json exists")), h.notes.join("; "));
		assertBlocked(await h.call("bash", { command: "git commit --no-verify -m x" }), "pre-commit hook", "the fixed commit guards stay on");
		for (const command of [
			"git push origin main", "git push origin HEAD:main", "git push -f origin +agent/test:refs/heads/main",
			"git push --all origin", "git push origin :", "git push origin --delete main", "git push --repo=origin main",
			"git push -o ci.skip origin main", "sudo git push origin main",
		]) {
			assertBlocked(await h.call("bash", { command }), "default branch main is blocked", command);
		}
		await assertBypassesBlocked(h);
		for (const command of [
			"git push", "git push -u origin agent/test", "git push origin HEAD", "git push --tags origin",
			"git push -o ci.skip origin agent/test", "git push origin agent/test:agent/review", "gh pr create --fill",
		]) {
			assert.equal(await h.call("bash", { command }), undefined, command);
		}
		await execute("git", ["symbolic-ref", "HEAD", "refs/heads/main"], { cwd: h.root });
		for (const command of ["git push", "git push origin HEAD"]) {
			assertBlocked(await h.call("bash", { command }), "default branch main", command);
		}
		await execute("git", ["symbolic-ref", "--delete", "refs/remotes/origin/HEAD"], { cwd: h.root });
		assertBlocked(await h.call("bash", { command: "git push origin agent/test" }), "run git remote set-head origin --auto");
		h.setSession("second");
		assert.equal(await h.call("bash", { command: "git push origin main" }), undefined, "onboarding belongs to the session the owner started it in; another session is outside the rails");
	} finally { h.cleanup(); }
});

test("a repository with a config but no GitHub origin runs the fixed guards only; without a config, nothing", async () => {
	const h = harness({ remote: "https://gitlab.com/owner/repo.git", guardrailsCommand: ["false"] });
	try {
		h.pathFailure("must not run");
		assert.equal(await h.call("bash", { command: "git commit --no-verify -m x" }), undefined, "no config: outside the rails");
		h.rawConfig(JSON.stringify(harnessConfig("owner/repo")));
		assert.equal(await h.call("write", { path: "tests/new.test.ts", content: "x" }), undefined, "no onboarding, reference reads or path checks");
		mkdirSync(join(h.root, "tests"));
		writeFileSync(join(h.root, "tests/new.test.ts"), "x\n");
		await execute("git", ["add", "tests/new.test.ts"], { cwd: h.root });
		assert.equal(await h.call("bash", { command: "git commit -am x" }), undefined, "no commit checks or commit scope");
		assertBlocked(await h.call("bash", { command: "git commit --no-verify -m x" }), "pre-commit hook");
		assertBlocked(await h.call("bash", { command: "git push origin main" }), "default branch main is blocked");
		assert.equal(await h.call("bash", { command: "git push origin agent/test" }), undefined);
		assert.equal(await h.emit("session_stop"), undefined);
	} finally { h.cleanup(); }
});

test("a governed repository keeps the default-branch push block and routes gh pr merge to the merge checks", async () => {
	const h = harness();
	try {
		h.govern();
		assertBlocked(await h.call("bash", { command: "git push origin main" }), "default branch main");
		assert.equal(await h.call("bash", { command: "git push origin agent/test" }), undefined);
		await assertBypassesBlocked(h);
		const merge = reasonOf(await h.call("bash", { command: "gh pr merge 7" }));
		assert.ok(merge.includes("merge requires --match-head-commit"), merge);
	} finally { h.cleanup(); }
});

