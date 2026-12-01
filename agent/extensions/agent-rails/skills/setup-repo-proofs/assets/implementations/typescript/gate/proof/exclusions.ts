import { contains, run } from "./commands.ts";
import type { Context, Table } from "./values.ts";
import { argv, checkedTable, fail, guard, isTable, matches, text } from "./values.ts";

export type Exclusion = {
  rule: string;
  host: boolean;
};

const EXCLUSION_FIELDS = ["rule", "reason", "approved_by", "evidence"];
const EXCEPTION_FIELDS = ["rule", "path", "reason", "approved_by", "expires", "check"];

export function exclusions(context: Context, proofs: Table, errors: string[]): Exclusion[] {
  if (!("not_applicable" in proofs)) {
    return [];
  }
  const entries = proofs.not_applicable;
  if (!Array.isArray(entries)) {
    errors.push("not_applicable must be an array of tables ([[not_applicable]])");
    return [];
  }
  const found: Exclusion[] = [];
  entries.forEach((item: unknown, index: number) => {
    const entry = guard(errors, () => exclusion(context, item, index));
    if (entry !== undefined) {
      found.push(entry);
    }
  });
  return found;
}

function exclusion(context: Context, value: unknown, index: number): Exclusion {
  const entry = checkedTable(value, `not_applicable[${index}]`, "not_applicable", EXCLUSION_FIELDS);
  const owner = text(entry.rule, `not_applicable[${index}]`, "rule");
  text(entry.reason, owner, "not-applicable reason");
  text(entry.approved_by, owner, "not-applicable approval");
  const evidence = entry.evidence;
  if (isTable(evidence) && "path" in evidence) {
    checkedTable(evidence, owner, "evidence", ["path", "contains"]);
    contains(context.root, evidence.path, evidence.contains, owner, "evidence");
    return { rule: owner, host: false };
  }
  if (isTable(evidence) && "absent" in evidence) {
    absent(context, evidence, owner);
    return { rule: owner, host: false };
  }
  return { rule: owner, host: commandEvidence(context, evidence, owner) };
}

function absent(context: Context, evidence: Table, owner: string): void {
  checkedTable(evidence, owner, "evidence", ["absent"]);
  const patterns = argv(evidence.absent, owner, "evidence absent patterns");
  const command = ["git", "ls-files", "--cached", "--exclude-standard", "--", ...patterns];
  const outcome = run(command, context.root, owner, 60);
  const present = outcome.stdout.split(/\s+/).filter((item) => item !== "");
  if (outcome.code !== 0 || present.length > 0) {
    throw fail(`${owner}: construct present: ${present.slice(0, 3).join(", ")}`);
  }
}

function commandEvidence(context: Context, value: unknown, owner: string): boolean {
  const evidence = checkedTable(value, owner, "evidence", ["command", "expect", "host"]);
  const command = argv(evidence.command, owner, "evidence command");
  const expect = text(evidence.expect, owner, "evidence expect");
  const host = evidence.host ?? false;
  if (typeof host !== "boolean") {
    throw fail(`${owner}: evidence host must be true or false`);
  }
  if (context.live || !host) {
    const outcome = run(command, context.root, owner, 60);
    if (!(outcome.stdout + outcome.stderr).includes(expect)) {
      throw fail(`${owner}: evidence lacks: ${expect}`);
    }
  }
  return host;
}

export function exceptions(value: unknown): void {
  if (!Array.isArray(value)) {
    throw fail("exception must be an array of tables ([[exception]])");
  }
  value.forEach((item: unknown, index: number) => {
    const owner = `exception[${index}]`;
    const entry = checkedTable(item, owner, "exception", EXCEPTION_FIELDS);
    for (const field of ["rule", "path", "reason", "approved_by"]) {
      text(entry[field], owner, field);
    }
    if ("check" in entry) {
      text(entry.check, owner, "check");
    }
    expiry(text(entry.expires, owner, "expires"), owner);
  });
}

function validDate(expires: string): boolean {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(expires);
  if (match === null) {
    return false;
  }
  const [year, month, day] = match.slice(1).map(Number);
  const parsed = new Date(0);
  parsed.setUTCFullYear(year, month - 1, day);
  const same = parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1 && parsed.getUTCDate() === day;
  return year >= 1 && same;
}

function expiry(expires: string, owner: string): void {
  if (!validDate(expires)) {
    throw fail(`${owner}: expires must be a YYYY-MM-DD date`);
  }
  if (expires < today()) {
    throw fail(`${owner}: expired on ${expires}; fix the finding or renew it with the owner`);
  }
}

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

export function claimException(value: unknown, rule: string, file: string): boolean {
  if (!isTable(value) || value.rule !== rule || value.check !== "claim") {
    return false;
  }
  if (typeof value.path !== "string" || !matches(file, value.path)) {
    return false;
  }
  return typeof value.expires === "string" && validDate(value.expires) && value.expires >= today();
}
