#!/usr/bin/env bash
# Install the code index's pinned embedding model on this machine, then build a repository's index.
# Onboarding has the agent run it once per repository, which installs the model on a new machine;
# rerunning it is safe and fast.
set -euo pipefail

usage() {
  printf 'Usage: %s [--repo PATH]\n' "$0"
  printf '  Installs the pinned model into the omp agent dir; with --repo, builds the index of that repository.\n'
}

engine="$(cd "$(dirname "${BASH_SOURCE[0]}")/../engine" && pwd)"
repo=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      repo="${2:?--repo needs a path}"
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      printf 'unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# The engine's environment, at the checkout root as lib/engine-run.ts places it.
environment="$(cd "$engine/../../../.." && pwd)/.venv-engine"
guardrails() {
  UV_PROJECT_ENVIRONMENT="$environment" uv run --quiet --project "$engine" --extra index guardrails "$@"
}

guardrails code-index install-model
if [[ -n "$repo" ]]; then
  guardrails code-index --repo "$repo" warm
fi
