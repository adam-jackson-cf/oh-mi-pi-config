# Python implementations

The `python_quality` package implements the catalogue's Python bespoke rules with AST checks, import normalisation and
portable thresholds: `code_rules.py` (`PYQ200`, `PYQ203`, `PYQ220`, `PYQ221`, `PYQ230`, `PYQ231`, `PYQ299`),
`scalability.py` (`PYS000`, `PYS250`) and `fanout.py` (`FANOUT.general`, `FANOUT.large-module`).
All three take file discovery and exclusions from `scope.py`.
The contract is `../guardrail-rules.json`. They need Python 3.11+ and the standard library only.
Ruff and mypy settings come from the catalogue's tool rows through `scripts/propose_tool_configs.py`.

They are reference implementations, not drop-in files. Copy the package into the checks home as
`<checks home>/python_quality/` ([structure and naming](../../references/structure-and-naming.md) "Verification code").
The module-level constants are the per-target settings. Before application,
move every one the target needs into `proofs.toml` `[python_quality]` (design principle 3: no value lives in a checker's source),
make the adapted copies read that table with `tomllib`, preserve their nesting, import-count and threshold semantics,
and own them as ordinary repo code with their own tests. They carry no docstrings, which `CODE.no-comments` blocks unless the
target enforces Ruff `D` or pydocstyle; then add the docstrings that tool requires:

- `scope.py`: maintained roots and, where relevant, skill roots; at least one is required. Add exclusions only
  for documented non-maintained paths; generic build, dependency and tool-cache exclusions are bundled.
- `code_rules.py`: dynamic-import scope and adapters, contract files, and the approved file/function wrapper for
  each subprocess call. Empty allowlists grant no exceptions.
- `fanout.py`: pass every maintained import root with `--source-root` and `--root-package`.

Usage after adaptation, from the target root, where `<package>` is the checks home package:

```text
python3 -m <package>.python_quality.code_rules --repo-root . [paths ...]
python3 -m <package>.python_quality.scalability --repo-root .
python3 -m <package>.python_quality.fanout --repo-root . --source-root <root> --root-package <package>
```

Run them through the repository's package manager when it has one (`uv run python -m ...`).
Each exits 0 when clean and nonzero with one finding per line naming the file, line, rule and problem;
add the concrete fix text when adapting, as the catalogue diagnostics require.
All empty collections are configuration obligations, not completed enforcement.
Copying these files without adaptation does not satisfy the coverage validator. Prove every applicable rule with positive and
negative canaries.
