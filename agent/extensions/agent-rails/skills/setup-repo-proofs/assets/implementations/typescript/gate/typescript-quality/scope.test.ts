import assert from "node:assert/strict";
import test from "node:test";

import { isBundledExclusion } from "./scope.ts";

test("dependency and tool folders are skipped at any depth", () => {
  for (const relpath of ["node_modules/pkg/index.ts", "packages/web/node_modules/pkg/index.ts", "apps/site/.next/server.js"]) {
    assert.equal(isBundledExclusion(relpath), true, relpath);
  }
});

test("build output is skipped only at the repository root", () => {
  assert.equal(isBundledExclusion("dist/index.js"), true);
  assert.equal(isBundledExclusion("build/main.ts"), true);
  assert.equal(isBundledExclusion("src/release/build/steps.ts"), false);
  assert.equal(isBundledExclusion("src/app/billing.ts"), false);
});
