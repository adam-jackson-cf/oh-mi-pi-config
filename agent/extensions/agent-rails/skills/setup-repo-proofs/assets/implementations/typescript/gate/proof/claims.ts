import { canary } from "./canary.ts";
import { hasRef } from "./commands.ts";
import type { Context, Table } from "./values.ts";
import { anyMatch, argv, checkedTable, fail, guard, isTable, isText, repoPath, text, textList } from "./values.ts";

export type Claim = {
  id: string;
  rules: string[];
  isHost: boolean;
  host: Table;
  points: Table[];
  canary: unknown[];
  broken: boolean;
};

const POINT_KINDS = new Set(["hook", "ci", "later"]);
const HOST_FIELDS = ["id", "rules", "host"];
const CONTROL_FIELDS = ["id", "rules", "control", "enforced_by", "canary"];

export function claims(context: Context, proofs: Table, errors: string[]): Claim[] {
  const items = proofs.claim;
  if (!Array.isArray(items) || items.length === 0) {
    errors.push("no claims");
    return [];
  }
  const seen = new Set<string>();
  const parsed: Claim[] = [];
  items.forEach((item: unknown, index: number) => {
    const named = isTable(item) ? item.id : undefined;
    const owner = isText(named) ? named : `claim[${index}]`;
    const found = guard(errors, () => claim(context, item, owner, seen));
    if (found !== undefined) {
      parsed.push(found[0]);
      errors.push(...found[1]);
    }
  });
  return parsed;
}

function claim(context: Context, value: unknown, owner: string, seen: Set<string>): [Claim, string[]] {
  const isHost = isTable(value) && "host" in value;
  const found = checkedTable(value, owner, "claim", isHost ? HOST_FIELDS : CONTROL_FIELDS);
  const id = text(found.id, owner, "claim id");
  if (seen.has(id)) {
    throw fail(`${id}: duplicate claim id`);
  }
  seen.add(id);
  const rules = textList(found.rules);
  if (rules === undefined) {
    throw fail(`${id}: rules must be a nonempty list of rule IDs or patterns`);
  }
  const entry: Claim = { id, rules, isHost, host: {}, points: [], canary: [], broken: false };
  if (isHost) {
    entry.host = hostShape(found.host, id);
    return [entry, []];
  }
  const problems = claimParts(context, found, entry);
  entry.broken = problems.length > 0;
  return [entry, problems];
}

function hostShape(value: unknown, claimId: string): Table {
  const host = checkedTable(value, claimId, "host", ["command", "expect"]);
  argv(host.command, claimId, "host command");
  if (textList(host.expect) === undefined) {
    throw fail(`${claimId}: host expect must be a nonempty list`);
  }
  return host;
}

function claimParts(context: Context, found: Table, entry: Claim): string[] {
  const problems: string[] = [];
  const controls = found.control;
  if (!Array.isArray(controls) || controls.length === 0) {
    problems.push(`${entry.id}: no control paths`);
  }
  for (const control of Array.isArray(controls) ? controls : []) {
    guard(problems, () => repoPath(context.root, control, entry.id, true));
  }
  entry.points = guard(problems, () => points(context.root, entry.id, found.enforced_by)) ?? [];
  const canaries = found.canary;
  if (!Array.isArray(canaries) || canaries.length === 0) {
    problems.push(`${entry.id}: canary must be one or more [[claim.canary]] tables`);
  }
  entry.canary = Array.isArray(canaries) ? canaries : [];
  for (const item of entry.canary) {
    guard(problems, () => canary(context, entry.id, item));
    problems.push(...canaryRule(entry, item));
  }
  return problems;
}

function canaryRule(entry: Claim, item: unknown): string[] {
  const named = isTable(item) ? item.rule : undefined;
  if (typeof named !== "string" || named === "" || anyMatch(named, entry.rules)) {
    return [];
  }
  return [`${entry.id}: canary rule not in claim rules: ${named}`];
}

function points(root: string, claimId: string, value: unknown): Table[] {
  if (!Array.isArray(value) || value.length === 0) {
    throw fail(`${claimId}: no enforcement point`);
  }
  return value.map((item: unknown) => point(root, claimId, item));
}

function point(root: string, claimId: string, item: unknown): Table {
  const found = checkedTable(item, claimId, "enforced_by", ["point", "file", "ref", "status"]);
  if (typeof found.point !== "string" || !POINT_KINDS.has(found.point)) {
    throw fail(`${claimId}: enforcement point must be hook, ci or later`);
  }
  if (found.point === "ci") {
    text(found.status, claimId, "ci status");
  } else if ("status" in found) {
    throw fail(`${claimId}: only a ci point names a status`);
  }
  hasRef(root, found.file, found.ref, claimId);
  return found;
}
