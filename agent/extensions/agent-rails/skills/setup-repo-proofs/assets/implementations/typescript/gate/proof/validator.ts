import { readFileSync } from "node:fs";
import path from "node:path";
import { parse, TomlError } from "smol-toml";
import { checkHost, hooks } from "./checks.ts";
import type { Claim } from "./claims.ts";
import { claims } from "./claims.ts";
import { coverage } from "./coverage.ts";
import type { Exclusion } from "./exclusions.ts";
import { exceptions, exclusions } from "./exclusions.ts";
import { shape } from "./shape.ts";
import type { Context, Table } from "./values.ts";
import { CoverageError, anyMatch, fail, guard, isDirectory, isTable, realPath } from "./values.ts";

const USAGE = `Usage: node proof/validator.ts --root <repo> [--proofs <file>] [--catalog <catalogue.json>] [--structure-only] [--live-host-query]

Reads proofs.toml (default <root>/proofs.toml) and the repo files it names. Exit 0 prints proofs PASS,
PASS_WITH_APPROVED_EXCLUSIONS or STRUCTURE_ONLY; exit 1 prints every error as "proofs FAIL: <error>";
exit 2: the root is missing or the arguments are invalid.
`;
const SELF_CHECK = "GATE.self-check";
const VALUE_FLAGS = new Set(["--root", "--proofs", "--catalog"]);
const SWITCHES = new Set(["--structure-only", "--live-host-query"]);

type Options = {
  root: string;
  proofs?: string;
  catalog?: string;
  structureOnly: boolean;
  live: boolean;
};

type Outcome = {
  errors: string[];
  unqueried: string[];
};

function parseArguments(args: string[]): Options | undefined {
  const values = new Map<string, string>();
  const switches = new Set<string>();
  for (let index = 0; index < args.length; index += 1) {
    const [name, inline] = splitFlag(args[index]);
    if (SWITCHES.has(name) && inline === undefined) {
      switches.add(name);
      continue;
    }
    const value = inline ?? args[index + 1];
    if (!VALUE_FLAGS.has(name) || value === undefined || (inline === undefined && value.startsWith("--"))) {
      return undefined;
    }
    index += inline === undefined ? 1 : 0;
    values.set(name, value);
  }
  return options(values, switches);
}

function splitFlag(arg: string): [string, string | undefined] {
  const equals = arg.indexOf("=");
  return arg.startsWith("--") && equals > 0 ? [arg.slice(0, equals), arg.slice(equals + 1)] : [arg, undefined];
}

function options(values: Map<string, string>, switches: Set<string>): Options | undefined {
  const root = values.get("--root");
  if (root === undefined || root === "") {
    return undefined;
  }
  return {
    root,
    proofs: values.get("--proofs"),
    catalog: values.get("--catalog"),
    structureOnly: switches.has("--structure-only"),
    live: switches.has("--live-host-query"),
  };
}

function parserMessage(error: unknown): string {
  if (error instanceof TomlError) {
    return `${error.message.split("\n")[0]} (at line ${error.line}, column ${error.column})`;
  }
  return error instanceof Error ? error.message : String(error);
}

function loadProofs(file: string): Table {
  try {
    const source = new TextDecoder("utf-8", { fatal: true }).decode(readFileSync(file));
    return parse(source, { integersAsBigInt: true });
  } catch (error) {
    throw fail(`cannot read proofs file: ${path.basename(file)}: ${parserMessage(error)}`);
  }
}

function loadCatalog(file: string): Table {
  let data: unknown;
  try {
    data = JSON.parse(readFileSync(file, "utf8"));
  } catch {
    throw fail(`cannot read catalog: ${path.basename(file)}`);
  }
  if (!isTable(data)) {
    throw fail(`expected JSON object: ${path.basename(file)}`);
  }
  return data;
}

function enforcement(context: Context, proofs: Table, parsed: Claim[], errors: string[]): string[] {
  const points = parsed.flatMap((entry) => entry.points);
  if (points.some((point) => point.point === "hook")) {
    guard(errors, () => hooks(context, proofs));
  }
  const statuses = [...new Set(points.filter((point) => point.point === "ci").map((point) => String(point.status)))];
  const selfChecked = parsed.some(
    (entry) => anyMatch(SELF_CHECK, entry.rules) && entry.points.some((point) => point.point === "ci"),
  );
  if (statuses.length > 0 && !selfChecked) {
    errors.push(`validator: no claim with a ci point covers ${SELF_CHECK}`);
  }
  return statuses.sort();
}

function validate(context: Context, proofs: Table, catalog: Table | undefined): Outcome {
  const errors = shape(proofs);
  const parsed = claims(context, proofs, errors);
  const hosts = parsed.filter((entry) => entry.isHost);
  const statuses = enforcement(context, proofs, parsed, errors);
  for (const entry of hosts) {
    guard(errors, () => checkHost(context, entry, statuses));
  }
  const excluded = exclusions(context, proofs, errors);
  if ("exception" in proofs) {
    guard(errors, () => exceptions(proofs.exception));
  }
  if (catalog !== undefined) {
    errors.push(...(guard(errors, () => coverage(catalog, parsed, excluded)) ?? []));
  }
  return { errors: errors.sort(), unqueried: context.live ? [] : unqueried(hosts, excluded) };
}

function unqueried(hosts: Claim[], excluded: Exclusion[]): string[] {
  const exclusionNames = excluded.filter((entry) => entry.host).map((entry) => `not_applicable:${entry.rule}`);
  return [...hosts.map((entry) => entry.id), ...exclusionNames];
}

function report(proofs: Table, unqueriedIds: string[], structureOnly: boolean): void {
  if (unqueriedIds.length > 0) {
    process.stdout.write(`proofs HOST_NOT_QUERIED: ${unqueriedIds.join(", ")}\n`);
  }
  const excluded = Array.isArray(proofs.not_applicable) ? proofs.not_applicable.length : 0;
  const claimCount = Array.isArray(proofs.claim) ? proofs.claim.length : 0;
  const result = structureOnly ? "STRUCTURE_ONLY" : excluded > 0 ? "PASS_WITH_APPROVED_EXCLUSIONS" : "PASS";
  process.stdout.write(`proofs ${result}: ${claimCount} claims, ${excluded} exclusions\n`);
}

function check(context: Context, opts: Options): [Table, Outcome] {
  const proofs = loadProofs(opts.proofs ?? path.join(context.root, "proofs.toml"));
  const catalog = opts.catalog === undefined ? undefined : loadCatalog(opts.catalog);
  return [proofs, validate(context, proofs, catalog)];
}

function main(args: string[]): number {
  const opts = parseArguments(args);
  if (opts === undefined) {
    process.stderr.write(USAGE);
    return 2;
  }
  const root = realPath(path.resolve(opts.root));
  if (root === undefined || !isDirectory(root)) {
    process.stderr.write("proofs FAIL: target root is missing\n");
    return 2;
  }
  const context: Context = { root, run: !opts.structureOnly, live: opts.live };
  let found: [Table, Outcome];
  try {
    found = check(context, opts);
  } catch (error) {
    if (!(error instanceof CoverageError)) {
      throw error;
    }
    process.stderr.write(`proofs FAIL: ${error.message}\n`);
    return 1;
  }
  const [proofs, outcome] = found;
  if (outcome.errors.length > 0) {
    process.stderr.write(outcome.errors.map((error) => `proofs FAIL: ${error}\n`).join(""));
    return 1;
  }
  report(proofs, outcome.unqueried, opts.structureOnly);
  return 0;
}

process.exitCode = main(process.argv.slice(2));
