# Tooling families

The [rule catalogue](../assets/guardrail-rules.json) records defaults for Ruff, mypy,
tsc, oxlint, Prettier, golangci-lint, ShellCheck and shfmt. Use the target's language
version, source roots and package paths when applying them.

1. Run `python3 <skill>/scripts/propose_tool_configs.py --repo <root> --out <outside>`
   to propose missing greenfield configs outside the checkout. Inspect the
   `proposed`, `kept` and `unproposed` report entries. Resolve inferred values against
   the target; the helper cannot confirm all existing config or enforcement.
2. In brownfield, grow the owning native config and preserve its stricter settings.
   An existing ESLint or Biome setup can carry limits that oxlint would otherwise own.
3. For layer direction, use import-linter, dependency-cruiser or depguard as
   applicable. The helper can propose import-linter configuration with
   `--tiers core,cli --import-package <package>` after layer review.
4. Include maintained extensionless shell scripts such as hooks. Handle zsh with
   its own tooling or record the gap. ShellCheck handles supported shell dialects.
5. Pin through the repository's toolchain and run check-only commands in the
   entrypoint. Corrections that modify files use a separate command.
