import { readFileSync, realpathSync, statSync } from "node:fs";
import path from "node:path";

export type Table = Record<string, unknown>;

export type Context = {
  root: string;
  run: boolean;
  live: boolean;
};

export class CoverageError extends Error {}

export function fail(message: string): CoverageError {
  return new CoverageError(message);
}

export function guard<T>(errors: string[], check: () => T): T | undefined {
  try {
    return check();
  } catch (error) {
    if (error instanceof CoverageError) {
      errors.push(error.message);
      return undefined;
    }
    throw error;
  }
}

export function isTable(value: unknown): value is Table {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const prototype = Object.getPrototypeOf(value);
  return prototype === null || prototype === Object.prototype;
}

export function isText(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

export function isInteger(value: unknown): value is bigint {
  return typeof value === "bigint";
}

export function textList(value: unknown): string[] | undefined {
  if (!Array.isArray(value) || value.length === 0 || !value.every(isText)) {
    return undefined;
  }
  return value;
}

export function text(value: unknown, owner: string, label: string): string {
  if (!isText(value)) {
    throw fail(`${owner}: missing ${label}`);
  }
  return value;
}

export function argv(value: unknown, owner: string, label: string): string[] {
  const parts = textList(value);
  if (parts === undefined) {
    throw fail(`${owner}: ${label} must be a nonempty argv array`);
  }
  return parts;
}

export function checkedTable(value: unknown, owner: string, label: string, allowed: string[]): Table {
  if (!isTable(value)) {
    throw fail(`${owner}: missing ${label} table`);
  }
  const unknown = Object.keys(value)
    .filter((key) => !allowed.includes(key))
    .sort();
  if (unknown.length > 0) {
    throw fail(`${owner}: unknown ${label} field: ${unknown.join(", ")}`);
  }
  return value;
}

export function escapeRegex(value: string): string {
  return value.replace(/[\\^$.*+?()[\]{}|/-]/g, "\\$&");
}

function bracket(pattern: string, start: number): [string, number] {
  let end = start + 1;
  if (pattern[end] === "!") {
    end += 1;
  }
  if (pattern[end] === "]") {
    end += 1;
  }
  end = pattern.indexOf("]", end);
  if (end < 0) {
    return ["\\[", start];
  }
  const body = pattern.slice(start + 1, end).replace(/\\/g, "\\\\");
  const set = body.startsWith("!") ? `^${body.slice(1)}` : body.startsWith("^") ? `\\${body}` : body;
  return [`[${set}]`, end];
}

function translate(pattern: string): string {
  let out = "";
  for (let index = 0; index < pattern.length; index += 1) {
    const char = pattern[index];
    if (char === "*") {
      out += ".*";
    } else if (char === "?") {
      out += ".";
    } else if (char === "[") {
      const [part, end] = bracket(pattern, index);
      out += part;
      index = end;
    } else {
      out += escapeRegex(char);
    }
  }
  return out;
}

export function matches(name: string, pattern: string): boolean {
  return new RegExp(`^(?:${translate(pattern)})$`, "s").test(name);
}

export function anyMatch(name: string, patterns: string[]): boolean {
  return patterns.some((pattern) => matches(name, pattern));
}

export function readText(file: string): string {
  return readFileSync(file, "utf8").replace(/\r\n?/g, "\n");
}

export function realPath(file: string): string | undefined {
  try {
    return realpathSync(file);
  } catch {
    return undefined;
  }
}

export function isFile(file: string): boolean {
  return statSync(file, { throwIfNoEntry: false })?.isFile() ?? false;
}

export function isDirectory(file: string): boolean {
  return statSync(file, { throwIfNoEntry: false })?.isDirectory() ?? false;
}

export function inside(root: string, file: string): boolean {
  const relative = path.relative(root, file);
  return relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

export function repoPath(root: string, value: unknown, owner: string, directoryOk: boolean): string {
  const relative = text(value, owner, "path");
  if (path.isAbsolute(relative)) {
    throw fail(`${owner}: absolute paths are forbidden: ${relative}`);
  }
  const resolved = realPath(path.join(root, relative));
  const present = resolved !== undefined && (isFile(resolved) || (directoryOk && isDirectory(resolved)));
  if (resolved === undefined || !present || !inside(root, resolved)) {
    throw fail(`${owner}: missing or outside target path: ${relative}`);
  }
  return resolved;
}
