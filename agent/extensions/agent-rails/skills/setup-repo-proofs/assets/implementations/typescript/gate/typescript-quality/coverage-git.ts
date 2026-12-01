import { spawnSync } from "node:child_process";

const GIT_TIMEOUT_MS = 60_000;
const OUTPUT_LIMIT = 256 * 1024 * 1024;
const HUNK = /^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

export function childEnvironment(): NodeJS.ProcessEnv {
  return Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));
}

function git(root: string, args: readonly string[]): { readonly status: number | null; readonly stdout: string } {
  const result = spawnSync("git", ["-c", "core.quotePath=false", "-C", root, ...args], {
    env: childEnvironment(),
    encoding: "utf8",
    timeout: GIT_TIMEOUT_MS,
    maxBuffer: OUTPUT_LIMIT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  if (result.error !== undefined) {
    throw result.error;
  }
  return { status: result.status, stdout: result.stdout };
}

function output(root: string, args: readonly string[]): string {
  const result = git(root, args);
  if (result.status !== 0) {
    throw new Error(`git ${args[0]} failed in ${root}`);
  }
  return result.stdout;
}

export function commitExists(root: string, base: string): boolean {
  return !base.startsWith("-") && git(root, ["rev-parse", "--verify", "--quiet", `${base}^{commit}`]).status === 0;
}

export function fileAt(root: string, base: string, relpath: string): string | undefined {
  const result = git(root, ["show", "--no-textconv", `${base}:${relpath}`]);
  return result.status === 0 ? result.stdout : undefined;
}

export function addedLines(root: string, base: string): Map<string, Set<number> | undefined> {
  const added = parseAddedLines(
    output(root, [
      "diff",
      "--unified=0",
      "--no-color",
      "--no-ext-diff",
      "--no-textconv",
      "-M",
      "--src-prefix=a/",
      "--dst-prefix=b/",
      base,
      "--",
    ]),
  );
  for (const file of output(root, ["ls-files", "--others", "--exclude-standard", "-z"]).split("\0")) {
    if (file !== "") {
      added.set(file, undefined);
    }
  }
  return added;
}

function parseAddedLines(diff: string): Map<string, Set<number>> {
  const added = new Map<string, Set<number>>();
  let file: string | undefined;
  let oldLeft = 0;
  let newLeft = 0;
  let newLine = 0;
  for (const line of diff.split("\n")) {
    if (oldLeft > 0 || newLeft > 0) {
      if (line.startsWith("+")) {
        record(added, file, newLine);
        newLine += 1;
        newLeft -= 1;
      } else if (line.startsWith("-")) {
        oldLeft -= 1;
      } else if (!line.startsWith("\\")) {
        oldLeft -= 1;
        newLeft -= 1;
        newLine += 1;
      }
      continue;
    }
    if (line.startsWith("+++ ")) {
      file = destination(line.slice(4));
      continue;
    }
    const hunk = HUNK.exec(line);
    if (hunk !== null) {
      oldLeft = hunk[1] === undefined ? 1 : Number(hunk[1]);
      newLeft = hunk[3] === undefined ? 1 : Number(hunk[3]);
      newLine = Number(hunk[2]);
    }
  }
  return added;
}

function record(added: Map<string, Set<number>>, file: string | undefined, line: number): void {
  if (file === undefined) {
    return;
  }
  const lines = added.get(file) ?? new Set<number>();
  lines.add(line);
  added.set(file, lines);
}

function destination(raw: string): string | undefined {
  const name = raw.replace(/\t$/, "");
  if (name === "/dev/null") {
    return undefined;
  }
  const unquoted = unquote(name);
  return unquoted.startsWith("b/") ? unquoted.slice(2) : unquoted;
}

const C_ESCAPES: Readonly<Record<string, string | undefined>> = {
  a: "\x07",
  b: "\b",
  f: "\f",
  n: "\n",
  r: "\r",
  t: "\t",
  v: "\v",
  '"': '"',
  "\\": "\\",
};

function unquote(name: string): string {
  if (!name.startsWith('"')) {
    return name;
  }
  return name
    .slice(1, -1)
    .replace(/\\([0-7]{3}|.)/g, (_match, code: string) =>
      code.length === 3 ? String.fromCharCode(Number.parseInt(code, 8)) : (C_ESCAPES[code] ?? code),
    );
}
