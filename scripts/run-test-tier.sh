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
scratch="$(mktemp -d "${TMPDIR:-/tmp}/omp-test-tier.XXXXXXXX")"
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
run_bun() {
  local args=(--preload ./tests/bun-test-preload.ts) file file_tier
  export TEST_TIER="$tier" OMP_TEST_HOME="$scratch/bun-home"
  # Seam tests spend much of their time waiting on real subprocesses. Give each file an
  # isolated worker and allow up to 60 seconds per test on slower machines.
  if [[ "$tier" == t2 ]]; then
    args+=(--timeout 60000 "--parallel=$1")
  fi
  local files=()
  git ls-files -z -co --exclude-standard -- 'tests/*.test.ts' >"$scratch/bun-files"
  while IFS= read -r -d '' file; do
    case "$file" in
      *-seams.test.ts) file_tier=t2 ;;
      *) file_tier=t1 ;;
    esac
    if [[ "$file_tier" == "$tier" ]]; then
      files+=("./$file")
    fi
  done <"$scratch/bun-files"
  if [[ -z "${files[*]-}" ]]; then
    printf 'No Bun tests found for %s.\n' "$tier" >&2
    exit 1
  fi
  args+=("${files[@]}")
  # Bun caches os.homedir() at startup, before running the preload.
  export OMP_TEST_ORIGINAL_HOME="$HOME"
  mkdir -m 700 "$OMP_TEST_HOME"
  export HOME="$OMP_TEST_HOME"
  export XDG_CONFIG_HOME="$HOME/config" XDG_DATA_HOME="$HOME/data"
  export XDG_CACHE_HOME="$HOME/cache" XDG_STATE_HOME="$HOME/state"
  mkdir -m 700 "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME"
  if [[ -n "$coverage" ]]; then
    args=(--coverage --coverage-reporter=lcov "--coverage-dir=$coverage/bun-$tier" "${args[@]}")
    NODE_V8_COVERAGE="$coverage/node" exec bun test "${args[@]}"
  else
    exec bun test "${args[@]}"
  fi
}

run_pytest() {
  export OMP_TEST_SCRATCH="$scratch"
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
    args+=(-m fast)
  else
    # --durations names the slowest seams, so gate-time growth is traceable from the job log.
    args+=(-m seam -n "$1" --durations=10)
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
