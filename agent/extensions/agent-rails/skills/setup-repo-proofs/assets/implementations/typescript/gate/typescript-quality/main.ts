import { execFileSync } from "node:child_process";
import { existsSync, lstatSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { parseArgs } from "node:util";
import { renderFinding } from "./finding.ts";
import type { Finding } from "./finding.ts";
import { placeholderFindings } from "./placeholder.ts";
import { productMockFindings } from "./product-mocks.ts";
import { isBundledExclusion } from "./scope.ts";
import type { Scope } from "./scope.ts";

type Options = {
  readonly repoRoot: string;
  readonly scope: Scope;
  readonly paths: readonly string[];
};

const extensions = new Set([".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"]);
const checks = [placeholderFindings, productMockFindings];
const usage =
  "usage: node main.ts [--repo-root DIR] [--exclude GLOB]... [PATH]...";

function parseOptions(argv: readonly string[]): Options {
  const { values, positionals } = parseArgs({
    args: [...argv],
    allowPositionals: true,
    options: {
      "repo-root": { type: "string", default: process.cwd() },
      exclude: { type: "string", multiple: true, default: [] },
    },
  });
  return {
    repoRoot: path.resolve(values["repo-root"]),
    scope: { exclude: values.exclude },
    paths: positionals,
  };
}

function toRelpath(repoRoot: string, target: string): string {
  const relative = path.relative(repoRoot, target);
  if (relative.startsWith("..") || path.isAbsolute(relative)) {
    throw new RangeError(`${target} is outside the repository root ${repoRoot}`);
  }
  return relative.split(path.sep).join("/");
}

function trackedFiles(repoRoot: string, roots: readonly string[]): string[] {
  const output = execFileSync("git", ["-C", repoRoot, "ls-files", "-z", "--cached", "--", ...roots], {
    encoding: "utf8",
  });
  return output.split("\0").filter((name) => name !== "");
}

function expandPath(repoRoot: string, raw: string): string[] {
  const target = path.resolve(repoRoot, raw);
  if (!existsSync(target)) {
    throw new RangeError(`no such path: ${raw}`);
  }
  if (statSync(target).isDirectory()) {
    return trackedFiles(repoRoot, [toRelpath(repoRoot, target) || "."]);
  }
  return [toRelpath(repoRoot, target)];
}

function isSymlink(repoRoot: string, relpath: string): boolean {
  const absolute = path.join(repoRoot, relpath);
  return existsSync(absolute) && lstatSync(absolute).isSymbolicLink();
}

function selectFiles(options: Options): string[] {
  const candidates =
    options.paths.length === 0
      ? trackedFiles(options.repoRoot, ["."])
      : options.paths.flatMap((raw) => expandPath(options.repoRoot, raw));
  const sources = candidates.filter(
    (relpath) =>
      extensions.has(path.extname(relpath)) &&
      !isBundledExclusion(relpath) &&
      !isSymlink(options.repoRoot, relpath),
  );
  return [...new Set(sources)].sort();
}

function checkFile(options: Options, relpath: string): Finding[] {
  const absolute = path.join(options.repoRoot, relpath);
  if (!existsSync(absolute)) {
    return [];
  }
  const source = readFileSync(absolute, "utf8");
  return checks.flatMap((check) => check(relpath, source, options.scope));
}

function report(files: readonly string[], findings: readonly Finding[]): number {
  if (findings.length > 0) {
    console.error("[typescript-quality] violations:");
    for (const line of findings.map(renderFinding).sort()) {
      console.error(line);
    }
    return 1;
  }
  console.log(`[typescript-quality] OK: ${files.length} files checked`);
  return 0;
}

function main(argv: readonly string[]): number {
  try {
    const options = parseOptions(argv);
    const files = selectFiles(options);
    return report(files, files.flatMap((relpath) => checkFile(options, relpath)));
  } catch (error) {
    console.error(`[typescript-quality] ${error instanceof Error ? error.message : String(error)}`);
    console.error(usage);
    return 2;
  }
}

process.exitCode = main(process.argv.slice(2));
