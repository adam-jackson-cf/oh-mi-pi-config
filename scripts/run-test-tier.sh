#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: %s t1|t2 [--framework bun|pytest] [--coverage DIR]\n' "$0"
}

tier="${1:-}"
case "$tier" in
  t1 | t2) shift ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
frameworks=(bun pytest)
coverage=""
while [[ -n "${1+set}" ]]; do
  case "$1" in
    --framework)
      case "${2:-}" in
        bun | pytest) frameworks=("$2") ;;
        *)
          usage >&2
          exit 2
          ;;
      esac
      shift
      ;;
    --coverage)
      coverage="${2:-}"
      if [[ -z "$coverage" ]]; then
        usage >&2
        exit 2
      fi
      shift
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
unset "${!GIT_@}"
if [[ "$tier" == t2 ]] && command -v go >/dev/null; then
  go_root="$(go env GOROOT)"
  if [[ -n "$go_root" ]]; then
    export PATH="$go_root/bin:$PATH"
  fi
fi
scratch="$(mktemp -d)"
runner_pids=()

# shellcheck disable=SC2329
cleanup() {
  trap '' INT TERM
  set +u
  local pid attempt latest="$!"
  # Include a runner if a signal arrived between launching it and recording its PID.
  if [[ -n "$latest" && " ${runner_pids[*]} " != *" $latest "* ]]; then
    runner_pids+=("$latest")
  fi
  # Each T2 runner leads a process group that also contains its workers.
  for pid in "${runner_pids[@]}"; do
    kill -TERM -- "-$pid" 2>/dev/null || true
  done
  for pid in "${runner_pids[@]}"; do
    for ((attempt = 0; attempt < 20; attempt++)); do
      kill -0 -- "-$pid" 2>/dev/null || break
      sleep 0.05
    done
    kill -KILL -- "-$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  done
  rm -rf "$scratch"
}

trap 'cleanup' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
preload="$repo_root/agent/extensions/agent-rails/engine/guardrails/commands/adapters/bun_test/preload.ts"

run_bun() {
  local args=() file file_tier
  local entry="$scratch/bun-$tier.preload.mjs"
  uv run --locked python - "$preload" "$tier" "$scratch/bun-$tier.journal.jsonl" >"$entry" <<'EOF'
import json
import pathlib
import sys

settings = {"mode": "run", "tier": sys.argv[2], "journal": sys.argv[3]}
print(f"import {{ start }} from {json.dumps(pathlib.Path(sys.argv[1]).as_uri())};")
print(f"start({json.dumps(settings)});")
EOF
  # Seam tests spend much of their time waiting on real subprocesses. Give each file an
  # isolated worker and allow up to 60 seconds per test on slower machines.
  if [[ "$tier" == t2 ]]; then
    args+=(--timeout 60000 "--parallel=$1")
  fi
  args+=(--preload "$entry")
  git ls-files -z -co --exclude-standard -- 'tests/*.test.ts' >"$scratch/bun-files"
  while IFS= read -r -d '' file; do
    case "$file" in
      *-seams.test.ts) file_tier=t2 ;;
      *) file_tier=t1 ;;
    esac
    if [[ "$file_tier" == "$tier" ]]; then
      args+=("./$file")
    fi
  done <"$scratch/bun-files"
  if [[ -n "$coverage" ]]; then
    args=(--coverage --coverage-reporter=lcov "--coverage-dir=$coverage/bun-$tier" "${args[@]}")
    NODE_V8_COVERAGE="$coverage/node" exec bun test "${args[@]}"
  else
    exec bun test "${args[@]}"
  fi
}

run_pytest() {
  local args=(-p no:cacheprovider)
  local status=0
  uv run --locked pytest -p no:cacheprovider -q --collect-only \
    -m '(not fast and not seam) or (fast and seam)' >"$scratch/markers.txt" || status=$?
  if ((status != 5)); then
    cat "$scratch/markers.txt" >&2
    printf 'These pytest tests need exactly one tier marker, fast or seam.\n' >&2
    exit 1
  fi
  if [[ "$tier" == t1 ]]; then
    args+=(-p guardrails.commands.adapters.pytest.plugin '--guardrails-guard=fast-tier,user-data' -m fast)
  else
    # --durations names the slowest seams, so gate-time growth is traceable from the job log.
    args+=(-p guardrails.commands.adapters.pytest.plugin '--guardrails-guard=user-data' -m seam -n "$1" --durations=25)
  fi
  if [[ -n "$coverage" ]]; then
    COVERAGE_FILE="$coverage/python.coverage" exec uv run --locked pytest "${args[@]}" \
      --cov --cov-append --cov-report=
  else
    exec uv run --locked pytest "${args[@]}"
  fi
}

run_framework() {
  local framework="$1"
  shift
  case "$framework" in
    bun) run_bun "$@" ;;
    pytest) run_pytest "$@" ;;
  esac
}

start_runner() {
  (
    set +m
    "$@"
  ) &
  runner_pids+=("$!")
}

wait_for_runner() {
  local result=0
  wait "$1" || result=$?
  if ((tier_status == 0)); then
    tier_status="$result"
  fi
}

if [[ "$tier" == t1 ]]; then
  for framework in "${frameworks[@]}"; do
    (run_framework "$framework")
  done
  exit 0
fi

cpus="$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || printf '1\n')"
tier_status=0
# Bash job control creates separate process groups on both macOS and Linux.
set -m
if ((${#frameworks[@]} == 2 && cpus > 1)); then
  bun_workers=$((cpus / 2))
  pytest_workers=$((cpus - bun_workers))
  start_runner run_bun "$bun_workers"
  start_runner run_pytest "$pytest_workers"
  for pid in "${runner_pids[@]}"; do
    wait_for_runner "$pid"
  done
else
  for framework in "${frameworks[@]}"; do
    start_runner run_framework "$framework" "$cpus"
    wait_for_runner "$!"
  done
fi
exit "$tier_status"
