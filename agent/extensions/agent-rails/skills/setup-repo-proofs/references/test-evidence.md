# Test evidence

- **T1** (untagged) covers observable outcomes through public entry points with
  isolated in-memory state. Inject clocks, IDs and external boundaries through
  production inputs. Temporary files may isolate file behavior. Keep processes,
  network and real-clock sleeps out of T1 setup, execution and teardown.
- Run full T1 locally and at commit with a strict elapsed-time budget (default
  maximum two minutes, or an owner-approved measured local limit). A test above
  100 ms is a profiling cue unless the repository has its own per-test guidance.
  Fix waits, redundant setup or excess work. A slow T1 remains T1.
- **T2** (`boundary`) exercises an offline process, build, transport, seam or
  journey. Run affected T2 at commit, falling back to full selection when impact is
  unclear. Run full T1 and full T2 at PR readiness in clean-room CI, with the native
  coverage floor and audit. Measure and report the owner-approved CI wall-clock
  budget (starting target at most five minutes). Hang timeouts are separate.
- **T3** (`live`, `exploratory`, `mutation`, `load`) runs only in post-merge,
  scheduled or release-tag jobs and never blocks a merge.
- Record any owner-approved deferral in native runner config or installed testing
  guidance under Repository decisions. Preserve design tags, name the reason and
  review date, and identify the later run or rollout action. A clean-room claim of
  full T1 and T2 requires the full suites. Report a deferral that removes tests from
  that run as an enforcement gap.
- Record collected and executed counts, failures, skips, coverage and elapsed time
  from fresh runs. An unexpectedly empty selection, timeout or failed runner
  cannot count as a pass. T2 can be empty when impact is proven or no T2 exists.
