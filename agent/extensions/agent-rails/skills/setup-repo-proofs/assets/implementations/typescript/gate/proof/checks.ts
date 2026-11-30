import type { Claim } from "./claims.ts";
import { originRepository, run } from "./commands.ts";
import type { Context, Table } from "./values.ts";
import { anyMatch, argv, checkedTable, fail, text, textList } from "./values.ts";

export function checkHost(context: Context, entry: Claim, statuses: string[]): void {
  const command = argv(entry.host.command, entry.id, "host command");
  const expect = textList(entry.host.expect) ?? [];
  const origin = originRepository(context.root);
  if (origin !== undefined && !command.join(" ").toLowerCase().includes(`repos/${origin}/`)) {
    throw fail(`${entry.id}: host command does not query origin ${origin}`);
  }
  if (!context.live) {
    return;
  }
  const outcome = run(command, context.root, entry.id, 60);
  if (outcome.code !== 0) {
    throw fail(`${entry.id}: host query failed`);
  }
  const missing = expect.find((item) => !outcome.stdout.includes(item));
  if (missing !== undefined) {
    throw fail(`${entry.id}: host query lacks: ${missing}`);
  }
  requiredStatuses(entry, statuses, outcome.stdout);
}

function requiredStatuses(entry: Claim, statuses: string[], output: string): void {
  if (!anyMatch("GIT.required-checks", entry.rules)) {
    return;
  }
  const missing = statuses.find((status) => !output.includes(`"${status}"`));
  if (missing !== undefined) {
    throw fail(`${entry.id}: host does not require status: ${missing}`);
  }
}

export function hooks(context: Context, proofs: Table): void {
  const found = checkedTable(proofs.hooks, "hooks", "hooks", ["check", "expect"]);
  const command = argv(found.check, "hooks", "check");
  const expect = text(found.expect, "hooks", "expect");
  if (!context.run) {
    return;
  }
  const outcome = run(command, context.root, "hooks", 60);
  if (outcome.code !== 0) {
    throw fail("hooks: installation check failed");
  }
  if (!(outcome.stdout + outcome.stderr).includes(expect)) {
    throw fail(`hooks: installation check lacks: ${expect}`);
  }
}
