export type Finding = {
  readonly file: string;
  readonly line: number;
  readonly rule: string;
  readonly problem: string;
  readonly fix: string;
};

export function renderFinding(finding: Finding): string {
  return `${finding.file}:${finding.line}: ${finding.rule}: ${finding.problem}; ${finding.fix}`;
}
