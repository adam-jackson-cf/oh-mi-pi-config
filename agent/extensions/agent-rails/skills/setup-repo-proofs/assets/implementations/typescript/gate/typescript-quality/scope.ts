import path from "node:path";

export type Scope = {
  readonly exclude: readonly string[];
};

const anywhereFolders = new Set([".git", "node_modules", ".turbo", ".next"]);
const rootFolders = new Set(["build", "dist", ".build"]);

export function isBundledExclusion(relpath: string): boolean {
  const folders = relpath.split("/").slice(0, -1);
  return folders.some((folder) => anywhereFolders.has(folder)) || rootFolders.has(folders[0] ?? "");
}

export function isOutsideProduct(scope: Scope, relpath: string): boolean {
  return scope.exclude.some((pattern) => matchesPattern(relpath, pattern));
}

function matchesPattern(relpath: string, pattern: string): boolean {
  const normalized = pattern.replace(/^\.\//, "");
  if (normalized.endsWith("/")) {
    return relpath.startsWith(normalized);
  }
  return path.posix.matchesGlob(relpath, normalized);
}
