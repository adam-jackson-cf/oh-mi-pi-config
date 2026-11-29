# Python implementations

These standalone scripts implement the catalogue's Python bespoke rules with AST checks, import normalisation and portable
thresholds: `check-python-quality.py` (`PYQ200`, `PYQ203`, `PYQ220`, `PYQ221`, `PYQ230`, `PYQ231`, `PYQ299`),
`check-python-scalability.py` (`PYS000`, `PYS250`) and `check-python-fanout.py` (`FANOUT.general`, `FANOUT.large-module`).
All three take file discovery and exclusions from `python_quality_scope.py`.
The contract is `../guardrail-rules.json`. They need Python 3.11+ and the standard library only.
Ruff and mypy settings come from the catalogue's tool rows through `scripts/propose_tool_configs.py`.

They are reference implementations, not drop-in files. The module-level constants are the per-target settings. Before application,
move every one the target needs into `proofs.toml` `[python_quality]` (design principle 3: no value lives in a checker's source),
make the adapted copies read that table with `tomllib`, preserve their nesting, import-count and threshold semantics,
and own them as ordinary repo code with their own tests:

- `python_quality_scope.py`: maintained roots and, where relevant, skill roots; at least one is required. Add exclusions only
  for documented non-maintained paths; generic build, dependency and tool-cache exclusions are bundled.
- `check-python-quality.py`: dynamic-import scope and adapters, contract files, and the approved file/function wrapper for
  each subprocess call. Empty allowlists grant no exceptions.
- `check-python-fanout.py`: pass every maintained import root with `--source-root` and `--root-package`.

Usage after adaptation, from the target root:

```text
python3 <path>/check-python-quality.py --repo-root . [paths ...]
python3 <path>/check-python-scalability.py --repo-root .
python3 <path>/check-python-fanout.py --repo-root . --source-root <root> --root-package <package>
```

Each exits 0 when clean and nonzero with one finding per line naming the file, line, rule and problem;
add the concrete fix text when adapting, as the catalogue diagnostics require.
All empty collections are configuration obligations, not completed enforcement.
Copying these files without adaptation does not satisfy the coverage validator. Prove every applicable rule with positive and
negative canaries.
