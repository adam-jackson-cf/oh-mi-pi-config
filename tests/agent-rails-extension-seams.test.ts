import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { describe, test } from "bun:test";
import { machineName, storePath, withStore } from "../agent/extensions/agent-rails/lib/decision-store.ts";
import { commitForm, harness, execute, reasonOf, isBlocked, repoCommand, type Input, mockPrCi, greenCi } from "./agent-rails-seams.harness.ts";

function assertRefused(result: Parameters<typeof reasonOf>[0], fragment: string): void {
	assert.equal(isBlocked(result), true, fragment);
	assert.ok(reasonOf(result).includes(fragment), reasonOf(result));
}

// A git on PATH whose origin remote read fails as the file `how` says (exit128, kill), else runs the real git.
async function withFailingOriginRead(body: (fail: (how: "exit128" | "kill" | "pass") => void) => Promise<void>): Promise<void> {
	const real = execFileSync("sh", ["-c", "command -v git"], { encoding: "utf8", timeout: 30_000 }).trim();
	const dir = realpathSync(mkdtempSync(join(tmpdir(), "failing-git-")));
	const how = join(dir, "how");
	writeFileSync(how, "pass");
	writeFileSync(join(dir, "git"), [
		"#!/bin/sh",
		`case " $* " in *" remote get-url origin "*)`,
		`  case "$(cat '${how}')" in`,
		"    exit128) echo 'fatal: unable to read config file: Resource temporarily unavailable' >&2; exit 128 ;;",
		"    kill) kill -KILL $$ ;;",
		"  esac ;;",
		"esac",
		`exec '${real}' "$@"`,
		"",
	].join("\n"));
	chmodSync(join(dir, "git"), 0o755);
	const previous = process.env["PATH"];
	process.env["PATH"] = `${dir}:${previous ?? ""}`;
	try { await body(value => writeFileSync(how, value)); }
	finally {
		process.env["PATH"] = previous;
		rmSync(dir, { recursive: true, force: true });
	}
}

describe("agent-rails extension", () => {
	test("runs the harness path check with all changed paths, surfacing command failures", async () => {
		const h = harness();
		try {
			h.pathFailure("use feature ownership");
			h.config();
			h.govern();
			writeFileSync(join(h.root, "another.ts"), "export {};\n");
			const result = await h.call("edit", { paths: ["existing.ts", "another.ts"] });
			assert.ok(result?.additionalContext?.includes(join(h.root, "existing.ts")));
			assert.ok(result?.additionalContext?.includes(join(h.root, "another.ts")));
			assert.ok(result?.additionalContext?.includes("use feature ownership"));
			assert.equal(await h.call("edit", { path: "existing.ts" }, {}, true), undefined);
		} finally { h.cleanup(); }
	});

	test("commit preflight runs the staged-diff harness checks once and leaves commands.commit to the hook", async () => {
		const scratch = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-guards-commit-")));
		const log = join(scratch, "runs.log");
		const script = join(scratch, "check.sh");
		writeFileSync(script, `#!/bin/sh\nlabel=$1; shift\necho "$label $* AGENT=\${AGENT+set}" >> '${log}'\necho "$label finding: src/x.py" >&2\neval "exit \\\${FAIL_$label:-0}"\n`, { mode: 0o755 });
		const h = harness({ guardrailsCommand: [script, "harness"] });
		const previous = process.env["AGENT"];
		process.env["AGENT"] = "1";
		try {
			const commit = () => h.call("bash", { command: "git commit -m x" });
			const runs = () => existsSync(log) ? readFileSync(log, "utf8").trim().split("\n") : [];
			assert.equal(await commit(), undefined, "an unconfigured repository is outside the rails");
			assert.deepEqual(runs(), [], "and its commit runs no check");
			h.config({ commands: { commit: [script, "commit"] } });
			await execute("git", ["config", "core.hooksPath", ".githooks"], { cwd: h.root });
			mkdirSync(join(h.root, ".githooks"));
			const hook = join(h.root, ".githooks", "pre-commit");
			assert.match(reasonOf(await commit()), /the pre-commit hook at .*\/\.githooks\/pre-commit is missing or non-executable.*core\.hooksPath/);
			writeFileSync(hook, `#!/bin/sh\nexec '${script}' commit\n`, { mode: 0o644 });
			assert.match(reasonOf(await commit()), /the pre-commit hook at .* is missing or non-executable/);
			assert.deepEqual(runs(), []);
			await execute("chmod", ["+x", hook], { cwd: h.root });
			await execute("git", ["add", "existing.ts"], { cwd: h.root });
			assert.equal(await commit(), undefined);
			assert.deepEqual(runs(), [`harness --repo ${h.root} AGENT=`],
				"only the harness runs during preflight, with AGENT unset");
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "x"], { cwd: h.root });
			assert.deepEqual(runs(), [`harness --repo ${h.root} AGENT=`, "commit  AGENT=set"]);
			rmSync(log);
			process.env["FAIL_harness"] = "1";
			const blocked = await commit();
			assert.equal(isBlocked(blocked), true);
			assert.ok(reasonOf(blocked).includes(`harness checks (guardrails) failed in ${h.root} (exit 1)`), String(blocked?.reason));
			assert.ok(reasonOf(blocked).includes("harness finding: src/x.py"), String(blocked?.reason));
			assert.ok(reasonOf(blocked).includes("/agentrails configure and agentrails_config") &&
				reasonOf(blocked).includes("do not reshape repo code to the harness copy"), "a harness-only finding points at the config's writer, not at reshaping repo code");
			h.config();
			rmSync(log);
			assert.equal((await commit())?.block, true, "harness checks run independently of the configured hook command");
			assert.deepEqual(runs(), [`harness --repo ${h.root} AGENT=`]);
			delete process.env["FAIL_harness"];
			h.unconfigure();
			rmSync(log);
			assert.equal(await commit(), undefined, "a removed config takes the repository outside the rails");
			assert.deepEqual(runs(), [], "a removed config runs no repo or harness check");
		} finally {
			if (previous === undefined) delete process.env["AGENT"]; else process.env["AGENT"] = previous;
			delete process.env["FAIL_harness"];
			h.cleanup(); rmSync(scratch, { recursive: true, force: true });
		}
	});

	test("agent-rails commits run the harness path check over the paths the commit can take, first", async () => {
		const h = harness();
		try {
			writeFileSync(join(h.root, "tracked.ts"), "export {};\n");
			await execute("git", ["add", "existing.ts", "tracked.ts"], { cwd: h.root });
			await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], { cwd: h.root });
			const order: string[] = [];
			let checked: string[] = [];
			let pathFails = false;
			const exec = h.api.exec.bind(h.api);
			h.api.exec = async (command, args, options) => {
				const [name, rest] = repoCommand(command, args);
				if (name === "path-check") {
					order.push("path check"); checked = rest;
					return { code: pathFails ? 1 : 0, killed: false, stdout: "", stderr: pathFails ? "bad path" : "" };
				}
				if (name === "true" || name === "commit-check") { order.push(name); return { code: 0, killed: false, stdout: "", stderr: "" }; }
				return exec(command, args, options);
			};
			h.config({ commands: { commit: ["commit-check"] } });
			h.govern();
			writeFileSync(join(h.root, "existing.ts"), "export const answer = 43;\n");
			writeFileSync(join(h.root, "staged.ts"), "export {};\n");
			await execute("git", ["add", "existing.ts", "staged.ts"], { cwd: h.root });
			writeFileSync(join(h.root, "untracked.ts"), "export {};\n");
			assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined);
			assert.deepEqual(order, ["path check", "true"], "the path check runs before the harness check");
			assert.deepEqual(checked, ["--event", "staged"],
				"the checker derives added and renamed names from the index, not unstaged or untracked paths");
			pathFails = true;
			order.length = 0;
			const blocked = await h.call("bash", { command: "git commit -m x" });
			assert.equal(isBlocked(blocked), true);
			assert.ok(reasonOf(blocked).includes("path check failed") && reasonOf(blocked).includes("bad path"), String(blocked?.reason));
			assert.deepEqual(order, ["path check"], "a path check failure stops before the harness check");
		} finally { h.cleanup(); }
	});

	test("agent-rails commits need no message shape, but must be the call's only change over a fully staged index", async () => {
		const h = harness();
		try {
			h.config({ commands: { commit: ["true"] } });
			h.govern();
			assert.ok(reasonOf(await h.call("bash", { command: "git add -A && git commit -m x" })).endsWith(commitForm));
			for (const command of [
				"git -c core.editor=true commit", "git commit", "git commit -e -m x", "git status && git commit -m x", "cd . && git commit -m x",
				"git commit -m x > commit.log 2>&1", "git commit -m x &>commit.log",
			]) assert.equal(await h.call("bash", { command }), undefined, command);
			for (const command of ["echo bad > src.ts && git commit -m x", "git commit -m x; git push"]) {
				const reason = reasonOf(await h.call("bash", { command }));
				assert.ok(reason.includes("as its own bash command") && reason.endsWith(commitForm), command);
			}
			await execute("git", ["add", "existing.ts"], { cwd: h.root });
			writeFileSync(join(h.root, "existing.ts"), "export const answer = 0;\n");
			assert.ok(reasonOf(await h.call("bash", { command: "git commit -m x" })).includes("unstaged changes"));
			assert.ok(reasonOf(await h.call("bash", { command: "git commit -am x" })).includes("staged index only"), "structured commits commit the staged index the checks saw");
			assert.ok(reasonOf(await h.call("bash", { command: "git --exec-path=/usr/lib/git-core commit -m x" })).includes("points git at another"));
			for (const command of ["git commit --no-verify -m x", "git commit -nm x", "git -c core.hooksPath=/dev/null commit -m x"]) {
				assert.ok((await h.call("bash", { command }))?.reason?.includes("pre-commit hook"), command);
			}
		} finally { h.cleanup(); }
	});

	test("the default harness check is guardrails from the harness's own engine project", async () => {
		const h = harness({ guardrailsCommand: "default" });
		try {
			h.govern();
			const seen: string[][] = [];
			const exec = h.api.exec.bind(h.api);
			h.api.exec = async (command, args, options) => {
				const [name, rest] = repoCommand(command, args);
				if (name !== "uv" || rest.includes("config-check")) return exec(command, args, options);
				assert.equal(options.cwd, h.root);
				seen.push(rest);
				return { code: 0, killed: false, stdout: "", stderr: "" };
			};
			assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined);
			const project = resolve(import.meta.dir, "../agent/extensions/agent-rails/engine");
			assert.deepEqual(seen, [["run", "--project", project, "guardrails", "check", "--repo", h.root]]);
		} finally { h.cleanup(); }
	});

	test("failed path checks persist at handoff and rerun to observe out-of-tool repairs", async () => {
		const h = harness();
		try {
			h.pathFailure("bad path");
			h.config();
			h.govern();
			assert.ok((await h.call("edit", { path: "existing.ts" }))?.additionalContext?.includes("path check failed"));
			assert.equal((await h.emit("session_stop"))?.decision, "block");
			assert.equal((await h.emit("session_stop"))?.decision, "block");
			h.pathFailure();
			assert.equal(await h.emit("session_stop"), undefined);
			h.pathFailure("bad existing.ts path");
			assert.ok((await h.call("edit", { path: "existing.ts" }))?.additionalContext?.includes("path check failed"));
			rmSync(join(h.root, "existing.ts"));
			assert.equal(await h.emit("session_stop"), undefined, "deleted failed paths are not passed back to the checker");
		} finally { h.cleanup(); }
	});


	test("the agentrails_config writer sees this session's skill reads, restored on a branch rebuild and forgotten after compaction", async () => {
		const h = harness();
		try {
			h.govern();
			const unread = "read skill://test-guidance in this session before recording tests";
			const record = () => h.tool("agentrails_config", { section: "tests", value: {}, scope: { kind: "whole" } });
			assert.ok((await record()).includes(unread));
			await h.read("skill://test-guidance");
			assert.ok(!(await record()).includes(unread), "a successful read counts");
			h.setSession("second");
			assert.ok((await record()).includes(unread), "another session has its own reads");
			h.branch.push(
				{ type: "message", message: { role: "assistant", content: [
					{ type: "toolCall", id: "restored", name: "read", arguments: { path: "skill://test-guidance" } },
				] } },
				{ type: "message", message: { role: "toolResult", toolCallId: "restored", isError: false } },
			);
			await h.emit("session_tree");
			assert.ok(!(await record()).includes(unread), "a read on the rebuilt branch is restored");
			await h.emit("session_compact");
			assert.ok((await record()).includes(unread), "compaction forgets reads");
		} finally { h.cleanup(); }
	});

	test("the agentrails tool requires an action and reserves acknowledgement for the main agent", async () => {
		const h = harness();
		try {
			h.govern();
			assert.equal(await h.tool("agentrails", {}), "Agent rails: pass rollout or acknowledge.");
			assert.equal(await h.tool("agentrails", { acknowledge: true }), "Agent rails: no extension change is waiting for acknowledgement.");
			h.context.agent.kind = "sub";
			assert.equal(await h.tool("agentrails", { acknowledge: true }), "Agent rails: only the main agent can call the agentrails tool.");
		} finally { h.cleanup(); }
	});

	test("a repo without an origin remote runs the fixed guards only, whatever its config", async () => {
		const h = harness();
		try {
			h.config();
			h.pathFailure("staged finding");
			assert.ok(reasonOf(await h.call("bash", { command: "git commit -m x" })).includes("staged path check failed"));
			await execute("git", ["remote", "remove", "origin"], { cwd: h.root });
			h.setSession("no-origin");
			assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined, "no commit checks outside GitHub repositories");
			assert.equal(await h.call("edit", { path: "existing.ts" }), undefined, "no onboarding refusal or reference reads");
		} finally { h.cleanup(); }
	});

	test.each(["exit128", "kill"] as const)("an origin remote read that fails (%s) refuses commits and pushes in a governed repo; edits are noted", async how => {
		const h = harness();
		try {
			h.govern();
			await withFailingOriginRead(async fail => {
				fail(how);
				const unresolved = "could not resolve this repository's agent-rails config: git remote get-url origin in";
				for (const command of ["git commit -m x", "git push origin HEAD:agent/feature"]) {
					const refused = await h.call("bash", { command });
					assert.equal(isBlocked(refused), true, command);
					assert.ok(reasonOf(refused).includes(unresolved) && reasonOf(refused).endsWith("; retry."), reasonOf(refused));
				}
				h.notes.length = 0;
				assert.equal(await h.call("edit", { path: "existing.ts" }), undefined, "an edit writes nothing through git: notified, not refused");
				assert.ok(h.notes.some(note => note.includes(unresolved)), h.notes.join("; "));

				h.notes.length = 0;
				h.setSession(`start-${how}`);
				await h.emit("session_start");
				assert.ok(h.notes.some(note => note.includes("at session start") && note.includes("refused until the owner restarts omp")), h.notes.join("; "));
				fail("pass");
				assertRefused(await h.call("bash", { command: "git commit -m x" }), "could not be read at session start");

				await execute("git", ["remote", "remove", "origin"], { cwd: h.root });
				h.setSession(`no-origin-${how}`);
				await h.emit("session_start");
				assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined, "a repo with no origin remote runs the fixed guards only");
			});
		} finally { h.cleanup(); }
	});

	test("checks AST mutation on resolve, not its preview", async () => {
		const h = harness();
		try {
			h.pathFailure("bad path");
			h.config();
			h.govern();
			assert.equal(await h.call("ast_edit", { paths: ["existing.ts"] }, {
				applied: false, files: ["existing.ts"], totalReplacements: 1,
			}), undefined);
			assert.equal(await h.emit("session_stop"), undefined);
			const result = await h.call("write", { path: "xd://resolve", content: "Apply the rewrite" }, {
				applied: true, files: ["existing.ts"],
			});
			assert.ok(result?.additionalContext?.includes("bad path"));
			assert.equal((await h.emit("session_stop"))?.decision, "block");
		} finally { h.cleanup(); }
	});
});

test("path checks forget deleted and ignored failures without skipping live repository paths", async () => {
	const h = harness();
	try {
		await execute("git", ["init"], { cwd: h.root });
		writeFileSync(join(h.root, ".gitignore"), "ignored.ts\n");
		writeFileSync(join(h.root, "ignored.ts"), "scratch");
		let checked: string[][] = [];
		const exec = h.api.exec.bind(h.api);
		h.api.exec = async (command, args, options) => {
			const [name, rest] = repoCommand(command, args);
			if (name === "path-check") { checked.push(rest); return { code: 1, killed: false, stdout: "", stderr: "bad live path" }; }
			return exec(command, args, options);
		};
		h.config();
		h.govern();
		await h.call("edit", { paths: ["existing.ts", "ignored.ts", "deleted.ts"] });
		assert.deepEqual(checked, [["--event", "edit", join(h.root, "existing.ts")]]);
		rmSync(join(h.root, "existing.ts"));
		await h.call("edit", { path: "ignored.ts" });
		assert.equal(await h.emit("session_stop"), undefined);
		assert.equal(checked.length, 1);
	} finally { h.cleanup(); }
});

test("edit tools never write Git directory internals, and live files still reach the path check", async () => {
	const h = harness();
	try {
		const internal = join(h.root, ".git/info/exclude");
		const live = join(h.root, "live.ts");
		writeFileSync(internal, "# session edit\n");
		writeFileSync(live, "export const live = true;\n");
		const checked: string[][] = [];
		const exec = h.api.exec.bind(h.api);
		h.api.exec = async (command, args, options) => {
			const [name, rest] = repoCommand(command, args);
			if (name === "path-check") { checked.push(rest); return { code: 0, killed: false, stdout: "", stderr: "" }; }
			return exec(command, args, options);
		};
		h.config();
		h.govern();
		assert.ok(reasonOf(await h.call("edit", { paths: [internal, live] })).includes("inside Git's internal directory"));
		await h.call("edit", { paths: [live] });
		assert.deepEqual(checked, [["--event", "edit", live]]);
	} finally { h.cleanup(); }
});

test("path checks ignore content edits to existing tracked names", async () => {
	const h = harness();
	try {
		const path = join(h.root, "existing.ts");
		const committed = readFileSync(path, "utf8");
		await execute("git", ["add", "--", "existing.ts"], { cwd: h.root });
		await execute("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "tracked fixture"], { cwd: h.root });
		writeFileSync(path, "export const answer = 43;\n");
		const checked: string[][] = [];
		const exec = h.api.exec.bind(h.api);
		h.api.exec = async (command, args, options) => {
			const [name, rest] = repoCommand(command, args);
			if (name === "path-check") { checked.push(rest); return { code: 1, killed: false, stdout: "", stderr: "bad tracked path" }; }
			return exec(command, args, options);
		};
		h.config();
		h.govern();
		assert.equal(await h.call("edit", { path }), undefined);
		assert.deepEqual(checked, []);
		writeFileSync(path, committed);
		assert.equal(await h.emit("session_stop"), undefined);
		assert.deepEqual(checked, []);
	} finally { h.cleanup(); }
});

test("path checks keep ignored files excluded when a path crosses a symlink", async () => {
	const h = harness();
	const outside = mkdtempSync(join(tmpdir(), "agent-rails-guards-pathcheck-"));
	try {
		writeFileSync(join(h.root, ".gitignore"), "node_modules/\n");
		mkdirSync(join(h.root, "node_modules/pkg"), { recursive: true });
		const ignored = join(h.root, "node_modules/pkg/index.js");
		writeFileSync(ignored, "module.exports = true;\n");
		writeFileSync(join(outside, "file"), "live\n");
		symlinkSync(outside, join(h.root, "link"), "dir");
		const checked: string[][] = [];
		const exec = h.api.exec.bind(h.api);
		h.api.exec = async (command, args, options) => {
			const [name, rest] = repoCommand(command, args);
			if (name === "path-check") { checked.push(rest); return { code: 0, killed: false, stdout: "", stderr: "" }; }
			return exec(command, args, options);
		};
		h.config();
		h.govern();
		await h.call("edit", { paths: [ignored, join(h.root, "link/file")] });
		assert.ok(!checked.some(args => args.some(path => path.includes("node_modules/"))),
			"ignored paths must not reach the path check when another path breaks git check-ignore");
	} finally { h.cleanup(); rmSync(outside, { recursive: true, force: true }); }
});

test("agent tools never write a repository's agent-rails config; reads pass", async () => {
	const h = harness();
	try {
		h.config();
		const text = h.configText();
		const foreign = join(h.machine, "elsewhere", ".agentrails", "config.json");
		for (const path of [h.repoConfigPath, ".agentrails/config.json", join(h.root, ".agentrails", "draft.json"), foreign]) {
			const calls: [string, Input][] = [["write", { path, content: "{}" }], ["edit", { paths: [path] }], ["ast_edit", { paths: [path] }]];
			for (const [tool, input] of calls) {
				const refused = await h.call(tool, input);
				assert.equal(isBlocked(refused), true, `${tool} ${path}`);
				assert.ok(reasonOf(refused).includes("agent-rails config (.agentrails/); agents read it but never write it"), reasonOf(refused));
			}
		}
		h.context.agent.kind = "sub";
		assert.equal(isBlocked(await h.call("write", { path: h.repoConfigPath, content: "{}" })), true, "subagents never write it either");
		h.context.agent.kind = "main";
		for (const command of ["cp /tmp/x .agentrails/config.json", "echo '{}' > .agentrails/config.json", "sed -i '' s/ask/allowed/ .agentrails/config.json",
			"rm -rf .agentrails", `python3 -c "open('${h.repoConfigPath}', 'w').write('{}')"`, "mv /tmp/config.json ~/repo/.agentrails/"]) {
			const refused = await h.call("bash", { command });
			assert.equal(isBlocked(refused), true, command);
			assert.ok(reasonOf(refused).includes("an agent-rails config"), `${command}: ${reasonOf(refused)}`);
		}
		const evalWrite = await h.call("eval", { code: `open('${h.repoConfigPath}', 'w').write('{}')` });
		assert.ok(reasonOf(evalWrite).includes("eval may not write rail state"), reasonOf(evalWrite));
		for (const command of ["cat .agentrails/config.json", "jq .autonomy .agentrails/config.json", "ls .agentrails"]) {
			assert.equal(await h.call("bash", { command }), undefined, command);
		}
		assert.equal(await h.call("read", { path: h.repoConfigPath }), undefined, "agents read the config");
		assert.equal(h.configText(), text);
	} finally { h.cleanup(); }
});

test("path checks canonicalize a symlinked repository root before executing", async () => {
	const h = harness();
	const aliases = mkdtempSync(join(tmpdir(), "agent-rails-guards-alias-"));
	try {
		const alias = join(aliases, "repo");
		symlinkSync(h.root, alias);
		h.context.cwd = alias;
		h.config();
		h.govern();
		const exec = h.api.exec.bind(h.api);
		let checked = false;
		h.api.exec = async (command, args, options) => {
			const [name, rest] = repoCommand(command, args);
			if (name === "path-check") {
				checked = true;
				assert.equal(options.cwd, h.root);
				assert.deepEqual(rest, ["--event", "edit", join(h.root, "existing.ts")]);
				return { code: 0, killed: false, stdout: "", stderr: "" };
			}
			return exec(command, args, options);
		};
		assert.equal(await h.call("edit", { path: join(alias, "existing.ts") }), undefined);
		assert.equal(checked, true);
	} finally { h.cleanup(); rmSync(aliases, { recursive: true, force: true }); }
});

test("path check runs under the one fixed rails timeout; a killed checker is surfaced, not thrown", async () => {
	const h = harness();
	try {
		const timeouts: (number | undefined)[] = [];
		const exec = h.api.exec.bind(h.api);
		h.api.exec = async (command, args, options) => {
			const [name] = repoCommand(command, args);
			if (name === "path-check") { timeouts.push(options.timeout); return { code: 1, killed: true, stdout: "", stderr: "" }; }
			return exec(command, args, options);
		};
		h.config();
		h.govern();
		assert.ok((await h.call("edit", { path: "existing.ts" }))?.additionalContext?.includes("path check failed"));
		assert.deepEqual(timeouts, [20000]);
	} finally { h.cleanup(); }
});

test("child handoff requires its own repaired path checks", async () => {
	const h = harness();
	try {
		h.context.agent.kind = "sub";
		assert.equal(await h.emit("session_stop"), undefined);
		h.pathFailure("bad path");
		h.config({ commands: { commit: ["not-run"], ci: ["not-run"] } });
		h.govern();
		await h.call("edit", { path: join(h.root, "existing.ts") });
		assert.equal((await h.emit("session_stop"))?.decision, "block");
		h.pathFailure();
		assert.equal(await h.emit("session_stop"), undefined);
	} finally { h.cleanup(); }
});

test("linked worktrees resolve the main checkout's config", async () => {
	const h = harness();
	const linked = `${h.root}-linked`;
	try {
		h.config();
		await execute("git", ["-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "--allow-empty", "-m", "seed"], { cwd: h.root });
		await execute("git", ["worktree", "add", "-b", "agent/source", linked], { cwd: h.root });
		h.context.cwd = linked;
		assert.equal(existsSync(join(linked, ".agentrails")), false, "the linked worktree holds no config of its own");
		const head = (await execute("git", ["rev-parse", "HEAD"], { cwd: linked })).stdout.trim();
		mockPrCi({ ...h, root: linked }, greenCi, { head, selector: "3" });
		assert.equal(await h.call("bash", { command: `gh pr merge 3 --rebase --match-head-commit=${head}` }), undefined);
	} finally { h.cleanup(); rmSync(linked, { recursive: true, force: true }); }
});

test("mise directory options resolve the wrapped commit repository", async () => {
	const h = harness();
	const target = harness({ configRoot: h.configDir, remote: "git@github.com:owner/target.git" });
	try {
		target.config({ commands: { commit: ["true"] } });
		target.govern();
		target.pathFailure("wrapped repository finding");
		const exec = h.api.exec.bind(h.api);
		h.api.exec = (command, args, options) => options.cwd === target.root ? target.api.exec(command, args, options) : exec(command, args, options);
		for (const command of [
			`mise x -C '${target.root}' -- git commit -m x`,
			`mise exec --cd='${target.root}' node@20 -- git commit -m x`,
		]) {
			const enforced = await h.call("bash", { command });
			assert.ok(reasonOf(enforced).includes(`staged path check failed in ${target.root}`), `the wrapped repo's config is enforced: ${command}`);
		}
		const unresolved = await h.call("bash", { command: "mise x -C /nonexistent-rails-directory -- git commit -m x" });
		assert.equal(isBlocked(unresolved), true);
		assert.ok(reasonOf(unresolved).includes("effective cwd"));
	} finally { h.cleanup(); target.cleanup(); }
});

test.each(["outside", "governed"])("repo-scoped harness process runs only in a governed repository (%s)", async scope => {
	const h = harness(scope === "outside" ? { remote: "https://gitlab.com/owner/repo.git" } : {});
	try {
		if (scope === "governed") h.govern();
		h.pathFailure("path policy violation");
		const edit = await h.call("write", { path: "tests/new.test.ts" });
		if (scope === "governed") {
			assert.equal(isBlocked(edit), false, "a governed repository needs no reads before a new test file");
			writeFileSync(join(h.root, "existing.ts"), "export const answer = 43;\n");
			assert.ok((await h.call("edit", { path: "existing.ts" }))?.additionalContext?.includes("path policy violation"));
			assert.equal((await h.emit("session_stop"))?.decision, "block");
			h.pathFailure();
		} else {
			assert.equal(edit, undefined);
			assert.equal(await h.call("edit", { path: "existing.ts" }), undefined);
		}
		assert.equal(await h.emit("session_stop"), undefined);
	} finally { h.cleanup(); }
});

test("edit and handoff policy follows each edited repo, not the session cwd", async () => {
	const h = harness();
	const other = harness({ configRoot: h.configDir, remote: "https://gitlab.com/owner/other.git" });
	try {
		h.govern();
		h.pathFailure("enabled repo violation");
		assert.equal(await h.call("edit", { path: join(other.root, "existing.ts") }), undefined);
		assert.equal(await h.emit("session_stop"), undefined, "editing only an ungoverned repo runs no path check");
		assert.ok((await h.call("edit", { path: join(h.root, "existing.ts") }))?.additionalContext?.includes("enabled repo violation"));
		assert.equal((await h.emit("session_stop"))?.decision, "block");
		h.unconfigure();
		assert.equal(await h.emit("session_stop"), undefined, "a removed config suppresses outstanding retries");
		assert.equal(await h.call("edit", { path: join(h.root, "existing.ts") }), undefined, "and takes the repo outside the rails");
	} finally { h.cleanup(); other.cleanup(); }
});

test("gates.commitChecks and gates.pathCheck switch the commit checks and the path checks off one by one", async () => {
	const scratch = realpathSync(mkdtempSync(join(tmpdir(), "rails-gates-")));
	const log = join(scratch, "runs.log");
	const script = join(scratch, "check.sh");
	writeFileSync(script, `#!/bin/sh\necho "$1" >> '${log}'\nexit 1\n`, { mode: 0o755 });
	const h = harness({ guardrailsCommand: [script, "harness"] });
	try {
		const runs = () => existsSync(log) ? readFileSync(log, "utf8").trim().split("\n") : [];
		const pathChecks: string[][] = [];
		const exec = h.api.exec.bind(h.api);
		h.api.exec = async (command, args, options) => {
			const [name, rest] = repoCommand(command, args);
			if (name === "path-check") pathChecks.push(rest);
			return exec(command, args, options);
		};
		h.pathFailure("bad path");
		h.govern();
		h.config({ commands: { commit: [script, "commit"] } });
		assert.ok(reasonOf(await h.call("bash", { command: "git commit -m x" })).includes("staged path check failed"), "every gate is on by default");
		h.config({ commands: { commit: [script, "commit"] }, gates: { pathCheck: false } });
		assert.ok(reasonOf(await h.call("bash", { command: "git commit -m x" })).includes("harness checks (guardrails) failed"));
		assert.deepEqual(runs(), ["harness"]);
		pathChecks.length = 0;
		writeFileSync(join(h.root, "fresh.ts"), "export {};\n");
		assert.equal(await h.call("edit", { path: "fresh.ts" }), undefined, "gates.pathCheck false runs no post-edit path check");
		assert.ok(!reasonOf(await h.emit("session_stop")).includes("path check"), "nor a handoff path check");
		assert.deepEqual(pathChecks, [], "no path check ran");
		h.config({ commands: { commit: [script, "commit"] }, gates: { pathCheck: false, commitChecks: false } });
		rmSync(log);
		assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined, "gates.commitChecks false skips the harness checks");
		assert.deepEqual(runs(), []);
		h.config({ commands: { commit: ["true"] }, gates: { commitChecks: false } });
		assert.ok(reasonOf(await h.call("bash", { command: "git commit -m x" })).includes("staged path check failed"), "the staged path check follows gates.pathCheck alone");
		assert.ok(reasonOf(await h.call("bash", { command: "git commit -a -m x" })).includes("commit the staged index only"), "commit-scope stays fixed");
	} finally { h.cleanup(); rmSync(scratch, { recursive: true, force: true }); }
});

type LedgerHarness = ReturnType<typeof harness>;
type LedgerRow = {
	ts: string; session: string; repo: string | null; tool: string; kind: string; code: string;
	reason: string | null; calls: number | null; refusals: number | null; machine: string;
};

function ledger(h: LedgerHarness): LedgerRow[] {
	const path = storePath(h.machine);
	if (!existsSync(path)) return [];
	return withStore(db => db.query<LedgerRow, []>(
		"SELECT ts, session, repo, tool, kind, code, reason, calls, refusals, machine FROM rail_events ORDER BY id",
	).all(), path);
}

function brief(entries: LedgerRow[]): string[] {
	return entries.map(entry => `${entry.kind} ${entry.code} ${entry.tool}${entry.kind === "resolved" ? ` calls=${entry.calls} refusals=${entry.refusals}` : ""}`);
}

describe("rails ledger", () => {
	test("a refusal writes a coded block row and a later passing call on the same target resolves it", async () => {
		const h = harness();
		try {
			h.rawConfig("{broken");
			assert.equal(isBlocked(await h.call("edit", { path: "existing.ts" })), true);
			assert.equal(isBlocked(await h.call("edit", { path: "existing.ts" })), true);
			await h.call("bash", { command: "ls" });
			const [first] = ledger(h);
			assert.ok(first);
			assert.equal(first.session, "first");
			assert.equal(first.repo, "owner/repo");
			assert.equal(first.machine, machineName());
			assert.ok(first.reason?.startsWith("Agent rails: owner/repo is not onboarded (invalid)."), first.reason ?? "");
			h.govern();
			assert.equal(await h.call("edit", { path: "existing.ts" }), undefined);
			assert.deepEqual(brief(ledger(h)), ["block config-invalid edit", "block config-invalid edit", "resolved config-invalid edit calls=3 refusals=2"],
				"an unrelated passing call resolves nothing; the episode counts both refusals and the calls to the pass");
			assert.equal(await h.call("edit", { path: "existing.ts" }), undefined);
			assert.equal(ledger(h).length, 3, "passing calls with no open episode write nothing");
		} finally { h.cleanup(); }
	});

	test("Git refusals carry their own codes and resolve on the same Git verb", async () => {
		const h = harness();
		try {
			h.govern();
			assert.equal(isBlocked(await h.call("bash", { command: "git commit -a -m x" })), true);
			assert.equal(isBlocked(await h.call("bash", { command: "git push origin main" })), true);
			assert.equal(await h.call("bash", { command: "git commit -m x" }), undefined);
			const override = await h.call("bash", { command: "gh pr create -R other/repo" });
			assert.ok(reasonOf(override).startsWith("Agent rails: policy could not be evaluated: Error: gh remote repository overrides"), "the text is unchanged");
			assert.equal(isBlocked(await h.call("bash", { command: "echo 'unterminated" })), true);
			assert.deepEqual(brief(ledger(h)), ["block commit-scope bash", "block push-default-branch bash", "resolved commit-scope bash calls=2 refusals=1",
				"block gh-repo-override bash", "block shell-unparseable bash"]);
			assert.equal(ledger(h)[0]?.repo, "owner/repo");
		} finally { h.cleanup(); }
	});

	test("ledger rows never carry command output bodies or hook-skip values", async () => {
		const scratch = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-ledger-")));
		const script = join(scratch, "check.sh");
		writeFileSync(script, "#!/bin/sh\necho 'COMMIT-BODY finding in src/x.py'\nexit 3\n", { mode: 0o755 });
		const h = harness({ guardrailsCommand: [script] });
		try {
			h.govern();
			const blocked = await h.call("bash", { command: "git commit -m x" });
			assert.ok(reasonOf(blocked).includes("COMMIT-BODY"), "the agent still sees the output");
			h.pathFailure("STAGED-BODY naming finding");
			assert.ok(reasonOf(await h.call("bash", { command: "git commit -m x" })).includes("STAGED-BODY"));
			assert.equal(isBlocked(await h.call("bash", { command: "SKIP=SKIP-VALUE git commit -m x" })), true);
			const entries = ledger(h);
			assert.deepEqual(entries.map(entry => entry.code), ["harness-checks", "staged-path-check", "hook-env"]);
			const summaries = [
				`Agent rails: harness checks (guardrails) failed in ${h.root} (exit 3)`,
				`Agent rails: staged path check failed in ${h.root}`,
				"Agent rails: pre-commit hook environment mutation is forbidden: SKIP",
			];
			entries.forEach((entry, index) => {
				const reason = entry.reason ?? "";
				assert.ok(reason.length <= 200, `reasons are capped at 200 characters: ${reason}`);
				assert.ok((summaries[index] ?? "").startsWith(reason.replace(/…$/, "")), `the reason is the summary: ${reason}`);
			});
			const stored = JSON.stringify(entries);
			for (const body of ["COMMIT-BODY", "STAGED-BODY", "SKIP-VALUE"]) assert.equal(stored.includes(body), false, body);
		} finally { h.cleanup(); rmSync(scratch, { recursive: true, force: true }); }
	});

	test("a failed commit check shows its failing step, the end of its output, and where the full output is", async () => {
		const scratch = realpathSync(mkdtempSync(join(tmpdir(), "agent-rails-commit-output-")));
		const script = join(scratch, "gate.sh");
		writeFileSync(script, "#!/bin/sh\necho 'step audit: start'\nfor i in $(seq 400); do echo \"audit noise line $i checked statuses\" >&2; done\necho 'step tests: FAILING-STEP tests/test_x.py::test_y'\nexit 1\n", { mode: 0o755 });
		const h = harness({ guardrailsCommand: [script] });
		try {
			h.govern();
			const reason = reasonOf(await h.call("bash", { command: "git commit -m x" }));
			assert.ok(reason.includes("FAILING-STEP tests/test_x.py::test_y"), `the failing step's output is shown: ${reason.slice(0, 300)}`);
			assert.ok(reason.indexOf("audit noise line 400") < reason.indexOf("FAILING-STEP"), "output keeps the order the steps wrote it in");
			const log = /full output: (\S+)/.exec(reason)?.[1] ?? "";
			const text = readFileSync(log, "utf8");
			for (const line of ["step audit: start", "audit noise line 1 checked", "FAILING-STEP"]) assert.ok(text.includes(line), `the full output keeps ${line}`);
		} finally { h.cleanup(); rmSync(scratch, { recursive: true, force: true }); }
	});

	test("post-edit path-check failures are logged without their findings and resolve when the path check passes", async () => {
		const h = harness();
		try {
			h.govern();
			h.pathFailure("FINDING-BODY use feature ownership");
			writeFileSync(join(h.root, "another.ts"), "export {};\n");
			const result = await h.call("edit", { path: "another.ts" });
			assert.ok(result?.additionalContext?.includes("FINDING-BODY"));
			h.pathFailure();
			assert.equal(await h.call("edit", { path: "existing.ts" }), undefined);
			const entries = ledger(h);
			assert.deepEqual(brief(entries), ["context path-check edit", "resolved path-check edit calls=1 refusals=1"]);
			assert.equal(entries[0]?.reason, `Agent rails: path check failed in ${h.root}`);
		} finally { h.cleanup(); }
	});

	test("a refused handoff resolves when a later handoff passes", async () => {
		const h = harness();
		try {
			h.govern();
			h.pathFailure("bad path");
			await h.call("edit", { path: "existing.ts" });
			assert.equal((await h.emit("session_stop"))?.decision, "block");
			h.pathFailure();
			assert.equal(await h.emit("session_stop"), undefined);
			assert.deepEqual(brief(ledger(h)), ["context path-check edit", "block handoff-path-check session_stop",
				"resolved path-check edit calls=0 refusals=1", "resolved handoff-path-check session_stop calls=0 refusals=1"]);
		} finally { h.cleanup(); }
	});

	test("a ledger write failure is noted and never changes the decision", async () => {
		const h = harness();
		try {
			writeFileSync(join(h.machine, "agent-rails"), "not a directory\n");
			h.rawConfig("{broken");
			const blocked = await h.call("bash", { command: "git commit -m x" });
			assert.equal(isBlocked(blocked), true);
			assert.ok(reasonOf(blocked).includes("owner/repo is not onboarded (invalid: "));
			assert.ok(h.notes.some(note => note.startsWith(`Agent rails: cannot write the rails ledger ${storePath(h.machine)}:`)), h.notes.join("\n"));
		} finally { h.cleanup(); }
	});
});
