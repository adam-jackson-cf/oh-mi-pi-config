# Python implementations

Reference implementations to adapt and own as ordinary repo code, never drop-in files. The contract is
`../../guardrail-rules.json`; each pack under `assets/implementations/` has the same shape ([Go](../go/guide.md),
[TypeScript](../typescript/guide.md), [shell](../shell/guide.md)).

## Layout

`gate/` and `tests/gate/` are already in the Python form of the checks home ([structure and
naming](../../../references/structure-and-naming.md) "Verification code"). Copy them to the target's repository root (or into
an existing checks home), keeping each responsibility folder:

- `gate/python_quality/`: the checkers below, with file discovery and exclusions in `scope.py` and the settings loader in `settings.py`.
- `gate/proof/validator.py`: the shipped validator.
- `tests/gate/python_quality/`: each checker's tests, with fixtures in `fixtures/<control>/<scenario>/`.

Write `gate/__main__.py`, the check entrypoint, which calls each checker. They need Python 3.11+ and the standard library only.

## Validator

`gate/proof/validator.py` follows the [validator contract](../../../references/validator-contract.md); the skill itself runs this
file. Run it as `python3 -m gate.proof.validator --root .` through the check entrypoint; the validator claim's `ci` `ref` is that
entrypoint call in the workflow; the CI validator job adds `--base <resolved base commit>`, so a removed or narrowed claim
fails it. The skill's conformance run (`scripts/check_validator_conformance.py`) proves it.

## Checkers

| Rule | Implementation | Run |
| --- | --- | --- |
| `PYQ200`, `PYQ203`, `PYQ220`, `PYQ221`, `PYQ230`, `PYQ231`, `PYQ299` | `python_quality/code_rules.py` | `python -m gate.python_quality.code_rules` |
| `PYS000`, `PYS250` | `python_quality/scalability.py` | `python -m gate.python_quality.scalability --repo-root .` |
| `FANOUT.general`, `FANOUT.large-module` | `python_quality/fanout.py` | `... fanout --repo-root . --source-root <root> --root-package <pkg>` |
| `CODE.no-placeholder-bodies` | `python_quality/placeholder.py` | `python -m gate.python_quality.placeholder --exclude '<glob>'` |
| `CODE.no-product-mocks` | `python_quality/product_mocks.py` | `python -m gate.python_quality.product_mocks --exclude '<glob>'` |
| `TEST.coverage-floor`, `TEST.coverage-ratchet` | `python_quality/coverage.py` | `python -m gate.python_quality.coverage floor --repo-root .`; `python -m gate.python_quality.coverage ratchet --repo-root . --base <commit>` |
| `TEST.*` run reports | pytest's own `--junitxml`; no adapter code | the check entrypoint per tier |

Run them through the repository's package manager when it has one (`uv run python -m ...`). Each exits 0 when clean and nonzero
with one finding per line naming the file, line, rule and problem; add the concrete fix text when adapting, as the catalogue
diagnostics require. The checkers report whole files; the check entrypoint keeps only findings on added lines, as each contract's
scope requires. Ruff and mypy settings come from the catalogue's tool rows through `scripts/propose_tool_configs.py`.

## Tests

`python3 -m unittest discover -s tests -t .` from the pack root runs every checker's tests against its fixtures; the same fixtures
serve as canary input. Add a canary per rule through the check entrypoint.

## Adapting

The checkers read their per-target settings from `proofs.toml` `[python_quality]` through `python_quality/settings.py` (`tomllib`;
design principle 3: no value lives in a checker's source). A missing file, table or key takes the default shown; an unknown key or a
wrong type stops the checker naming the table and key. Set every key the target needs and keep the nesting and threshold semantics:

- `scope.py`: `maintained_roots` and, where relevant, `skill_roots` (arrays of repo-relative roots, default empty); at least one is
  required. Add exclusions only for documented non-maintained paths; generic build, dependency and tool-cache exclusions are bundled.
- `code_rules.py`, `[python_quality.code_rules]`: `class_max_lines` (700), `class_max_instance_attributes` (12),
  `dynamic_import_roots` and `adapter_import_allowlist`, `contract_files`, and `seam_subprocess_wrappers`, a table from each file to
  its approved subprocess wrapper functions (`{ "src/app/runner.py" = ["run_git"] }`). Empty allowlists grant no exceptions.
- `scalability.py`, `[python_quality.scalability]`: `max_loop_depth` (2).
- `fanout.py`, `[python_quality.fanout]`: `architectural_max` (10), `large_module_nloc` (800) and `large_module_architectural_max` (3);
  the matching `--architectural-max`, `--large-module-nloc` and `--large-module-architectural-max` flags override them. Pass every
  maintained import root with `--source-root` and `--root-package`.
- `placeholder.py`, `product_mocks.py`: pass the target's test, support and fixture globs with `--exclude`.

The files carry no docstrings, which `CODE.no-comments` blocks unless the target enforces Ruff `D` or pydocstyle; then add the
docstrings that tool requires. All empty collections are configuration obligations, not completed enforcement. Copying these files
without adaptation does not satisfy the coverage validator. Prove every applicable rule with positive and negative canaries.
Bundled exclusions, the same rule in every pack: dependency and tool-cache folders
(`.git/`, `.venv/`, `venv/`, `site-packages/`, `.tox/`, `__pycache__/`, the Mypy, pytest and Ruff caches, `node_modules/`) are skipped at any depth, and build
output (`build/`, `dist/`, `.build/`) only at the repository root, since a nested folder of that name can be source.
A tracked symlink is never followed, so code outside the repository is never judged.
