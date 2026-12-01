import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { renderFinding } from "./finding.ts";
import { placeholderFindings } from "./placeholder.ts";
import type { Scope } from "./scope.ts";

const noScope: Scope = { exclude: [] };
const declaredScope: Scope = { exclude: ["**/*.spec.ts", "support/", "fixture-data/**"] };
const fix = "implement it or delete the declaration";

function check(scenario: string, relpath: string, scope: Scope): string[] {
  const source = readFileSync(new URL(`fixtures/placeholder/${scenario}/${relpath}`, import.meta.url), "utf8");
  return placeholderFindings(relpath, source, scope).map(renderFinding);
}

test("whole-body placeholder throws are reported", () => {
  assert.deepEqual(check("violating", "src/billing.ts", noScope), [
    `src/billing.ts:2: CODE.no-placeholder-bodies: charge has a placeholder body (throw new Error("not implemented")); ${fix}`,
    `src/billing.ts:7: CODE.no-placeholder-bodies: post has a placeholder body (throw new Error("TODO: post entries")); ${fix}`,
    `src/billing.ts:12: CODE.no-placeholder-bodies: refund has a placeholder body (throw Error("TBD")); ${fix}`,
    `src/billing.ts:16: CODE.no-placeholder-bodies: audit has a placeholder body (throw new NotImplementedError(\`Not yet implemented\`)); ${fix}`,
    `src/billing.ts:21: CODE.no-placeholder-bodies: settle has a placeholder body (throw new errors.UnimplementedError("unimplemented")); ${fix}`,
  ]);
});

test("real bodies, guarded throws and non-placeholder messages are not reported", () => {
  assert.deepEqual(check("compliant", "src/billing.ts", noScope), []);
});

test("declaration files are exempt", () => {
  const source = readFileSync(new URL("fixtures/placeholder/declaration/src/billing.d.ts", import.meta.url), "utf8");
  assert.deepEqual(check("declaration", "src/billing.d.ts", noScope), []);
  assert.equal(placeholderFindings("src/billing.ts", source, noScope).length, 1);
});

test("abstract methods are exempt", () => {
  assert.deepEqual(check("abstract", "src/billing.ts", noScope), []);
});

test("overload signatures are exempt", () => {
  assert.deepEqual(check("overload", "src/billing.ts", noScope), []);
});

for (const relpath of ["spec/billing.spec.ts", "support/fake-billing.ts", "fixture-data/billing.ts"]) {
  test(`declared test, support and fixture path ${relpath} is exempt`, () => {
    assert.deepEqual(check("paths", relpath, declaredScope), []);
    assert.equal(check("paths", relpath, noScope).length, 1);
  });
}
