import json
import os
import runpy
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
from _subprocess import run_text

pytestmark = pytest.mark.seam

EXPERIMENTS = (
    Path(__file__).resolve().parents[1] / "agent/skills/omp-config-optimise/experiments"
)
PROCESS_TIMEOUT = 120

FAKE_OMP = """import json, os, pathlib, sys
args = sys.argv[1:]
if args[:2] == ["config", "list"]:
    print(json.dumps({"find.enabled": {"value": "auto"}, "modelRoles": {"value": {"judge": "j"}}}))
    sys.exit(0)
cwd = pathlib.Path(args[args.index("--cwd") + 1])
(cwd / "notes.txt").write_text("outside the allowed paths")
reply = os.environ.get("FAKE_REPLY", "done")
event = {"type": "message_end", "message": {"role": "assistant", "provider": "openai-codex",
    "model": "gpt-6-sol", "stopReason": "stop", "usage": {"input": 10, "output": 5, "cost": {"total": 0.1}},
    "content": [{"type": "text", "text": reply}]}}
print(json.dumps(event))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def fake_path(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    omp = bin_dir / "omp"
    recorder = bin_dir / "fake_omp.py"
    recorder.write_text(FAKE_OMP)
    omp.write_text(
        "#!/bin/sh\n"
        "unset COVERAGE_PROCESS_START COVERAGE_FILE COVERAGE_PROCESS_CONFIG\n"
        f'exec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} "$@"\n'
    )
    omp.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}


EXPERIMENT_ENTRY = """
import os, pathlib, runpy, sys

# The experiment entry point is measured. Its fixture checkers and fake omp are not.
for name in ("COVERAGE_PROCESS_START", "COVERAGE_FILE", "COVERAGE_PROCESS_CONFIG"):
    os.environ.pop(name, None)

path, workspace, *args = sys.argv[1:]
sys.path.insert(0, str(pathlib.Path(path).parent))
sys.argv = [path, *args]
main = runpy.run_path(path)["main"]
main.__globals__["WORKSPACES"] = pathlib.Path(workspace)
main()
"""


def run_experiment(
    tmp_path: Path, relative: str, *args: str, env: dict[str, str]
) -> str:
    with tempfile.TemporaryDirectory(prefix="workspace-", dir=tmp_path) as workspace:
        result = run_text(
            [
                sys.executable,
                "-c",
                EXPERIMENT_ENTRY,
                str(EXPERIMENTS / relative),
                workspace,
                *args,
            ],
            env=env,
            timeout=PROCESS_TIMEOUT,
        )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.fixture
def unmeasured_fixture_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("COVERAGE_PROCESS_START", "COVERAGE_FILE", "COVERAGE_PROCESS_CONFIG"):
        monkeypatch.delenv(name, raising=False)


def records(out: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()
    ]


@pytest.mark.usefixtures("unmeasured_fixture_commands")
def test_frozen_effort_fixture_fails_before_and_passes_after_its_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = EXPERIMENTS / "fixed-plan-effort"
    (tmp_path / "py-score-summary").symlink_to(directory / "fixtures/py-score-summary")
    main = runpy.run_path(str(directory / "validate_fixtures.py"))["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", tmp_path)
    assert main() == 0
    out = capsys.readouterr().out
    assert "py-score-summary" in out
    assert out.count("PASS") == 1


@pytest.mark.usefixtures("unmeasured_fixture_commands")
def test_frozen_review_fixture_detects_the_seeded_mutation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = EXPERIMENTS / "review-detection"
    monkeypatch.syspath_prepend(str(directory))
    main = runpy.run_path(str(directory / "validate_cases.py"))["main"]
    [case] = [case for case in main.__globals__["CASES"] if case.id == "inventory-m1"]
    monkeypatch.setitem(main.__globals__, "CASES", [case])
    assert main() == 0
    out = capsys.readouterr().out
    assert "inventory-m1" in out
    assert out.count("PASS") == 1 + len(case.mutations)
    assert all(line.split()[2] == "PASS" for line in out.splitlines())


def test_real_case_mining_blames_fix_hunks_and_rebuilds_the_introducing_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = EXPERIMENTS / "review-detection"
    monkeypatch.syspath_prepend(str(directory))
    repo = tmp_path / "repo"
    repo.mkdir()
    module = runpy.run_path(str(directory / "real_cases.py"))
    real_git = module["git"]

    def git(*args: str, cwd: Path = repo, data: bytes | None = None) -> bytes:
        return real_git(*args, cwd=cwd, data=data)  # type: ignore[no-any-return]

    monkeypatch.setitem(module["mine"].__globals__, "git", git)
    git("init", "-q")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    code = repo / "core.py"
    code.write_text("value = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")
    code.write_text("value = 0\n")
    git("commit", "-qam", "feat: add a defect")
    intro = git("rev-parse", "--short=7", "HEAD").decode().strip()
    code.write_text("value = 2\n# fixed\n")
    git("commit", "-qam", "fix: restore a nonzero value")
    fix = git("rev-parse", "--short=7", "HEAD").decode().strip()
    [candidate] = module["mine"]("2000-01-01")
    assert candidate == {
        "intro": intro,
        "subject": "feat: add a defect",
        "defects": [
            {
                "fix": fix,
                "fixSubject": "fix: restore a nonzero value",
                "file": "core.py",
                "start": 1,
                "end": 1,
            }
        ],
    }
    [defect] = candidate["defects"]
    case = module["RealCase"](
        "case-1", intro, candidate["subject"], ({"id": "d1", **defect},)
    )
    workspace = tmp_path / "workspace"
    assert module["build_workspace"](case, workspace)["d1"]["start"] == 1
    assert git("show", "HEAD:core.py", cwd=workspace) == b"value = 1\n"
    assert (workspace / "core.py").read_text() == "value = 0\n"


def test_a_trial_scores_the_workspace_and_flags_paths_outside_the_plan(
    tmp_path: Path,
) -> None:
    out = tmp_path / "out"
    printed = run_experiment(
        tmp_path,
        "fixed-plan-effort/run_trials.py",
        "--model",
        "openai-codex/gpt-6-luna",
        "--arm",
        "A-low=low@priority",
        "--reps",
        "1",
        "--fixtures",
        "py-score-summary",
        "--out",
        str(out),
        env=fake_path(tmp_path),
    )
    [row] = records(out)
    assert json.loads(printed)["fixture"] == "py-score-summary"
    assert row["tier"] == "priority"
    assert row["scopeViolations"] == ["notes.txt"]
    assert row["checkPassed"] is False
    assert (row["testsPassed"], row["testsTotal"]) == (2, 7)
    assert row["findAvailable"] is True
    assert row["finalText"] == "done"
    assert (out / "runs" / str(row["runId"]) / "diff.patch").exists()


def test_review_trials_record_failures_and_rerun_them(
    tmp_path: Path,
) -> None:
    out = tmp_path / "out"
    env = fake_path(tmp_path)
    arguments = [
        "review-detection/run_reviews.py",
        "--arm",
        "G-high=openai-codex/gpt-6-sol:high",
        "--cases",
        "inventory-m1",
        "--reps",
        "1",
        "--out",
        str(out),
    ]
    run_experiment(tmp_path, *arguments, env={**env, "FAKE_EXIT": "1"})
    reply = 'Found it.\n{"findings": [{"file": "inventory/store.py", "line": 1, "step": 2, "severity": "blocking"}]}'
    run_experiment(
        tmp_path, *arguments, "--rerun-failed", env={**env, "FAKE_REPLY": reply}
    )
    first, second = records(out)
    assert first["failure"] == "exit 1"
    assert second["failure"] is None
    assert second["modifiedRepo"] is False
    assert second["findings"] == [
        {"file": "inventory/store.py", "line": 1, "step": 2, "severity": "blocking"}
    ]
    assert set(second["defects"]) == {"I-expiry-boundary", "I-low-stock"}


def test_vision_trials_score_the_last_answer_line(tmp_path: Path) -> None:
    items = tmp_path / "items"
    items.mkdir()
    (items / "chart.png").write_bytes(b"png")
    (items / "items.json").write_text(
        json.dumps([
            {
                "id": "chart-01",
                "image": "chart.png",
                "question": "q?",
                "answer": "R1,C2",
            }
        ])
    )
    out = tmp_path / "out"
    run_experiment(
        tmp_path,
        "vision-reading/run_vision.py",
        "--items",
        str(items),
        "--arm",
        "G=openai-codex/gpt-6-sol:low",
        "--reps",
        "1",
        "--out",
        str(out),
        env={**fake_path(tmp_path), "FAKE_REPLY": "Reading it.\nANSWER: r1, c2"},
    )
    [row] = records(out)
    assert (row["given"], row["correct"]) == ("r1, c2", True)
