import { lstatSync, readFileSync } from "node:fs";
import path from "node:path";
import { parse } from "smol-toml";
import ts from "typescript";
import { lineOf, parseSource } from "./syntax.ts";

export const FLOOR_RULE = "TEST.coverage-floor";
export const PROOFS = "proofs.toml";

export type Reader = (relpath: string) => string | undefined;

export type Floor = {
  readonly file: string;
  readonly line: number;
  readonly setting: string;
  readonly value: number | null;
};

export type Exclusion = {
  readonly file: string;
  readonly key: string;
  readonly line: number;
  readonly items: readonly string[];
};

export type Exception = {
  readonly rule: string;
  readonly check: string | undefined;
  readonly path: string;
  readonly expires: string;
};

export type Coverage = {
  readonly floors: readonly Floor[];
  readonly declared: readonly Floor[];
  readonly misplaced: readonly Floor[];
  readonly exclusions: readonly Exclusion[];
  readonly exceptions: readonly Exception[];
  readonly opaque: readonly Opaque[];
  readonly unreadable: readonly string[];
};

export type Role = "floor" | "exclusion";

// A config object whose floor or exclusion a later spread, computed name or same-named member may override.
export type Opaque = {
  readonly file: string;
  readonly key: string;
  readonly line: number;
  readonly text: string;
  readonly role: Role;
};

type Found = {
  readonly floors: readonly Floor[];
  readonly exclusions: readonly Exclusion[];
  readonly misplaced: readonly Floor[];
  readonly opaque: readonly Opaque[];
};

type Root = {
  readonly sf: ts.SourceFile;
  readonly object: ts.ObjectLiteralExpression;
};

type Scanner = (file: string, sf: ts.SourceFile, root: ts.ObjectLiteralExpression) => Found;

type Candidate = {
  readonly file: string;
  readonly json: boolean;
  readonly scan: Scanner;
};

type Spec = {
  readonly floor: readonly string[];
  readonly gate?: string;
  readonly exclusions: readonly string[];
};

class Unreadable extends Error {}

const none: Found = { floors: [], exclusions: [], misplaced: [], opaque: [] };
const EXCEPTION_ERROR = `${PROOFS}: each [[exception]] needs string rule, path and expires (YYYY-MM-DD) fields and an optional string check`;
const TOML_HEADER = /^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*$/;

const vitestSpec: Spec = { floor: ["thresholds", "lines"], exclusions: ["include", "exclude"] };
const jestSpec: Spec = {
  floor: ["coverageThreshold", "global", "lines"],
  exclusions: ["collectCoverageFrom", "coveragePathIgnorePatterns"],
};
const c8Spec: Spec = { floor: ["lines"], gate: "check-coverage", exclusions: ["include", "exclude", "all"] };

const vitestScan: Scanner = (file, sf, root) => {
  const nested = sectionFound(file, sf, root, ["test", "coverage"], vitestSpec);
  const top = sectionFound(file, sf, root, ["coverage"], vitestSpec);
  return {
    floors: nested.floors,
    exclusions: nested.exclusions,
    misplaced: top.floors,
    opaque: nested.opaque,
  };
};

const jestScan: Scanner = (file, sf, root) => sectionFound(file, sf, root, [], jestSpec);

const c8Scan: Scanner = (file, sf, root) => sectionFound(file, sf, root, [], c8Spec);

const packageScan: Scanner = (file, sf, root) => {
  const jest = sectionFound(file, sf, root, ["jest"], jestSpec);
  const c8 = sectionFound(file, sf, root, ["c8"], c8Spec);
  return {
    floors: [...jest.floors, ...c8.floors],
    exclusions: [...jest.exclusions, ...c8.exclusions],
    misplaced: [],
    opaque: [...jest.opaque, ...c8.opaque],
  };
};

const candidates: readonly Candidate[] = [
  ...["ts", "mts", "cts", "js", "mjs", "cjs"].flatMap((ext) => [
    { file: `vitest.config.${ext}`, json: false, scan: vitestScan },
    { file: `vite.config.${ext}`, json: false, scan: vitestScan },
  ]),
  ...["js", "ts", "mjs", "cjs"].map((ext) => ({
    file: `jest.config.${ext}`,
    json: false,
    scan: jestScan,
  })),
  { file: "jest.config.json", json: true, scan: jestScan },
  { file: ".c8rc", json: true, scan: c8Scan },
  { file: ".c8rc.json", json: true, scan: c8Scan },
  { file: "package.json", json: true, scan: packageScan },
];

export function diskReader(root: string): Reader {
  return (relpath) => {
    const absolute = path.join(root, relpath);
    try {
      return lstatSync(absolute).isFile() ? readFileSync(absolute, "utf8") : undefined;
    } catch (error) {
      if (error instanceof Error && "code" in error && (error.code === "ENOENT" || error.code === "ENOTDIR")) {
        return undefined;
      }
      throw error;
    }
  };
}

export function readCoverage(read: Reader): Coverage {
  const floors: Floor[] = [];
  const exclusions: Exclusion[] = [];
  const misplaced: Floor[] = [];
  const opaque: Opaque[] = [];
  const unreadable: string[] = [];
  for (const candidate of candidates) {
    const text = read(candidate.file);
    if (text === undefined) {
      continue;
    }
    const found = scanCandidate(candidate, text);
    if (found === undefined) {
      unreadable.push(candidate.file);
      continue;
    }
    floors.push(...found.floors);
    exclusions.push(...found.exclusions);
    misplaced.push(...found.misplaced);
    opaque.push(...found.opaque);
  }
  const proofs = read(PROOFS);
  const declared = proofs === undefined ? { floors: [], exceptions: [] } : proofsFrom(proofs);
  const bySlot = new Map(opaque.map((record) => [slotOf(record), record] as const));
  return {
    floors,
    declared: declared.floors,
    exclusions,
    exceptions: declared.exceptions,
    misplaced,
    opaque: [...bySlot.values()],
    unreadable,
  };
}

export function excepted(coverage: Coverage, rule: string, check: string, file: string, today: string): boolean {
  return coverage.exceptions.some(
    (item) =>
      item.rule === rule &&
      (item.check === undefined || item.check === check) &&
      item.expires >= today &&
      globMatches(item.path, file),
  );
}

export function slotOf(record: Opaque): string {
  return `${record.file}\n${record.key}\n${record.role}`;
}

export function objectLabel(key: string): string {
  return key === "" ? "the config object" : key;
}

function scanCandidate(candidate: Candidate, text: string): Found | undefined {
  try {
    const root = rootOf(candidate, text);
    return root === undefined ? undefined : candidate.scan(candidate.file, root.sf, root.object);
  } catch (error) {
    if (error instanceof Unreadable) {
      return undefined;
    }
    throw error;
  }
}

function rootOf(candidate: Candidate, text: string): Root | undefined {
  if (candidate.json) {
    if (!isJson(text)) {
      return undefined;
    }
    const sf = ts.parseJsonText(candidate.file, text);
    const statement = sf.statements[0];
    const object =
      statement !== undefined && ts.isExpressionStatement(statement) ? objectOf(statement.expression) : undefined;
    return object === undefined ? undefined : { sf, object };
  }
  const sf = parseSource(candidate.file, text);
  const object = objectOf(moduleRoot(sf));
  return object === undefined ? undefined : { sf, object };
}

function isJson(text: string): boolean {
  try {
    JSON.parse(text);
    return true;
  } catch {
    return false;
  }
}

function moduleRoot(sf: ts.SourceFile): ts.Expression | undefined {
  for (const statement of sf.statements) {
    if (ts.isExportAssignment(statement) && !statement.isExportEquals) {
      return statement.expression;
    }
    if (
      ts.isExpressionStatement(statement) &&
      ts.isBinaryExpression(statement.expression) &&
      statement.expression.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      ts.isPropertyAccessExpression(statement.expression.left) &&
      ts.isIdentifier(statement.expression.left.expression) &&
      statement.expression.left.expression.text === "module" &&
      statement.expression.left.name.text === "exports"
    ) {
      return statement.expression.right;
    }
  }
  return undefined;
}

function unwrap(expression: ts.Expression): ts.Expression {
  if (ts.isParenthesizedExpression(expression) || ts.isAsExpression(expression) || ts.isSatisfiesExpression(expression)) {
    return unwrap(expression.expression);
  }
  if (
    ts.isCallExpression(expression) &&
    ts.isIdentifier(expression.expression) &&
    expression.expression.text === "defineConfig" &&
    expression.arguments.length > 0
  ) {
    return unwrap(expression.arguments[0]);
  }
  return expression;
}

function objectOf(expression: ts.Expression | undefined): ts.ObjectLiteralExpression | undefined {
  if (expression === undefined) {
    return undefined;
  }
  const value = unwrap(expression);
  return ts.isObjectLiteralExpression(value) ? value : undefined;
}

function expectObject(expression: ts.Expression): ts.ObjectLiteralExpression {
  const object = objectOf(expression);
  if (object === undefined) {
    throw new Unreadable("not an object literal");
  }
  return object;
}

function propertyNode(object: ts.ObjectLiteralExpression, name: string): ts.PropertyAssignment | undefined {
  return object.properties.findLast(
    (property): property is ts.PropertyAssignment =>
      ts.isPropertyAssignment(property) &&
      (ts.isIdentifier(property.name) || ts.isStringLiteral(property.name)) &&
      property.name.text === name,
  );
}

function valueAt(object: ts.ObjectLiteralExpression, names: readonly string[]): ts.Expression | undefined {
  const [name, ...rest] = names;
  const property = propertyNode(object, name);
  if (property === undefined) {
    return undefined;
  }
  const value = unwrap(property.initializer);
  return rest.length === 0 ? value : valueAt(expectObject(value), rest);
}

function sectionFound(
  file: string,
  sf: ts.SourceFile,
  root: ts.ObjectLiteralExpression,
  section: readonly string[],
  spec: Spec,
): Found {
  const value = section.length === 0 ? root : valueAt(root, section);
  if (value === undefined) {
    return none;
  }
  const object = expectObject(value);
  const label = section.join(".");
  const prefix = label === "" ? "" : `${label}.`;
  const gated = spec.gate === undefined || isGateOpen(object, spec.gate);
  const floor = gated ? valueAt(object, spec.floor) : undefined;
  return {
    floors:
      floor === undefined
        ? []
        : [
            {
              file,
              line: lineOf(sf, floor),
              setting: `${prefix}${spec.floor.join(".")}`,
              value: ts.isNumericLiteral(floor) ? Number(floor.text) : null,
            },
          ],
    exclusions: spec.exclusions.flatMap((name) => exclusionOf(file, sf, `${prefix}${name}`, object, name)),
    misplaced: [],
    opaque: [
      ...(spec.gate === undefined ? [] : opaqueAlong(file, sf, root, [...section, spec.gate], "floor")),
      ...(gated ? opaqueAlong(file, sf, root, [...section, ...spec.floor], "floor") : []),
      ...spec.exclusions.flatMap((name) => opaqueAlong(file, sf, root, [...section, name], "exclusion")),
    ],
  };
}

function isGateOpen(object: ts.ObjectLiteralExpression, gate: string): boolean {
  const check = valueAt(object, [gate]);
  return check !== undefined && check.kind !== ts.SyntaxKind.FalseKeyword;
}

// A later spread, computed name or same-named member can override a literal `key`.
function overridden(object: ts.ObjectLiteralExpression, key: string): boolean {
  const literal = propertyNode(object, key);
  const last = object.properties.findLast(
    (member) =>
      ts.isSpreadAssignment(member) ||
      ts.isComputedPropertyName(member.name) ||
      ((ts.isIdentifier(member.name) || ts.isStringLiteral(member.name) || ts.isNumericLiteral(member.name)) &&
        member.name.text === key),
  );
  return literal !== undefined && last !== undefined && last !== literal;
}

// Records each object from `root` down the path `names` whose member `name` a later member may override.
function opaqueAlong(
  file: string,
  sf: ts.SourceFile,
  root: ts.ObjectLiteralExpression,
  names: readonly string[],
  role: Role,
): Opaque[] {
  const records: Opaque[] = [];
  let object = root;
  let label = "";
  for (const [index, name] of names.entries()) {
    if (overridden(object, name)) {
      records.push({ file, key: label, line: lineOf(sf, object), text: object.getText(sf), role });
    }
    const property = propertyNode(object, name);
    if (property === undefined || index === names.length - 1) {
      break;
    }
    object = expectObject(property.initializer);
    label = label === "" ? name : `${label}.${name}`;
  }
  return records;
}

function exclusionOf(
  file: string,
  sf: ts.SourceFile,
  key: string,
  object: ts.ObjectLiteralExpression,
  name: string,
): Exclusion[] {
  const property = propertyNode(object, name);
  if (property === undefined) {
    return [];
  }
  const items = itemsOf(sf, property.initializer);
  return items.length === 0 ? [] : [{ file, key, line: lineOf(sf, property), items }];
}

function itemsOf(sf: ts.SourceFile, expression: ts.Expression): string[] {
  const value = unwrap(expression);
  if (value.kind === ts.SyntaxKind.FalseKeyword) {
    return [];
  }
  const items = ts.isArrayLiteralExpression(value)
    ? value.elements.map((element) => itemText(sf, element))
    : [itemText(sf, value)];
  return items.sort();
}

function itemText(sf: ts.SourceFile, node: ts.Expression): string {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    return node.text.trim().replace(/^\.\//, "");
  }
  return node.getText(sf);
}

function proofsFrom(text: string): { readonly floors: readonly Floor[]; readonly exceptions: readonly Exception[] } {
  const parsed = parse(text);
  if (parsed.coverage !== undefined && recordOf(parsed.coverage) === undefined) {
    throw new RangeError(`${PROOFS}: coverage must be a table`);
  }
  if (parsed.exception !== undefined && !Array.isArray(parsed.exception)) {
    throw new RangeError(`${PROOFS}: exception must be an array of tables`);
  }
  const floor = recordOf(parsed.coverage)?.floor;
  return {
    floors:
      floor === undefined
        ? []
        : [
            {
              file: PROOFS,
              line: tomlLine(text, "coverage", "floor"),
              setting: "coverage.floor",
              value: typeof floor === "number" ? floor : null,
            },
          ],
    exceptions: (parsed.exception ?? []).map(exceptionOf),
  };
}

function exceptionOf(value: unknown): Exception {
  const entry = recordOf(value);
  if (
    entry === undefined ||
    typeof entry.rule !== "string" ||
    typeof entry.path !== "string" ||
    typeof entry.expires !== "string" ||
    !isDate(entry.expires) ||
    (entry.check !== undefined && typeof entry.check !== "string")
  ) {
    throw new RangeError(EXCEPTION_ERROR);
  }
  return {
    rule: entry.rule,
    check: typeof entry.check === "string" ? entry.check : undefined,
    path: entry.path,
    expires: entry.expires,
  };
}

function isDate(value: string): boolean {
  const time = Date.parse(`${value}T00:00:00Z`);
  return (
    /^\d{4}-\d{2}-\d{2}$/.test(value) &&
    !Number.isNaN(time) &&
    new Date(time).toISOString().slice(0, 10) === value
  );
}

function recordOf(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;
}

function tomlLine(text: string, section: string, key: string): number {
  const pattern = new RegExp(`^\\s*${key}\\s*=`);
  let current = "";
  for (const [index, line] of text.split("\n").entries()) {
    const header = TOML_HEADER.exec(line);
    if (header !== null) {
      current = header[1];
    } else if (current === section && pattern.test(line)) {
      return index + 1;
    }
  }
  return 1;
}

function globMatches(pattern: string, relpath: string): boolean {
  return new RegExp(`^${globSource(pattern)}$`, "s").test(relpath);
}

function globSource(pattern: string): string {
  let source = "";
  for (let index = 0; index < pattern.length; index += 1) {
    const char = pattern.charAt(index);
    if (char === "*") {
      source += ".*";
    } else if (char === "?") {
      source += ".";
    } else if (char === "[" && classEnd(pattern, index) !== -1) {
      const close = classEnd(pattern, index);
      source += classSource(pattern.slice(index + 1, close));
      index = close;
    } else {
      source += char.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }
  }
  return source;
}

function classEnd(pattern: string, start: number): number {
  let index = start + 1;
  if (pattern.charAt(index) === "!") {
    index += 1;
  }
  if (pattern.charAt(index) === "]") {
    index += 1;
  }
  return pattern.indexOf("]", index);
}

function classSource(body: string): string {
  const negate = body.startsWith("!");
  const members = (negate ? body.slice(1) : body).replace(/[\\[\]^]/g, "\\$&");
  return `[${negate ? "^" : ""}${members}]`;
}
