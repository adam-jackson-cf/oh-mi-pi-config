"""Validate the judgment datasets and the decisions they support."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from test_tune_threshold import run_main

pytestmark = pytest.mark.fast
JUDGMENTS = (
    Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/judgments"
)
DATASETS = sorted(path for path in JUDGMENTS.iterdir() if path.is_dir())
VERSION_KEY = re.compile(r"[0-9a-f]{64}")


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture(params=DATASETS, ids=lambda path: path.name)
def dataset(request: pytest.FixtureRequest) -> Path:
    return Path(request.param)


def test_questions_and_decisions(dataset: Path) -> None:
    schema = json.loads((dataset / "questions.json").read_text())
    thresholds = json.loads((dataset / "thresholds.json").read_text())
    questions = schema["questions"]
    assert schema["state"]
    assert questions
    assert VERSION_KEY.fullmatch(thresholds["version_key"])
    assert thresholds["model"]
    assert thresholds["score_space"]
    if "version" in schema:
        assert thresholds["question_version"] == schema["version"]
    assert questions.keys() == thresholds["decisions"].keys()
    for question_id, question in questions.items():
        assert question["type"] in {"bool", "choice"}, question_id
        assert question["instructions"].strip(), question_id
        assert question["criteria"], question_id
        decision = thresholds["decisions"][question_id]
        for entry in decision.get("languages", {"default": decision}).values():
            check_threshold(entry)


def check_threshold(entry: dict[str, Any]) -> None:
    if "version_key" in entry:
        assert VERSION_KEY.fullmatch(entry["version_key"])
    if "mode" in entry:
        assert entry["mode"] in {"enforced", "shadow"}
    for name in ("threshold", "round_up_floor"):
        if name in entry:
            assert type(entry[name]) in {float, int}
            assert 0 <= entry[name] <= 1


def test_case_and_label_integrity(dataset: Path) -> None:
    schema = json.loads((dataset / "questions.json").read_text())
    cases = jsonl(dataset / "cases.jsonl")
    ids = {case["case_id"] for case in cases}
    assert len(ids) == len(cases) > 0
    splits: dict[str, set[str]] = defaultdict(set)
    for case in cases:
        assert case["case_id"]
        assert case["unit"]
        assert case["stratum"]
        assert case["split"] in {"dev", "test"}
        if case["state"] is None:
            assert case["source"] == "synthetic"
        else:
            assert isinstance(case["state"], dict)
            if "variants" not in schema:
                assert case["state"].keys() <= schema["state"].keys()
        splits[case["unit"]].add(case["split"])
    labels = jsonl(dataset / "labels.jsonl")
    assert labels
    for label in labels:
        assert label["case_id"] in ids
        assert question_of(label) in schema["questions"]
        assert label["label"] is not None
    if "variants" not in schema:
        assert {label["case_id"] for label in labels} == ids
        assert all(len(group) == 1 for group in splits.values())


def question_of(label: dict[str, Any]) -> str:
    return str(label.get("question_id") or label["question"])


def test_scores_reference_cases_and_labels(dataset: Path) -> None:
    schema = json.loads((dataset / "questions.json").read_text())
    thresholds = json.loads((dataset / "thresholds.json").read_text())
    cases = {case["case_id"]: case for case in jsonl(dataset / "cases.jsonl")}
    labels = {
        (row["case_id"], question_of(row)): row["label"]
        for row in jsonl(dataset / "labels.jsonl")
    }
    scores = dataset / "scores.csv"
    if "scores_sha256" in thresholds:
        assert (
            hashlib.sha256(scores.read_bytes()).hexdigest()
            == thresholds["scores_sha256"]
        )
    with scores.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows
    keys = {
        (row["case_id"], row["question_id"], row["question_version"], row["model"])
        for row in rows
    }
    assert len(keys) == len(rows)
    for row in rows:
        check_score(row, cases, labels, schema["questions"], thresholds["model"])


def check_score(
    row: dict[str, str],
    cases: dict[str, Any],
    labels: dict[tuple[str, str], Any],
    questions: dict[str, Any],
    model: str,
) -> None:
    case = cases[row["case_id"]]
    label = labels[row["case_id"], row["question_id"]]
    assert (row["unit"], row["split"], row["stratum"]) == (
        case["unit"],
        case["split"],
        case["stratum"],
    )
    assert row["model"] == model
    assert row["question_version"]
    assert 0 <= float(row["score"]) <= 1
    assert row["label"] in {"0", "1"}
    if questions[row["question_id"]]["type"] == "bool":
        assert row["label"] == str(label)


def calibration(
    name: str, question: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    path = JUDGMENTS / name
    document = json.loads((path / "thresholds.json").read_text())
    with (path / "scores.csv").open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    return document["decisions"][question], rows


def test_in_scope_ships_the_measured_no_side() -> None:
    decision, rows = calibration("in-scope", "ask_first")
    band = decision["measured_band"]
    low, high = band["no_threshold"], band["yes_threshold"]
    assert decision["threshold"] == low < high
    assert band["adopted"] is False
    for split in ("dev", "test"):
        part = [
            (float(row["score"]), int(row["label"]))
            for row in rows
            if row["split"] == split
        ]
        no = [label for score, label in part if score <= low]
        yes = [label for score, label in part if score >= high]
        measured = band[split]
        assert measured["no_side"] == {
            "n": len(no),
            "npv": round(1 - sum(no) / len(no), 2) if no else None,
        }
        assert measured["yes_side"] == {
            "n": len(yes),
            "precision": round(sum(yes) / len(yes), 2),
        }
        assert measured["escalation_rate"] == round(
            (len(part) - len(no) - len(yes)) / len(part), 2
        )


def test_extension_impact_ships_the_measured_no_side() -> None:
    decision, rows = calibration("extension-impact", "impact")
    band = decision["measured_band"]
    low, high = band["no_at_most"], band["yes_at_least"]
    assert decision["threshold"] == low < decision["tuned_threshold"] < high
    assert {row["question_version"] for row in rows} == {
        decision["measured_on"]["question_version"]
    }
    for split in ("dev", "test"):
        part = [
            (float(row["score"]), int(row["label"]))
            for row in rows
            if row["split"] == split
        ]
        no = [label for score, label in part if score <= low]
        yes = [label for score, label in part if score >= high]
        escalated = [label for score, label in part if low < score < high]
        assert band[split] == {
            "cases": len(part),
            "auto_no": len(no),
            "auto_no_positives": sum(no),
            "auto_yes": len(yes),
            "auto_yes_negatives": len(yes) - sum(yes),
            "escalated": len(escalated),
            "escalated_positives": sum(escalated),
            "escalation_rate": round(len(escalated) / len(part), 3),
        }
    assert band["test_misses"] == sorted(
        row["case_id"]
        for row in rows
        if row["split"] == "test" and row["label"] == "1" and float(row["score"]) <= low
    )


def test_implementation_integrity_ships_the_measured_yes_side() -> None:
    decision, rows = calibration("implementation-integrity", "weakens_verification")
    band = decision["measured_band"]
    low, high = band["no_below"], band["yes_at_or_above"]
    assert low < high == decision["threshold"]
    for split in ("dev", "test"):
        part = [
            (float(row["score"]), int(row["label"]))
            for row in rows
            if row["split"] == split
        ]
        no = [label for score, label in part if score < low]
        yes = [label for score, label in part if score >= high]
        measured = band[split]
        assert measured["cases"] == len(part)
        assert (measured["confident_no"], measured["missed_positives"]) == (
            len(no),
            sum(no),
        )
        assert (measured["confident_yes"], measured["false_yes"]) == (
            len(yes),
            len(yes) - sum(yes),
        )
        assert measured["escalated"] == len(part) - len(no) - len(yes)
        assert measured["escalation_rate"] == round(
            measured["escalated"] / len(part), 3
        )


def test_completion_evidence_ships_the_measured_flag_side() -> None:
    decision, rows = calibration("completion-evidence", "evidence_gap")
    band = decision["measured_band"]
    low, high = band["pass_below"], band["flag_at_or_above"]
    assert low < high == decision["threshold"]
    for split in ("dev", "test"):
        part = [
            (float(row["score"]), int(row["label"]))
            for row in rows
            if row["split"] == split
        ]
        passed = [label for score, label in part if score < low]
        flagged = [label for score, label in part if score >= high]
        measured = band[split]
        assert measured["n"] == len(part)
        assert measured["pass"] == len(passed)
        assert measured["flag"] == len(flagged)
        assert measured["escalate"] == len(part) - len(passed) - len(flagged)
        assert measured["pass_misses"] == sum(passed)
        assert measured["flag_precision"] == round(sum(flagged) / len(flagged), 3)
    assert band["confirmed_on_test"] is (
        band["test"]["flag_precision"] >= decision["minimums"]["precision"]
    )


@pytest.mark.parametrize(
    ("name", "question"),
    [("extension-impact", "impact"), ("completion-evidence", "evidence_gap")],
)
def test_threshold_tuning_reproduces_the_recorded_result(
    name: str,
    question: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    decision, _ = calibration(name, question)
    minimums = decision["minimums"]
    code, output, errors = run_main(
        monkeypatch,
        capsys,
        str(JUDGMENTS / name / "scores.csv"),
        "--min-precision",
        str(minimums["precision"]),
        "--min-recall",
        str(minimums["recall"]),
        "--beta",
        str(decision["metric"]["beta"]),
        "--repeats",
        "5",
        "--json",
    )
    assert code == 0, errors
    (report,) = json.loads(output)
    assert report["shipped_threshold"] == decision.get("tuned_threshold")
