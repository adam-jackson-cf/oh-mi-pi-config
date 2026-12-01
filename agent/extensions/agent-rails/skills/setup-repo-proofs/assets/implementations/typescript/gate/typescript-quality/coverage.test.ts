import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";
import { childEnvironment } from "./coverage-git.ts";

const entry = fileURLToPath(new URL("coverage.ts", import.meta.url));
const fixtures = fileURLToPath(new URL("fixtures/coverage/", import.meta.url));
const FLOOR_OK = "[typescript-quality] OK: one coverage floor is set";
const RATCHET_OK = "[typescript-quality] OK: no coverage pragma, floor or exclusion change without an exception";
const FLOOR_RULE = /: TEST\.coverage-floor: /;
const RATCHET_RULE = /: TEST\.coverage-ratchet: /;
const MISSING_COMMIT = "0123456789abcdef0123456789abcdef01234567";
const BILLING = "export function total(amount: number): number {\n  return amount * 2;\n}\n";
const BILLING_PRAGMA = "export function total(amount: number): number {\n  /* v8 ignore next */\n  return amount * 2;\n}\n";
const scratch = new Set<string>();

after(() => {
  for (const dir of scratch) {
    rmSync(dir, { recursive: true, force: true });
  }
});

type Outcome = { status: number | null; stdout: string; stderr: string };

function run(args: readonly string[]): Outcome {
  const result = spawnSync(process.execPath, [entry, ...args], {
    encoding: "utf8",
    env: childEnvironment(),
    timeout: 60_000,
  });
  return { status: result.status, stdout: result.stdout, stderr: result.stderr };
}

function floor(name: string): Outcome {
  return run(["floor", "--repo-root", path.join(fixtures, "floor", name)]);
}

function floorIn(files: Record<string, string>): Outcome {
  const root = mkdtempSync(path.join(tmpdir(), "coverage-floor-"));
  scratch.add(root);
  writeTree(root, files);
  return run(["floor", "--repo-root", root]);
}

function vitestConfig(lines: string): string {
  return `import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    coverage: {
      thresholds: {
        lines: ${lines},
      },
    },
  },
});
`;
}

function exceptionFor(rule: string, expires: string, check?: string): string {
  return `[[exception]]
rule = "${rule}"
path = "vitest.config.ts"
reason = "legacy floor"
approved_by = "owner"
expires = "${expires}"
${check === undefined ? "" : `check = "${check}"\n`}`;
}

function c8Config(extra: Record<string, unknown> = {}): string {
  return JSON.stringify({ "check-coverage": true, lines: 95, include: ["src/**"], ...extra });
}

function ratchet(root: string, base: string): Outcome {
  return run(["ratchet", "--repo-root", root, "--base", base]);
}

function git(root: string, args: readonly string[]): string {
  const result = spawnSync("git", ["-C", root, ...args], {
    encoding: "utf8",
    env: childEnvironment(),
    timeout: 60_000,
  });
  assert.equal(result.status, 0, result.stderr);
  return result.stdout.trim();
}

function writeTree(root: string, files: Record<string, string>): void {
  for (const [relpath, content] of Object.entries(files)) {
    mkdirSync(path.dirname(path.join(root, relpath)), { recursive: true });
    writeFileSync(path.join(root, relpath), content);
  }
}

function repository(populate: (root: string) => void): { root: string; base: string } {
  const root = mkdtempSync(path.join(tmpdir(), "coverage-"));
  scratch.add(root);
  git(root, ["init", "-q"]);
  populate(root);
  git(root, ["add", "-A"]);
  git(root, [
    "-c",
    "user.name=fixture",
    "-c",
    "user.email=fixture@example.invalid",
    "-c",
    "commit.gpgsign=false",
    "commit",
    "-q",
    "--no-verify",
    "-m",
    "fixture",
  ]);
  return { root, base: git(root, ["rev-parse", "HEAD"]) };
}

function fixtureRepo(name: string, head: boolean): { root: string; base: string } {
  const repo = repository((root) => cpSync(path.join(fixtures, "ratchet", name, "base"), root, { recursive: true }));
  if (head) {
    cpSync(path.join(fixtures, "ratchet", name, "head"), repo.root, { recursive: true, force: true });
  }
  return repo;
}

test("a floor at the minimum passes", () => {
  const result = floor("at-minimum");
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("a floor below the minimum is a finding", () => {
  const result = floor("below-minimum");
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("an unexpired minimum exception excuses a floor below the minimum", () => {
  const result = floor("below-minimum-excepted");
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("an expired minimum exception does not excuse a floor below the minimum", () => {
  const result = floor("exception-expired");
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("an exception for another check does not excuse a floor below the minimum", () => {
  const result = floor("exception-other-check");
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("a floor set in two homes is a finding", () => {
  const result = floor("two-homes");
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("a floor that is not a numeric literal is a finding", () => {
  const result = floor("not-literal");
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("a missing floor is a finding at proofs.toml", () => {
  const result = floor("missing");
  assert.equal(result.status, 1);
  assert.match(result.stderr, /^proofs\.toml:1: TEST\.coverage-floor: no coverage floor is set;/m);
});

test("a floor under top-level coverage is a finding because Vitest does not read it", () => {
  const result = floorIn({
    "vitest.config.ts": `import { defineConfig } from "vitest/config";\nexport default defineConfig({ coverage: { thresholds: { lines: 95 } } });\n`,
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("a vite config whose coverage settings are not statically readable is a finding", () => {
  const result = floorIn({
    "vite.config.ts": `import { mergeConfig } from "vite";\nexport default mergeConfig({}, {});\n`,
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("an exception without a check excuses a floor below the minimum", () => {
  const result = floorIn({
    "vitest.config.ts": vitestConfig("90"),
    "proofs.toml": exceptionFor("TEST.coverage-floor", "2999-12-31"),
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("an exception expiring today (UTC) still excuses a floor below the minimum", () => {
  const today = new Date().toISOString().slice(0, 10);
  const result = floorIn({
    "vitest.config.ts": vitestConfig("90"),
    "proofs.toml": exceptionFor("TEST.coverage-floor", today, "minimum"),
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("an exception that expired yesterday (UTC) does not excuse a floor below the minimum", () => {
  const yesterday = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10);
  const result = floorIn({
    "vitest.config.ts": vitestConfig("90"),
    "proofs.toml": exceptionFor("TEST.coverage-floor", yesterday, "minimum"),
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("a jest threshold at the minimum passes", () => {
  const result = floor("jest-at-minimum");
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("a c8 check-coverage floor at the minimum passes", () => {
  const result = floor("c8-at-minimum");
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("a c8 floor without check-coverage is not enforced", () => {
  const result = floor("c8-unchecked");
  assert.equal(result.status, 1);
  assert.match(result.stderr, FLOOR_RULE);
});

test("a report option is a usage error", () => {
  const result = run(["floor", "--report", "coverage.json"]);
  assert.equal(result.status, 2);
  assert.match(result.stderr, /usage: node coverage\.ts/);
});

test("a lowered floor is a finding", () => {
  const repo = fixtureRepo("floor-lowered", true);
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, RATCHET_RULE);
  assert.match(result.stderr, /coverage floor lowered from 97 to 96/);
});

test("a removed floor is a finding", () => {
  const repo = fixtureRepo("floor-lowered", false);
  rmSync(path.join(repo.root, "vitest.config.ts"));
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, RATCHET_RULE);
  assert.match(result.stderr, /coverage floor 97 was removed/);
});

test("a raised floor passes", () => {
  const repo = fixtureRepo("floor-raised", true);
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("a lowered floor with an unexpired floor exception passes", () => {
  const repo = fixtureRepo("floor-lowered-excepted", true);
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("an added exclusion is a finding", () => {
  const repo = fixtureRepo("exclusion-added", true);
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, RATCHET_RULE);
  assert.match(result.stderr, /coverage exclusion .* changed/);
});

test("an added exclusion with an exclusion exception passes", () => {
  const repo = fixtureRepo("exclusion-excepted", true);
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("an added coverage pragma is a finding at its line", () => {
  const repo = repository((root) => writeTree(root, { "src/billing.ts": BILLING }));
  writeTree(repo.root, { "src/billing.ts": BILLING_PRAGMA });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /^src\/billing\.ts:2: TEST\.coverage-ratchet: /m);
});

test("an untracked file with a coverage pragma is a finding", () => {
  const repo = repository((root) => writeTree(root, { "src/billing.ts": BILLING }));
  writeTree(repo.root, {
    "src/refund.ts": "export function refund(): number {\n  /* v8 ignore next */\n  return 0;\n}\n",
  });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /^src\/refund\.ts:2: TEST\.coverage-ratchet: /m);
});

test("an unchanged coverage pragma passes while another line changes", () => {
  const repo = repository((root) => writeTree(root, { "src/billing.ts": BILLING_PRAGMA }));
  writeTree(repo.root, { "src/billing.ts": BILLING_PRAGMA.replace("* 2", "* 3") });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("an added coverage pragma with a pragma exception passes", () => {
  const repo = repository((root) => writeTree(root, { "src/billing.ts": BILLING }));
  writeTree(repo.root, {
    "src/billing.ts": BILLING_PRAGMA,
    "proofs.toml": `[[exception]]
rule = "TEST.coverage-ratchet"
path = "src/*.ts"
reason = "legacy hook"
approved_by = "owner"
expires = "2999-12-31"
check = "pragma"
`,
  });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("pragma text inside a string literal passes", () => {
  const repo = repository((root) => writeTree(root, { "src/note.ts": 'export const NOTE = "";\n' }));
  writeTree(repo.root, { "src/note.ts": 'export const NOTE = "/* v8 ignore next */";\n' });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("a ratchet run without a base is a usage error", () => {
  const repo = fixtureRepo("floor-raised", false);
  const result = run(["ratchet", "--repo-root", repo.root]);
  assert.equal(result.status, 2);
  assert.match(result.stderr, /ratchet needs --base COMMIT/);
});

test("an unknown base commit is a usage error", () => {
  const repo = fixtureRepo("floor-raised", false);
  const result = ratchet(repo.root, MISSING_COMMIT);
  assert.equal(result.status, 2);
  assert.match(result.stderr, /base is not a commit/);
});

test("c8 all false is not an exclusion", () => {
  const repo = repository((root) => writeTree(root, { ".c8rc.json": c8Config() }));
  writeTree(repo.root, { ".c8rc.json": c8Config({ all: false }) });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("c8 all true is an exclusion change", () => {
  const repo = repository((root) => writeTree(root, { ".c8rc.json": c8Config() }));
  writeTree(repo.root, { ".c8rc.json": c8Config({ all: true }) });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, RATCHET_RULE);
});

test("a renamed file with an existing coverage pragma is not a finding", () => {
  const repo = repository((root) => writeTree(root, { "src/old.ts": BILLING_PRAGMA }));
  git(repo.root, ["mv", "src/old.ts", "src/new.ts"]);
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("an added coverage pragma in a file whose name git quotes is a finding", () => {
  const name = "src/a\u0001b.ts";
  const repo = repository((root) => writeTree(root, { [name]: BILLING }));
  writeTree(repo.root, { [name]: BILLING_PRAGMA });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stderr, RATCHET_RULE);
});

function vitestCoverage(members: string): string {
  return `import { defineConfig } from "vitest/config";\nconst shared = {};\nexport default defineConfig({\n  test: {\n    coverage: {\n${members}    },\n  },\n});\n`;
}

const OVERRIDABLE_FLOOR = vitestCoverage("      thresholds: {\n        lines: 95,\n        ...shared,\n      },\n");

test("a proofs.toml floor beside a runner floor is a finding at proofs.toml", () => {
  const result = floorIn({
    "vitest.config.ts": vitestConfig("95"),
    "proofs.toml": "[coverage]\nfloor = 95\n",
  });
  assert.equal(result.status, 1);
  assert.match(
    result.stderr,
    /^proofs\.toml:2: TEST\.coverage-floor: coverage\.floor in proofs\.toml is not read by the TypeScript runners;/m,
  );
});

test("a proofs.toml floor with no runner floor is a finding at proofs.toml", () => {
  const result = floorIn({ "proofs.toml": "[coverage]\nfloor = 95\n" });
  assert.equal(result.status, 1);
  assert.match(
    result.stderr,
    /^proofs\.toml:2: TEST\.coverage-floor: coverage\.floor in proofs\.toml is not read by the TypeScript runners;/m,
  );
});

test("a spread after a literal Vitest floor is a finding because it can override the floor", () => {
  const result = floorIn({ "vitest.config.ts": OVERRIDABLE_FLOOR });
  assert.equal(result.status, 1);
  assert.match(
    result.stderr,
    /^vitest\.config\.ts:\d+: TEST\.coverage-floor: test\.coverage\.thresholds has a spread or non-literal member/m,
  );
});

test("a spread before a literal Vitest floor leaves the floor readable", () => {
  const result = floorIn({
    "vitest.config.ts": vitestCoverage("      thresholds: {\n        ...shared,\n        lines: 95,\n      },\n"),
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), FLOOR_OK);
});

test("a spread after a literal Jest threshold is a finding", () => {
  const result = floorIn({
    "jest.config.js": "const shared = {};\nmodule.exports = {\n  coverageThreshold: {\n    global: { lines: 95 },\n    ...shared,\n  },\n};\n",
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /^jest\.config\.js:\d+: TEST\.coverage-floor: coverageThreshold has a spread/m);
});

test("a floor that a later spread can override is a ratchet finding", () => {
  const repo = repository((root) => writeTree(root, { "vitest.config.ts": vitestConfig("95") }));
  writeTree(repo.root, { "vitest.config.ts": OVERRIDABLE_FLOOR });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, RATCHET_RULE);
  assert.match(result.stderr, /coverage floor in test\.coverage\.thresholds changed/);
});

test("an unchanged spread that can override a floor passes the ratchet", () => {
  const repo = repository((root) => writeTree(root, { "vitest.config.ts": OVERRIDABLE_FLOOR }));
  writeTree(repo.root, { "vitest.config.ts": `// shared settings\n${OVERRIDABLE_FLOOR}` });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), RATCHET_OK);
});

test("an exclusion that a later spread can override is a ratchet finding", () => {
  const exclusion = '      exclude: ["src/gen.ts"],\n      thresholds: {\n        lines: 95,\n      },\n';
  const repo = repository((root) => writeTree(root, { "vitest.config.ts": vitestCoverage(exclusion) }));
  writeTree(repo.root, { "vitest.config.ts": vitestCoverage(`${exclusion}      ...shared,\n`) });
  const result = ratchet(repo.root, repo.base);
  assert.equal(result.status, 1);
  assert.match(result.stderr, RATCHET_RULE);
  assert.match(result.stderr, /coverage exclusion in test\.coverage changed/);
});
