import type { Claim } from "./claims.ts";
import type { Exclusion } from "./exclusions.ts";
import type { Table } from "./values.ts";
import { fail, isTable, matches } from "./values.ts";

type Owner = {
  pattern: string;
  claim?: Claim;
  exclusion?: Exclusion;
};

const EVIDENCE_POINTS: Record<string, string> = { local_ci: "ci", git_hook: "hook", later_job: "later" };
const EVIDENCE_KINDS = new Set([...Object.keys(EVIDENCE_POINTS), "host_query"]);

function rows(catalog: Table): Map<string, Table> {
  const items = catalog.rules;
  if (catalog.schema_version !== 1 || !Array.isArray(items)) {
    throw fail("invalid catalog schema");
  }
  const found = new Map<string, Table>();
  for (const row of items) {
    if (!isTable(row) || typeof row.id !== "string") {
      throw fail("invalid catalog rule");
    }
    if (found.has(row.id)) {
      throw fail(`duplicate catalog rule: ${row.id}`);
    }
    if (typeof row.evidence_kind !== "string" || !EVIDENCE_KINDS.has(row.evidence_kind)) {
      throw fail(`${row.id}: unknown evidence kind`);
    }
    found.set(row.id, row);
  }
  if (found.size === 0) {
    throw fail("empty catalog rule set");
  }
  return found;
}

export function coverage(catalog: Table, claims: Claim[], exclusions: Exclusion[]): string[] {
  const byId = rows(catalog);
  const owners: Owner[] = [
    ...claims.flatMap((claim) => claim.rules.map((pattern) => ({ pattern, claim }))),
    ...exclusions.map((exclusion) => ({ pattern: exclusion.rule, exclusion })),
  ];
  const ids = [...byId.keys()].sort();
  const patterns = [...new Set(owners.map((owner) => owner.pattern))].sort();
  const errors = patterns
    .filter((pattern) => !ids.some((id) => matches(id, pattern)))
    .map((pattern) => `unknown rule pattern: ${pattern}`);
  for (const id of ids) {
    errors.push(...covered(id, byId.get(id) ?? {}, owners));
  }
  return errors;
}

function covered(id: string, row: Table, owners: Owner[]): string[] {
  const found = owners.filter((owner) => matches(id, owner.pattern));
  if (found.length === 0) {
    return [`missing rule: ${id}`];
  }
  if (found.length > 1) {
    return [`rule covered more than once: ${id}`];
  }
  const match = found[0];
  if (match.claim?.broken) {
    return [];
  }
  const problem = fit(id, row, match);
  return [...(problem === undefined ? [] : [problem]), ...ruleCanary(id, row, match)];
}

function ruleCanary(id: string, row: Table, match: Owner): string[] {
  const claim = match.claim;
  if (claim === undefined || claim.isHost || row.kind !== "bespoke") {
    return [];
  }
  if (claim.canary.some((item) => isTable(item) && item.rule === id)) {
    return [];
  }
  return [`${id}: claim ${claim.id} has no canary for this rule`];
}

function fit(id: string, row: Table, match: Owner): string | undefined {
  const claim = match.claim;
  if (claim === undefined) {
    return row.applicability === "conditional" ? undefined : `${id}: always-applicable rule cannot be excluded`;
  }
  const kind = String(row.evidence_kind);
  if (kind === "host_query") {
    return claim.isHost ? undefined : `${id}: claim ${claim.id} lacks a host query`;
  }
  const point = EVIDENCE_POINTS[kind];
  if (claim.points.some((item) => item.point === point)) {
    return undefined;
  }
  return `${id}: claim ${claim.id} lacks a ${point} enforcement point`;
}
