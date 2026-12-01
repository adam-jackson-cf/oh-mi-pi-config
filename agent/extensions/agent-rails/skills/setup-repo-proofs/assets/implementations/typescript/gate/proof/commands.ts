import { spawnSync } from "node:child_process";
import { escapeRegex, fail, readText, repoPath, text } from "./values.ts";

export type Outcome = {
  code: number;
  stdout: string;
  stderr: string;
};

const REF_SPACE = /^[ \t\n\r\v\f]+|[ \t\n\r\v\f]+$/g;
const OUTPUT_LIMIT = 256 * 1024 * 1024;
const GITHUB_REMOTE =
  /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([^/\s]+)\/([^/\s]+?)(?:\.git)?\/?$/;

function childEnvironment(): NodeJS.ProcessEnv {
  return Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));
}

export function run(command: string[], root: string, owner: string, timeoutSeconds: number): Outcome {
  const result = spawnSync(command[0], command.slice(1), {
    cwd: root,
    env: childEnvironment(),
    encoding: "utf8",
    timeout: timeoutSeconds * 1000,
    maxBuffer: OUTPUT_LIMIT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  if (result.error !== undefined) {
    throw fail(`${owner}: command could not complete: ${command[0]}`);
  }
  return { code: result.status ?? 1, stdout: result.stdout, stderr: result.stderr };
}

export function contains(root: string, file: unknown, needle: unknown, owner: string, label: string): void {
  const wanted = text(needle, owner, label);
  if (!readText(repoPath(root, file, owner, false)).includes(wanted)) {
    throw fail(`${owner}: ${String(file)} lacks ${label}: ${wanted}`);
  }
}

function commentOnly(line: string): boolean {
  const trimmed = line.replace(/^[ \t]+/, "");
  return trimmed.startsWith("#") || trimmed.startsWith("//");
}

export function hasRef(root: string, file: unknown, ref: unknown, owner: string): void {
  const needle = text(ref, owner, "ref");
  if (/[\n\r]/.test(needle) || needle.replace(REF_SPACE, "") !== needle) {
    const shown = needle.replace(/\n/g, "\\n").replace(/\r/g, "\\r");
    throw fail(`${owner}: ref must be one line without surrounding whitespace: ${shown}`);
  }
  const content = readText(repoPath(root, file, owner, false));
  const pattern = new RegExp(`(?<![A-Za-z0-9_-])${escapeRegex(needle)}(?![A-Za-z0-9_-]|[./][A-Za-z0-9_])`);
  if (!content.split("\n").some((line) => !commentOnly(line) && pattern.test(line))) {
    throw fail(`${owner}: ${String(file)} lacks ref: ${needle}`);
  }
}

export function originRepository(root: string): string | undefined {
  const result = spawnSync("git", ["-C", root, "remote", "get-url", "origin"], {
    env: childEnvironment(),
    encoding: "utf8",
    timeout: 30_000,
    stdio: ["ignore", "pipe", "pipe"],
  });
  if (result.error !== undefined || result.status !== 0) {
    return undefined;
  }
  const match = GITHUB_REMOTE.exec(result.stdout.trim());
  return match === null ? undefined : `${match[1]}/${match[2]}`.toLowerCase();
}
