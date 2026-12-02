# Language packs

Use the [convention packs](../assets/conventions/) for stack defaults and naming.
In greenfield roots, pin a default toolchain and install one tool per responsibility.
In brownfield roots, trace the tools actually invoked and grow their native configs
in place. Keep stricter existing settings. Propose overlap removal only with evidence
that the retained tool covers the rule.

| Stack | Greenfield starting point | Coverage floor |
| --- | --- | --- |
| Python | Ruff, mypy, pytest, coverage.py, ecosystem dependency audit | `fail_under` in coverage.py config |
| TypeScript / JavaScript | oxlint, Prettier, tsc for typed projects, Vitest and ecosystem dependency audit | Vitest line thresholds, or existing Jest or c8 thresholds |
| Go | golangci-lint format and lint checks, go test and an audit that covers the module locks | Generate a Go cover profile and enforce total statement coverage in go-test-coverage config |
| Shell | ShellCheck, shfmt and Bats | kcov or bashcov line coverage. If the reporter lacks a threshold, use a pinned general-purpose coverage threshold tool and keep the floor in that tool's settings or invocation |

Use the catalogue's 95% starting floor for greenfield when applicable. In brownfield,
measure the correct metric and have the owner approve the native floor, including
any interim value and review date. Keep one floor per intended coverage scope and
use the runner's real CI command to verify enforcement.

Follow the actual runners: pytest markers, Vitest or Jest suites and filename filters,
Go build tags and package selection, and Bats tag filters. Keep the default set T1
and exercise T2 offline in the ready-time run. Check scripts introduced for hook
or CI wiring as maintained shell even when the project primarily uses another stack.
