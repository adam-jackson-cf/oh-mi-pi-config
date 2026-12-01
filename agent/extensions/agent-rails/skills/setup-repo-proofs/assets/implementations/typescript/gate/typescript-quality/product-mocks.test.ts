import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { renderFinding } from "./finding.ts";
import { productMockFindings } from "./product-mocks.ts";
import type { Scope } from "./scope.ts";

const noScope: Scope = { exclude: [] };
const declaredScope: Scope = { exclude: ["**/*.spec.ts", "support/", "fixture-data/**"] };
const fix = "move the mock into a test file or a declared test support path";

function check(scenario: string, relpath: string, scope: Scope): string[] {
  const source = readFileSync(new URL(`fixtures/product-mocks/${scenario}/${relpath}`, import.meta.url), "utf8");
  return productMockFindings(relpath, source, scope).map(renderFinding);
}

function expected(line: number, problem: string): string {
  return `src/shop.ts:${line}: CODE.no-product-mocks: ${problem}; ${fix}`;
}

test("mock library imports and jest/vi mock calls in product code are reported", () => {
  assert.deepEqual(check("violating", "src/shop.ts", noScope), [
    expected(1, "product code imports mock library sinon"),
    expected(2, "product code imports mock library ts-mockito"),
    expected(3, "product code imports mock library testdouble"),
    expected(4, "product code imports mock library sinon/lib/sinon/stub"),
    expected(5, "product code imports mock library jest-mock"),
    expected(7, "product code imports mock library proxyquire"),
    expected(8, "product code imports mock library mock-require"),
    expected(10, "product code calls jest.mock"),
    expected(11, "product code calls jest.doMock"),
    expected(12, "product code calls jest.unstable_mockModule"),
    expected(13, "product code calls vi.mock"),
    expected(14, "product code calls vi.doMock"),
  ]);
});

test("unlisted modules and calls in product code are not reported", () => {
  assert.deepEqual(check("compliant", "src/shop.ts", noScope), []);
});

for (const relpath of ["spec/shop.spec.ts", "support/fake-shop.ts", "fixture-data/shop.ts"]) {
  test(`declared test, support and fixture path ${relpath} is exempt`, () => {
    assert.deepEqual(check("paths", relpath, declaredScope), []);
    assert.equal(check("paths", relpath, noScope).length, 2);
  });
}
