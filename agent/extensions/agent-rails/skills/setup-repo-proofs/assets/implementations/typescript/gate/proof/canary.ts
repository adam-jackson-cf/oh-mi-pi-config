import { run } from "./commands.ts";
import type { Context, Table } from "./values.ts";
import { argv, checkedTable, fail, guard, isInteger, repoPath, text } from "./values.ts";

type CanarySpec = {
  command: string[];
  passing: string;
  violating: string;
  expect: string;
  timeout: number;
};

const CANARY_FIELDS = ["command", "passing", "violating", "expect", "timeout_seconds", "rule"];

export function canary(context: Context, claimId: string, value: unknown): void {
  const spec = canarySpec(context.root, claimId, value);
  if (!context.run) {
    return;
  }
  runCanary(context.root, claimId, spec, spec.passing, true);
  runCanary(context.root, claimId, spec, spec.violating, false);
}

function canarySpec(root: string, claimId: string, value: unknown): CanarySpec {
  const found = checkedTable(value, claimId, "canary", CANARY_FIELDS);
  if ("rule" in found) {
    text(found.rule, claimId, "canary rule");
  }
  const command = argv(found.command, claimId, "canary command");
  if (!command.some((part) => part.includes("{fixture}"))) {
    throw fail(`${claimId}: canary command must use {fixture}`);
  }
  const [passing, violating] = fixtures(root, claimId, found);
  const expect = text(found.expect, claimId, "canary expect");
  return { command, passing, violating, expect, timeout: timeout(claimId, found) };
}

function fixtures(root: string, claimId: string, found: Table): [string, string] {
  const problems: string[] = [];
  const passing = guard(problems, () => repoPath(root, found.passing, claimId, true));
  const violating = guard(problems, () => repoPath(root, found.violating, claimId, true));
  if (passing === undefined || violating === undefined) {
    throw fail(problems.join("; "));
  }
  return [passing, violating];
}

function timeout(claimId: string, found: Table): number {
  if (!("timeout_seconds" in found)) {
    return 60;
  }
  const value = found.timeout_seconds;
  if (!isInteger(value) || value < 1n || value > 120n) {
    throw fail(`${claimId}: invalid canary timeout`);
  }
  return Number(value);
}

function runCanary(root: string, claimId: string, spec: CanarySpec, fixture: string, pass: boolean): void {
  const command = spec.command.map((part) => part.replaceAll("{fixture}", fixture));
  const outcome = run(command, root, claimId, spec.timeout);
  if (pass && outcome.code !== 0) {
    throw fail(`${claimId}: compliant canary failed`);
  }
  if (!pass && outcome.code === 0) {
    throw fail(`${claimId}: violating canary passed`);
  }
  if (!pass && !(outcome.stdout + outcome.stderr).includes(spec.expect)) {
    throw fail(`${claimId}: expected diagnostic missing: ${spec.expect}`);
  }
}
