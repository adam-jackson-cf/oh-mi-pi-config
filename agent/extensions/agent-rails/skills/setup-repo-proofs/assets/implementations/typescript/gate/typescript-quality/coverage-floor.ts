import { excepted, FLOOR_RULE, objectLabel, PROOFS } from "./coverage-configs.ts";
import type { Coverage } from "./coverage-configs.ts";
import type { Finding } from "./finding.ts";

const MINIMUM_FLOOR_PERCENT = 95;

export function floorFindings(coverage: Coverage, today: string): Finding[] {
  const unreadable = coverage.unreadable.map(
    (file): Finding => ({
      file,
      line: 1,
      rule: FLOOR_RULE,
      problem: `${file} is not a statically readable coverage config`,
      fix: "write the coverage settings as literals in an object the config exports",
    }),
  );
  const opaqueFloors = coverage.opaque.filter((record) => record.role === "floor");
  if (
    coverage.floors.length === 0 &&
    coverage.misplaced.length === 0 &&
    coverage.declared.length === 0 &&
    opaqueFloors.length === 0
  ) {
    return [
      ...unreadable,
      {
        file: PROOFS,
        line: 1,
        rule: FLOOR_RULE,
        problem: "no coverage floor is set",
        fix: `set the line coverage floor to ${MINIMUM_FLOOR_PERCENT} in a tool config`,
      },
    ];
  }
  const declared = coverage.declared.map(
    (floor): Finding => ({
      file: floor.file,
      line: floor.line,
      rule: FLOOR_RULE,
      problem: `${floor.setting} in ${PROOFS} is not read by the TypeScript runners`,
      fix: `set the line coverage floor in the test runner config (Vitest test.coverage.thresholds.lines, Jest coverageThreshold.global.lines or c8 lines with check-coverage) and remove it from ${PROOFS}`,
    }),
  );
  const opaque = opaqueFloors.map(
    (record): Finding => ({
      file: record.file,
      line: record.line,
      rule: FLOOR_RULE,
      problem: `${objectLabel(record.key)} has a spread or non-literal member, so the coverage floor is not statically readable`,
      fix: "write the coverage settings as literals in an object the config exports",
    }),
  );
  const duplicates = coverage.floors.slice(1).map(
    (floor): Finding => ({
      file: floor.file,
      line: floor.line,
      rule: FLOOR_RULE,
      problem: `${floor.setting} repeats a coverage floor set elsewhere`,
      fix: "keep one coverage floor and remove the others",
    }),
  );
  const misplaced = coverage.misplaced.map(
    (floor): Finding => ({
      file: floor.file,
      line: floor.line,
      rule: FLOOR_RULE,
      problem: `${floor.setting} is outside test and Vitest does not read it`,
      fix: `move the floor under test.coverage in ${floor.file}`,
    }),
  );
  const values = coverage.floors.flatMap((floor): Finding[] => {
    if (floor.value === null) {
      return [
        {
          file: floor.file,
          line: floor.line,
          rule: FLOOR_RULE,
          problem: `${floor.setting} is not a numeric literal`,
          fix: "write the coverage floor as a number literal",
        },
      ];
    }
    if (floor.value >= MINIMUM_FLOOR_PERCENT || excepted(coverage, FLOOR_RULE, "minimum", floor.file, today)) {
      return [];
    }
    return [
      {
        file: floor.file,
        line: floor.line,
        rule: FLOOR_RULE,
        problem: `${floor.setting} is ${floor.value}, below the ${MINIMUM_FLOOR_PERCENT} minimum`,
        fix: `raise the coverage floor to ${MINIMUM_FLOOR_PERCENT} or add a minimum exception for ${floor.file} in ${PROOFS}`,
      },
    ];
  });
  return [...unreadable, ...declared, ...opaque, ...misplaced, ...duplicates, ...values];
}
