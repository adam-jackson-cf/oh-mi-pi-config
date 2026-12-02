import assert from "node:assert/strict";
import { appendFileSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, test } from "node:test";
import GuardrailsJestReporter from "../agent/extensions/agent-rails/engine/guardrails/commands/adapters/jest/reporter.ts";

const scratches: string[] = [];
const globalConfig = { rootDir: process.cwd() };

afterEach(() => {
  for (const scratch of scratches.splice(0)) rmSync(scratch, { recursive: true, force: true });
});

function reportPath(): string {
  const scratch = mkdtempSync(join(tmpdir(), "jest-reporter-"));
  scratches.push(scratch);
  return join(scratch, "t1.xml");
}

interface AssertionExtra {
  failureMessages?: string[];
  failing?: boolean;
}

function assertion(title: string, status: string, extra: AssertionExtra = {}) {
  return { ancestorTitles: ["cart"], title, status, duration: 250, failureMessages: [], invocations: 2, ...extra };
}

describe("Jest guardrails reporter", () => {
  test("refuses a run without a tier or with a report inside the repository", () => {
    assert.throws(() => new GuardrailsJestReporter(globalConfig, { tier: "t9", report: reportPath() }), /needs a tier/);
    assert.throws(() => new GuardrailsJestReporter(globalConfig, { tier: "t1", report: "relative.xml" }), /needs a tier/);
    assert.throws(
      () => new GuardrailsJestReporter(globalConfig, { tier: "t1", report: join(process.cwd(), "report.xml") }),
      /outside the target repository/,
    );
  });

  test("puts its guard setup first in every project once, with a scratch home", () => {
    const reporter = new GuardrailsJestReporter(globalConfig, { tier: "t1", report: reportPath() });
    const config = { setupFilesAfterEnv: ["./own-setup.ts"] };
    reporter.onTestFileStart({ context: { config } });
    reporter.onTestFileStart({ context: { config } });
    assert.deepEqual(config.setupFilesAfterEnv, [reporter.setup, "./own-setup.ts"]);
    assert.match(readFileSync(reporter.setup, "utf8"), /jest\/setup\.ts".*\.start\(\{"tier":"t1"/);
    assert.ok(reporter.environment["HOME"]?.startsWith(reporter.settings.allowed[0] ?? "-"));
  });

  test("records every outcome, file error and guard violation in the JUnit report", () => {
    const report = reportPath();
    const reporter = new GuardrailsJestReporter(globalConfig, { tier: "t1", report });
    appendFileSync(reporter.events, [
      JSON.stringify({ kind: "armed", guards: ["fast-tier", "user-data"] }),
      JSON.stringify({ kind: "armed", guards: ["fast-tier"] }),
      JSON.stringify({ kind: "violation", reason: "spawned <git>" }),
    ].join("\n") + "\n");
    reporter.onRunComplete(new Set(), {
      testResults: [{
        testFilePath: join(process.cwd(), "src", "cart.test.ts"),
        testResults: [
          assertion("passes", "passed"),
          assertion("fails", "failed", { failureMessages: ["expected 1 & got 2"] }),
          assertion("waiting on vendor fix", "pending"),
          assertion("known bug", "passed", { failing: true }),
        ],
        testExecError: { message: "import failed" },
      }],
    });
    const xml = readFileSync(report, "utf8");
    assert.match(xml, /<testsuite tests="6" failures="1" errors="2"/);
    assert.match(xml, /name="guardrails.guards" value="fast-tier"/);
    assert.match(xml, /name="guardrails.exit_code" value="1"/);
    assert.match(xml, /file="src\/cart.test.ts" classname="src\/cart.test.ts" name="cart &gt; passes" time="0.25"><properties><property name="retries" value="1"\/><\/properties><\/testcase>/);
    assert.match(xml, /<failure message="expected 1 &amp; got 2"\/>/);
    assert.match(xml, /<skipped message="waiting on vendor fix"\/>/);
    assert.match(xml, /<skipped message="known bug" type="xfail"\/>/);
    assert.match(xml, /name="guardrails::file".*message="import failed"/);
    assert.match(xml, /name="guardrails::violation".*message="spawned &lt;git&gt;"/);
    assert.match(reporter.getLastError()?.message ?? "", /TEST.failure-propagation/);
  });

  test("an empty run fails and a clean run passes", () => {
    const empty = new GuardrailsJestReporter(globalConfig, { tier: "t2", report: reportPath() });
    empty.onRunComplete(new Set(), { testResults: [] });
    assert.match(readFileSync(empty.options.report, "utf8"), /name="guardrails.exit_code" value="1"/);
    assert.ok(empty.getLastError());
    const clean = new GuardrailsJestReporter(globalConfig, { tier: "t2", report: reportPath() });
    clean.onRunComplete(new Set(), {
      testResults: [{ testFilePath: join(process.cwd(), "a.test.ts"), testResults: [assertion("passes", "passed")] }],
    });
    assert.match(readFileSync(clean.options.report, "utf8"), /name="guardrails.exit_code" value="0"/);
    assert.equal(clean.getLastError(), undefined);
  });
});
