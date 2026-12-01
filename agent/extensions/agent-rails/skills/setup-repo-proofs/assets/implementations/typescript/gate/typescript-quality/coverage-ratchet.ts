import path from "node:path";
import ts from "typescript";
import { diskReader, excepted, objectLabel, readCoverage, slotOf } from "./coverage-configs.ts";
import type { Coverage, Exclusion, Floor, Opaque } from "./coverage-configs.ts";
import { addedLines, fileAt } from "./coverage-git.ts";
import type { Finding } from "./finding.ts";
import { isBundledExclusion } from "./scope.ts";

export const RATCHET_RULE = "TEST.coverage-ratchet";

type Pragma = { readonly line: number; readonly name: string };

type NumericFloor = Floor & { readonly value: number };

const scannable = new Set([".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"]);
const PRAGMA = /\b(istanbul|c8|v8)\s+ignore\b/;
const NO_REGEX_AFTER = new Set<ts.SyntaxKind>([
  ts.SyntaxKind.Identifier,
  ts.SyntaxKind.NumericLiteral,
  ts.SyntaxKind.BigIntLiteral,
  ts.SyntaxKind.StringLiteral,
  ts.SyntaxKind.RegularExpressionLiteral,
  ts.SyntaxKind.NoSubstitutionTemplateLiteral,
  ts.SyntaxKind.TemplateTail,
  ts.SyntaxKind.CloseParenToken,
  ts.SyntaxKind.CloseBracketToken,
  ts.SyntaxKind.CloseBraceToken,
  ts.SyntaxKind.PlusPlusToken,
  ts.SyntaxKind.MinusMinusToken,
  ts.SyntaxKind.ThisKeyword,
  ts.SyntaxKind.SuperKeyword,
  ts.SyntaxKind.TrueKeyword,
  ts.SyntaxKind.FalseKeyword,
  ts.SyntaxKind.NullKeyword,
]);

export function ratchetFindings(root: string, base: string, today: string): Finding[] {
  const head = readCoverage(diskReader(root));
  const previous = readCoverage((relpath) => fileAt(root, base, relpath));
  return [
    ...floorRatchet(head, previous, today),
    ...exclusionRatchet(head, previous, today),
    ...opaqueRatchet(head, previous, today),
    ...pragmaRatchet(root, base, head, today),
  ];
}

function floorRatchet(head: Coverage, base: Coverage, today: string): Finding[] {
  const before = base.floors
    .filter((floor): floor is NumericFloor => floor.value !== null)
    .reduce<NumericFloor | undefined>(
      (best, floor) => (best === undefined || floor.value > best.value ? floor : best),
      undefined,
    );
  const after = head.floors
    .filter((floor): floor is NumericFloor => floor.value !== null)
    .reduce<NumericFloor | undefined>(
      (best, floor) => (best === undefined || floor.value < best.value ? floor : best),
      undefined,
    );
  if (before === undefined) {
    return [];
  }
  if (head.floors.length === 0) {
    return excepted(head, RATCHET_RULE, "floor", before.file, today)
      ? []
      : [
          {
            file: before.file,
            line: 1,
            rule: RATCHET_RULE,
            problem: `coverage floor ${before.value} was removed`,
            fix: "restore the coverage floor, or keep it removed with a floor exception in proofs.toml",
          },
        ];
  }
  if (after === undefined || after.value >= before.value || excepted(head, RATCHET_RULE, "floor", after.file, today)) {
    return [];
  }
  return [
    {
      file: after.file,
      line: after.line,
      rule: RATCHET_RULE,
      problem: `coverage floor lowered from ${before.value} to ${after.value}`,
      fix: `set the coverage floor back to ${before.value} or higher, or add a floor exception in proofs.toml`,
    },
  ];
}

function exclusionRatchet(head: Coverage, base: Coverage, today: string): Finding[] {
  const before = new Map(base.exclusions.map((entry) => [`${entry.file}\n${entry.key}`, entry] as const));
  const after = new Map(head.exclusions.map((entry) => [`${entry.file}\n${entry.key}`, entry] as const));
  const findings: Finding[] = [];
  for (const id of new Set([...before.keys(), ...after.keys()])) {
    const baseEntry = before.get(id);
    const headEntry = after.get(id);
    if (JSON.stringify(baseEntry?.items) === JSON.stringify(headEntry?.items)) {
      continue;
    }
    const subject = headEntry ?? baseEntry;
    if (subject === undefined || excepted(head, RATCHET_RULE, "exclusion", subject.file, today)) {
      continue;
    }
    findings.push({
      file: subject.file,
      line: headEntry?.line ?? 1,
      rule: RATCHET_RULE,
      problem: `coverage exclusion ${subject.key} changed`,
      fix: "restore the exclusion from the base commit, or add an exclusion exception in proofs.toml",
    });
  }
  return findings;
}

function opaqueRatchet(head: Coverage, base: Coverage, today: string): Finding[] {
  const before = new Map(base.opaque.map((record) => [slotOf(record), record] as const));
  const after = new Map(head.opaque.map((record) => [slotOf(record), record] as const));
  const findings: Finding[] = [];
  for (const id of new Set([...before.keys(), ...after.keys()])) {
    const baseRecord = before.get(id);
    const headRecord = after.get(id);
    if (baseRecord?.text === headRecord?.text) {
      continue;
    }
    const subject = headRecord ?? baseRecord;
    if (subject === undefined || excepted(head, RATCHET_RULE, subject.role, subject.file, today)) {
      continue;
    }
    findings.push({
      file: subject.file,
      line: headRecord?.line ?? 1,
      rule: RATCHET_RULE,
      problem: `coverage ${subject.role} in ${objectLabel(subject.key)} changed and is not statically readable`,
      fix: `restore the settings from the base commit, or add ${subject.role === "floor" ? "a floor" : "an exclusion"} exception in proofs.toml`,
    });
  }
  return findings;
}

function pragmaRatchet(root: string, base: string, head: Coverage, today: string): Finding[] {
  const read = diskReader(root);
  const findings: Finding[] = [];
  for (const [file, lines] of addedLines(root, base)) {
    if (
      !scannable.has(path.extname(file)) ||
      isBundledExclusion(file) ||
      excepted(head, RATCHET_RULE, "pragma", file, today)
    ) {
      continue;
    }
    const text = read(file);
    if (text === undefined) {
      continue;
    }
    for (const pragma of pragmasIn(text)) {
      if (lines === undefined || lines.has(pragma.line)) {
        findings.push({
          file,
          line: pragma.line,
          rule: RATCHET_RULE,
          problem: `added coverage pragma ${pragma.name}`,
          fix: "remove the pragma and cover those lines, or add a pragma exception in proofs.toml",
        });
      }
    }
  }
  return findings;
}

function pragmasIn(text: string): Pragma[] {
  const scanner = ts.createScanner(ts.ScriptTarget.Latest, false, ts.LanguageVariant.Standard, text);
  const found: Pragma[] = [];
  const templates: number[] = [];
  let depth = 0;
  let previous = ts.SyntaxKind.SemicolonToken;
  let line = 1;
  let cursor = 0;
  let token = scanner.scan();
  while (token !== ts.SyntaxKind.EndOfFileToken) {
    if (token === ts.SyntaxKind.SingleLineCommentTrivia || token === ts.SyntaxKind.MultiLineCommentTrivia) {
      const start = scanner.getTokenStart();
      for (; cursor < start; cursor += 1) {
        if (text.charAt(cursor) === "\n") {
          line += 1;
        }
      }
      found.push(...commentPragmas(scanner.getTokenText(), line));
    } else {
      if ((token === ts.SyntaxKind.SlashToken || token === ts.SyntaxKind.SlashEqualsToken) && !NO_REGEX_AFTER.has(previous)) {
        token = scanner.reScanSlashToken();
      } else if (token === ts.SyntaxKind.OpenBraceToken) {
        depth += 1;
      } else if (token === ts.SyntaxKind.CloseBraceToken) {
        if (templates.at(-1) === depth) {
          token = scanner.reScanTemplateToken(false);
          if (token === ts.SyntaxKind.TemplateTail) {
            templates.pop();
          }
        } else {
          depth -= 1;
        }
      } else if (token === ts.SyntaxKind.TemplateHead) {
        templates.push(depth);
      }
      previous = token;
    }
    token = scanner.scan();
  }
  return found;
}

function commentPragmas(comment: string, startLine: number): Pragma[] {
  return comment.split("\n").flatMap((segment, offset) => {
    const match = PRAGMA.exec(segment);
    return match === null ? [] : [{ line: startLine + offset, name: `${match[1]} ignore` }];
  });
}
