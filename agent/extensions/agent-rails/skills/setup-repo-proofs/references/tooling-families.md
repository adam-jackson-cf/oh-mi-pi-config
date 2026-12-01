# Tooling families

The catalogue's tool rows (`RUFF`, `MYPY`, `TSC`, `OXLINT`, `PRETTIER`, `GOLANGCI`, `SHELLCHECK`, `SHFMT`) hold every setting,
limit and third-party-type rule; `scripts/propose_tool_configs.py` renders all but the `PRETTIER` version pin. Target values (Python version, first-party
packages, source roots, the Go module path, Go tier build tags for `run.build-tags`) come from the target repository.

## Applying a family

1. A family applies when `inventory_controls.py` `languages` counts maintained files in its language, or, for shell, when a tracked
   extensionless file starts with a shell shebang or setup ships a native shell hook ([design
   principles](design-principles.md), principle 10). `propose_tool_configs.py` proposes shell configs only for tracked `.sh`, `.bash` and
   `.bats` files; for shipped extensionless scripts write `.shellcheckrc` and the `.editorconfig` shfmt sections (`[.githooks/*]`) by hand.
   ShellCheck cannot parse zsh: each tracked `.zsh` script is a Step 5 owner decision (port it to `sh` or `bash`, or exclude it
   with a reason).
2. Run `python3 <skill>/scripts/propose_tool_configs.py --repo <clone> --out <candidate root>/proposed` (expect exit 0;
   exit 2 means `--out` lies inside the clone). Its JSON report lists `proposed` configs (written only where the tool has none),
   `kept` configs, and `unproposed` entries: values it cannot derive (no `requires-python`, no package, no Go module) and catalogue
   settings a kept Ruff, mypy, tsc or shfmt config lacks. Compare a kept oxlint, ESLint, Biome, golangci-lint or ShellCheck config
   with the catalogue rows yourself.
3. A kept config stays the authority: add only missing catalogue settings as a `grow` change; a stricter existing value stays;
   a looser one is a Step 5 decision with an owner-approved reason. An existing ESLint or Biome config takes the oxlint limits
   instead of a second linter.
4. Pin the tool through the repo's package manager and run it check-only from the hook and CI points; fix mode stays a
   separate explicit command.
5. Record one `proofs.toml` claim per tool, naming its rule family, with one canary through the check entrypoint that a
   configured setting rejects (for example a function over `max-complexity = 10`).
6. A baseline, blanket ignore or unscoped suppression is a finding to fix, never a setting to keep.

## Beyond the tool rows

- `STRUCT.dependency-direction` can be carried by an import-direction tool: import-linter layers (`propose_tool_configs.py`
  with `--tiers core,cli --import-package <package>`), dependency-cruiser `forbidden` rules or golangci-lint `depguard` rules
  written from the approved tiers. [Language packs](language-packs.md) gives each pack's tools for the rules no tool row covers,
  and which families JavaScript-only code brings.
- `PYQ`, `PYS` and `FANOUT` are Python families from the [Python implementations](../assets/implementations/python/guide.md); without maintained
  Python each is a `[[not_applicable]]` exclusion with `{absent = ["*.py", "*.pyi"]}`, plus `":(exclude)<path>"` for a shipped
  Python validator, which these families never judge. Go bespoke rules come from the
  [Go implementations](../assets/implementations/go/guide.md). A stack outside these packs maps the catalogue semantics to its own tools.
- `assets/conventions/tooling.json` lists ecosystem fixed files; naming checks never flag one.
- Coverage floors: `propose_tool_configs.py` proposes `.coveragerc` (`[report]` `fail_under`) for Python only where no coverage.py config holds coverage settings; for TypeScript, Go and shell it never writes a config, so the floor setting to add or fix is an `unproposed` entry (`coverage`).
