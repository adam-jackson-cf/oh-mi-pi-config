import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";

const VALIDATOR = path.join(import.meta.dirname, "validator.ts");

const CLAIM_TABLE = `schema = 1
[scope]
mode = "whole"
[hooks]
check = ["true"]
expect = "x"
[[claim]]
id = "check"
rules = ["A.*"]
control = ["check.sh"]
[[claim.enforced_by]]
point = "hook"
file = "hook.sh"
ref = "check.sh"
[[claim.canary]]
command = ["sh", "check.sh", "{fixture}"]
passing = "good.txt"
violating = "good.txt"
expect = "A.rule"
`;

const EXCEPTION = `[[exception]]
rule = "A.rule"
path = "check.sh"
reason = "owner approved"
approved_by = "owner"
`;

function runValidator(proofs: string): { code: number | null; output: string } {
  const dir = mkdtempSync(path.join(tmpdir(), "proofs-validator-"));
  try {
    writeFileSync(path.join(dir, "proofs.toml"), proofs);
    writeFileSync(path.join(dir, "hook.sh"), "sh check.sh\n");
    writeFileSync(path.join(dir, "check.sh"), "true\n");
    writeFileSync(path.join(dir, "good.txt"), "good\n");
    const result = spawnSync(process.execPath, [VALIDATOR, "--root", dir, "--structure-only"], { encoding: "utf8" });
    return { code: result.status, output: result.stdout + result.stderr };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("arrays of tables decode as lists", () => {
  const { code, output } = runValidator(CLAIM_TABLE);
  assert.equal(code, 0, output);
  assert.match(output, /proofs STRUCTURE_ONLY: 1 claims, 0 exclusions/);
});

test("a float timeout is not an integer", () => {
  const { code, output } = runValidator(`${CLAIM_TABLE}timeout_seconds = 30.0\n`);
  assert.equal(code, 1, output);
  assert.match(output, /proofs FAIL: check: invalid canary timeout/);
});

test("an integer timeout beyond the safe range is out of range", () => {
  const { code, output } = runValidator(`${CLAIM_TABLE}timeout_seconds = 9007199254740993\n`);
  assert.equal(code, 1, output);
  assert.match(output, /proofs FAIL: check: invalid canary timeout/);
});

test("a float schema is not the integer 1", () => {
  const { code, output } = runValidator(CLAIM_TABLE.replace("schema = 1", "schema = 1.0"));
  assert.equal(code, 1, output);
  assert.match(output, /proofs FAIL: schema must be 1/);
});

test("an unquoted date expiry is not a string", () => {
  const { code, output } = runValidator(`${CLAIM_TABLE}${EXCEPTION}expires = 2999-01-01\n`);
  assert.equal(code, 1, output);
  assert.match(output, /proofs FAIL: exception\[0\]: missing expires/);
});

test("a quoted date expiry is accepted", () => {
  const { code, output } = runValidator(`${CLAIM_TABLE}${EXCEPTION}expires = "2999-01-01"\n`);
  assert.equal(code, 0, output);
});

test("a parser error is reported on one line with its position", () => {
  const { code, output } = runValidator("schema = = 1\n");
  assert.equal(code, 1, output);
  assert.equal(
    output,
    "proofs FAIL: cannot read proofs file: proofs.toml: Invalid TOML document: invalid value (at line 1, column 10)\n",
  );
});

function git(dir: string, ...args: string[]): void {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));
  const result = spawnSync(
    "git",
    ["-C", dir, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", ...args],
    { encoding: "utf8", env },
  );
  assert.equal(result.status, 0, result.stderr);
}

test("base reads the logical proofs path behind a symlink", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "proofs-validator-"));
  try {
    writeFileSync(path.join(dir, "proofs.toml"), CLAIM_TABLE);
    writeFileSync(path.join(dir, "hook.sh"), "sh check.sh\n");
    writeFileSync(path.join(dir, "check.sh"), "true\n");
    writeFileSync(path.join(dir, "good.txt"), "good\n");
    git(dir, "init", "-q");
    git(dir, "add", "-A");
    git(dir, "commit", "-q", "-m", "base");
    writeFileSync(
      path.join(dir, "proofs-head.toml"),
      CLAIM_TABLE.replace('rules = ["A.*"]', 'rules = ["B.*"]').replace('expect = "A.rule"', 'expect = "B.rule"'),
    );
    unlinkSync(path.join(dir, "proofs.toml"));
    symlinkSync("proofs-head.toml", path.join(dir, "proofs.toml"));
    const result = spawnSync(
      process.execPath,
      [VALIDATOR, "--root", dir, "--structure-only", "--base", "HEAD"],
      { encoding: "utf8" },
    );
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /proofs FAIL: A\.\*: claim removed since base/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
