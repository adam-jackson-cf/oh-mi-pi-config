import type { Table } from "./values.ts";
import { isInteger, isTable, isText, textList } from "./values.ts";

const CONFIG_TABLES = [
  "structure",
  "layout",
  "test_budget",
  "python_quality",
  "surface",
  "identity_artefacts",
  "golden",
  "dependency_audit",
  "coverage",
];
const TOP_LEVEL = new Set(["schema", "scope", "hooks", "claim", "not_applicable", "exception", ...CONFIG_TABLES]);
const SCOPE_MODES = new Set(["whole", "changed", "paths"]);
const SCOPE_FIELDS = new Set(["mode", "base_ref", "paths", "claims"]);
const AUDIT_SHAPE = "invalid dependency_audit: excluded must be an array of {path, origin} tables";

export function shape(proofs: Table): string[] {
  const keys = Object.keys(proofs);
  const errors = keys
    .filter((key) => !TOP_LEVEL.has(key))
    .sort()
    .map((key) => `unknown top-level key: ${key}`);
  if (!isInteger(proofs.schema) || proofs.schema !== 1n) {
    errors.push("schema must be 1");
  }
  const notTables = CONFIG_TABLES.filter((key) => keys.includes(key) && !isTable(proofs[key])).sort();
  errors.push(...notTables.map((key) => `${key} must be a table`));
  return [...errors, ...scope(proofs), ...dependencyAudit(proofs)];
}

function relativePaths(value: unknown): boolean {
  if (!Array.isArray(value) || value.length === 0) {
    return false;
  }
  return value.every(
    (item) => typeof item === "string" && item !== "" && !item.startsWith("/") && !item.split("/").includes(".."),
  );
}

function scope(proofs: Table): string[] {
  const found = proofs.scope;
  if (!isTable(found) || typeof found.mode !== "string" || !SCOPE_MODES.has(found.mode)) {
    return ["invalid scope: mode must be whole, changed or paths"];
  }
  const unknown = Object.keys(found)
    .filter((key) => !SCOPE_FIELDS.has(key))
    .sort();
  if (unknown.length > 0) {
    return [`invalid scope: unknown scope field: ${unknown.join(", ")}`];
  }
  if (found.mode === "changed" && !isText(found.base_ref)) {
    return ["invalid scope: changed mode needs base_ref"];
  }
  if (found.mode === "paths" && !relativePaths(found.paths)) {
    return ["invalid scope: paths mode needs repo-relative paths without '..'"];
  }
  return scopeClaims(found.mode, found, proofs.claim);
}

function scopeClaims(mode: string, found: Table, claims: unknown): string[] {
  if (mode === "whole") {
    return "claims" in found ? ["invalid scope: whole mode takes no claims"] : [];
  }
  const named = textList(found.claims);
  if (named === undefined) {
    return [`invalid scope: ${mode} mode needs claims`];
  }
  const entries = Array.isArray(claims) ? claims : [];
  const known = new Set(entries.filter(isTable).map((entry) => entry.id));
  return named.filter((item) => !known.has(item)).map((item) => `invalid scope: claims names unknown claim: ${item}`);
}

function exactPath(value: string): boolean {
  return value !== "" && !value.startsWith("/") && !/[*?[]/.test(value) && !value.split("/").includes("..");
}

function auditEntry(entry: unknown): entry is { path: string; origin: string } {
  if (!isTable(entry)) {
    return false;
  }
  const keys = Object.keys(entry).sort();
  return keys.join(",") === "origin,path" && typeof entry.path === "string" && isText(entry.origin);
}

function dependencyAudit(proofs: Table): string[] {
  const audit = proofs.dependency_audit;
  if (!isTable(audit)) {
    return [];
  }
  const excluded = audit.excluded;
  if (Object.keys(audit).join(",") !== "excluded" || !Array.isArray(excluded) || !excluded.every(auditEntry)) {
    return [AUDIT_SHAPE];
  }
  return excluded
    .filter((entry) => !exactPath(entry.path))
    .map((entry) => `invalid dependency_audit: excluded path must be an exact repo-relative path: ${entry.path}`);
}
