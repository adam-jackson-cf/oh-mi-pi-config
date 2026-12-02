# Test runner integration

Use the repository's native selection and reporting interfaces. Keep any glue
limited to invoking the runner, collecting its output and propagating failure.

- Record the full T1 and full T2 commands and the affected T2 selection command.
  List each selector's collected IDs and check for overlap and unintended gaps.
- Use native reports, such as JUnit where available, for counts, skips and outcomes.
  Measure elapsed wall time around the invocation or job, since summed test durations
  can differ from elapsed time under parallel execution.
- Run with a temporary home, cache and workspace where tests could touch user files.
  Use the runner's native controls and process isolation where supported.
- Use native coverage thresholds or a pinned threshold tool over a fresh report.
  Surface missing reports, failed tests and unsupported evidence as gaps.
- Use [conformance cases](../assets/conformance-cases.json) as examples for
  interpreting existing evidence and discussing design and tooling coverage.
