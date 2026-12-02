# Setup

Install steps an onboarding process runs. Each is safe to rerun.

## Code index

`setup/code-index.sh [--repo PATH]`

- Installs the pinned code-embedding model (`jinaai/jina-embeddings-v2-base-code`, pinned by
  revision and file digests) into `<agent dir>/agent-rails/models`. It downloads about 640 MB on the
  first run only; a later run verifies the digests and skips the download.
- With `--repo`, builds that repository's index: every owned definition's vector and the
  library API sets its languages need, cached in `<agent dir>/agent-rails/code-index.db`. A first
  build takes about 1 minute per 1,000 definitions; a rebuild embeds only changed definitions.
- Library sets hold only documented functions, methods and classes: the language's built-ins
  (Python and Go standard libraries; TypeScript's `lib.es*.d.ts`, read from the `typescript`
  package or its installed platform package), the direct dependencies, and development
  `@types/*` packages with the type packages they depend on. The output lists each set's API
  count under `library_sets`, and what is not covered under `library_uncovered`, such as
  JavaScript built-ins in a repository with no `typescript` package.
- The agent dir is `PI_CODING_AGENT_DIR`, else `~/.omp/agent`. Nothing is written into the
  repository.
- Run it once per machine, then once per repository at onboarding, after its declared
  dependencies are installed: the dependency API sets are read from the installed packages.
- Exit 0 on success; 1 with a `DUPLICATION.code-index` finding (digest mismatch, a declared
  dependency not installed, an unreadable tree); 2 on a usage error.
- Without it, the proposers fail. The home-folder failure is recorded in the structure-naming judgment's
  errors. The duplication failure holds the PR once a duplication decision is enforced; in shadow
  mode it holds nothing, and the owner is told once per PR head.
