import path from "node:path";
import { parseArgs } from "node:util";
import { diskReader, readCoverage } from "./coverage-configs.ts";
import { commitExists } from "./coverage-git.ts";
import { floorFindings } from "./coverage-floor.ts";
import { renderFinding } from "./finding.ts";
import type { Finding } from "./finding.ts";
import { ratchetFindings } from "./coverage-ratchet.ts";

const usage =
  "usage: node coverage.ts floor [--repo-root DIR] | node coverage.ts ratchet [--repo-root DIR] --base COMMIT";

function report(findings: readonly Finding[], ok: string): number {
  if (findings.length > 0) {
    for (const line of findings.map(renderFinding).sort()) {
      console.error(line);
    }
    return 1;
  }
  console.log(`[typescript-quality] OK: ${ok}`);
  return 0;
}

function main(argv: readonly string[]): number {
  try {
    const [command, ...rest] = argv;
    const today = new Date().toISOString().slice(0, 10);
    if (command === "floor") {
      const { values } = parseArgs({
        args: rest,
        allowPositionals: false,
        options: { "repo-root": { type: "string", default: "." } },
      });
      const root = path.resolve(values["repo-root"]);
      return report(floorFindings(readCoverage(diskReader(root)), today), "one coverage floor is set");
    }
    if (command === "ratchet") {
      const { values } = parseArgs({
        args: rest,
        allowPositionals: false,
        options: { "repo-root": { type: "string", default: "." }, base: { type: "string" } },
      });
      if (values.base === undefined) {
        throw new RangeError("ratchet needs --base COMMIT");
      }
      const root = path.resolve(values["repo-root"]);
      if (!commitExists(root, values.base)) {
        throw new RangeError(`base is not a commit: ${values.base}`);
      }
      return report(
        ratchetFindings(root, values.base, today),
        "no coverage pragma, floor or exclusion change without an exception",
      );
    }
    throw new RangeError("expected a command: floor or ratchet");
  } catch (error) {
    console.error(`[typescript-quality] ${error instanceof Error ? error.message : String(error)}`);
    console.error(usage);
    return 2;
  }
}

process.exitCode = main(process.argv.slice(2));
