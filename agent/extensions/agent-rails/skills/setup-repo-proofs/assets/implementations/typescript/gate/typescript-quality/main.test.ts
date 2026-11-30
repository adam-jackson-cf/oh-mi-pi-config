import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const entry = fileURLToPath(new URL("main.ts", import.meta.url));
const fixtures = fileURLToPath(new URL("fixtures", import.meta.url));

function run(args: readonly string[]): { status: number | null; stdout: string; stderr: string } {
  const result = spawnSync(process.execPath, [entry, "--repo-root", fixtures, ...args], { encoding: "utf8" });
  return { status: result.status, stdout: result.stdout, stderr: result.stderr };
}

test("findings from both rules fail the run", () => {
  const result = run(["placeholder/violating/src/billing.ts", "product-mocks/paths/spec/shop.spec.ts"]);
  assert.equal(result.status, 1);
  const lines = result.stderr.trim().split("\n");
  assert.equal(lines[0], "[typescript-quality] violations:");
  assert.equal(lines.filter((line) => line.includes(": CODE.no-placeholder-bodies: ")).length, 5);
  assert.equal(lines.filter((line) => line.includes(": CODE.no-product-mocks: ")).length, 2);
});

test("declared patterns exempt paths and a clean run passes", () => {
  const result = run(["--exclude", "**/*.spec.ts", "placeholder/compliant/src/billing.ts", "product-mocks/paths/spec/shop.spec.ts"]);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), "[typescript-quality] OK: 2 files checked");
});

test("a path that does not exist is a usage error, never an empty pass", () => {
  const result = run(["placeholder/violatin/src"]);
  assert.equal(result.status, 2);
  assert.match(result.stderr, /no such path: placeholder\/violatin\/src/);
});

test("unknown options are a usage error", () => {
  const result = run(["--bogus"]);
  assert.equal(result.status, 2);
  assert.match(result.stderr, /usage: node main\.ts/);
});

test("a tracked symlink is skipped, so code outside the repository is never read", () => {
  const outside = mkdtempSync(path.join(tmpdir(), "outside-"));
  const repo = mkdtempSync(path.join(tmpdir(), "repo-"));
  writeFileSync(path.join(outside, "vendor.ts"), 'export function run(): void {\n  throw new Error("TODO");\n}\n');
  symlinkSync(path.join(outside, "vendor.ts"), path.join(repo, "vendor.ts"));
  spawnSync("git", ["-C", repo, "init", "-q"]);
  spawnSync("git", ["-C", repo, "add", "vendor.ts"]);
  const result = spawnSync(process.execPath, [entry, "--repo-root", repo], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), "[typescript-quality] OK: 0 files checked");
});
