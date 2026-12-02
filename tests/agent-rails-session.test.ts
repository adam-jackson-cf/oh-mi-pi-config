import assert from "node:assert/strict";
import { homedir } from "node:os";
import { join } from "node:path";
import { test } from "bun:test";
import { ranCommand, shellJoin } from "../agent/extensions/agent-rails/lib/obligations.ts";

test("commands count only as whole shell commands joined by && with the step's own exit status", () => {
	assert.equal(shellJoin(["make", "it's here"]), "make 'it'\\''s here'");
	const make = { argv: ["make", "sync"], root: "/r" };
	assert.equal(ranCommand("cd x && make sync", make, "/r"), true);
	for (const masked of ["cd x && make sync; echo ok", "make sync || true", "make sync; echo ok", "true || make sync", "echo x # ; make sync",
		"make sync | tail -5", "make sync &", "echo make sync", "make sync --dry-run", "$(make sync)", "make sync\necho ok"]) {
		assert.equal(ranCommand(masked, make, "/r"), false, masked);
	}
	const home = homedir();
	const rollout = { argv: ["python3", join(home, ".omp/scripts/device_rollout.py")], root: join(home, ".omp") };
	for (const run of ["python3 ~/.omp/scripts/device_rollout.py", "python3 ~/.omp/scripts/device_rollout.py 2>&1", "python3 ~/.omp/scripts/device_rollout.py > out.log",
		"cd ~/.omp && python3 scripts/device_rollout.py", "python3 $HOME/.omp/scripts/device_rollout.py", `python3 '${home}/.omp/scripts/device_rollout.py'`]) {
		assert.equal(ranCommand(run, rollout, "/tmp"), true, run);
	}
	assert.equal(ranCommand("python3 scripts/device_rollout.py", rollout, "/tmp"), false, "a relative path resolves from the command's directory");
});
