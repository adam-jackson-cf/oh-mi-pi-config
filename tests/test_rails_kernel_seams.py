import contextlib
import io
import json
import os
import re
import runpy
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from test_agentrails_fixture import config, write_config
from test_decision_store import (
    no_unclosed_connections as no_unclosed_connections,
)
from test_rails_kernel import rails_kernel

from guardrails.host.process import run_text

# A sqlite3 connection left open fails the test where it is freed, and the guard fixture finds the rest.
pytestmark = [
    pytest.mark.seam,
    pytest.mark.filterwarnings("error::ResourceWarning"),
    pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning"),
]


@pytest.fixture(autouse=True)
def isolated_decision_store(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every test writes the decision store under a temporary agent dir, never the real one."""
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path_factory.mktemp("agent")))


ORIGIN = "https://github.com/Example-Owner/Example-Repo.git"


RED_AT_BASE = "from pathlib import Path\nassert Path('value').read_text() == 'fixed', 'expected fixed'\n"


MAP_PATH = "docs/features"


MAPPED = [
    "proof.py",
    "-proof",
    "second.py",
    "later.py",
    "journey.py",
    *(f"proof{n}.py" for n in range(17)),
]


def git(repo: Path, *args: str) -> str:
    return run_text(
        ["git", "-C", str(repo), *args], timeout=60, check=True
    ).stdout.strip()


class RunCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def test_run_check_strips_harness_variables_from_repo_commands(self) -> None:
        probe = [
            sys.executable,
            "-c",
            "import os; print(repr(os.environ.get('AGENT')), "
            "repr(os.environ.get('UV_PROJECT_ENVIRONMENT')), os.environ.get('KEEP'))",
        ]
        with patch.dict(
            os.environ,
            {
                "AGENT": "1",
                "UV_PROJECT_ENVIRONMENT": "/harness/.venv-engine",
                "KEEP": "kept",
            },
        ):
            ok, out = rails_kernel.run_check(probe, self.tmp)
            assert os.environ["AGENT"] == "1", (
                "the harness's own environment is unchanged"
            )
        assert ok
        assert out.strip() == "None None kept"

    def test_run_check_stdout_only_preserves_failure_diagnostics(self) -> None:
        for code in (0, 1):
            with self.subTest(code=code):
                cmd = [
                    sys.executable,
                    "-c",
                    f"import sys; print('data'); print('status', file=sys.stderr); sys.exit({code})",
                ]
                ok, output = rails_kernel.run_check(cmd, self.tmp, stdout_only=True)
                assert ok == (code == 0)
                assert output == ("data\n" if ok else "data\nstatus\n")
        assert rails_kernel.run_check(cmd, self.tmp) == (False, "data\nstatus\n")


DECIDE = (
    Path(__file__).resolve().parents[1] / "agent/extensions/agent-rails/lib/decide.py"
)


class JudgmentConfigTests(unittest.TestCase):
    """The repo config a cwd resolves to (judgment_config) and the rail entry, lib/decide.py,
    which runs the registry bridge under it."""

    def setUp(self) -> None:
        environment = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("GIT_") and k != "TYPESAFE_BASE_URL"
        }
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        env = patch.dict(os.environ, environment, clear=True)
        env.start()
        self.addCleanup(env.stop)
        scratch = tempfile.TemporaryDirectory(prefix="omp-judgment-config-")
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "judgment@example.test")
        git(self.repo, "config", "user.name", "Judgment Test")
        git(self.repo, "remote", "add", "origin", ORIGIN)
        git(self.repo, "commit", "--allow-empty", "-qm", "base")
        self.main = runpy.run_path(str(DECIDE))["main"]

    def bridge(self, cwd: Path, *argv: str) -> tuple[int, Any]:
        out = io.StringIO()
        with contextlib.chdir(cwd), patch("sys.stdout", out):
            code = self.main(list(argv))
        return code, json.loads(out.getvalue())

    def store(self, sql: str) -> list[dict[str, Any]]:
        path = Path(os.environ["PI_CODING_AGENT_DIR"]) / "agent-rails/agent-rails.db"
        with closing(sqlite3.connect(path)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql)]

    def test_rail_entry_runs_the_registry_of_the_shipped_judgments(self) -> None:
        for name, question in (
            ("extension-impact", "impact"),
            ("in-scope", "ask_first"),
            ("implementation-integrity", "weakens_verification"),
            ("completion-evidence", "evidence_gap"),
        ):
            with self.subTest(name=name):
                code, asked = self.bridge(self.tmp, "questions", name)
                assert code == 0
                assert asked["model"] == "typesafe/jev-1.14.0"
                assert list(asked["questions"]) == [question]
                thresholds = json.loads(
                    (
                        DECIDE.parents[1] / "judgments" / name / "thresholds.json"
                    ).read_text()
                )
                assert thresholds["wired"] is True
                wiring = thresholds.get("wiring") or thresholds["framing"]["wiring"]
                assert "enforced from the start" in wiring
                assert "not wired" not in json.dumps(thresholds)

    def test_an_unconfigured_cwd_uses_global_modes(self) -> None:
        bare = self.tmp / "bare.git"
        git(self.tmp, "init", "-q", "--bare", str(bare))
        for cwd in (self.tmp, self.repo, bare):
            with self.subTest(cwd=cwd.name):
                assert rails_kernel.judgment_config(cwd) is None
                code, asked = self.bridge(cwd, "questions", "implementation-integrity")
                assert (code, list(asked["questions"])) == (0, ["weakens_verification"])

    def test_a_worktree_cwd_resolves_the_main_checkout_overrides(self) -> None:
        overrides = {
            "implementation-integrity/weakens_verification": {"enabled": False},
            "completion-evidence/evidence_gap": {"enabled": True, "mode": "shadow"},
        }
        write_config(self.repo, config(judgments=overrides))
        linked = self.tmp / "linked"
        git(self.repo, "worktree", "add", "-qb", "linked", str(linked))
        self.addCleanup(git, self.repo, "worktree", "remove", "--force", str(linked))
        resolved = rails_kernel.judgment_config(linked)
        assert resolved is not None
        assert resolved["judgments"] == overrides
        assert self.bridge(linked, "questions", "implementation-integrity") == (
            0,
            {"judgment": "implementation-integrity", "off": True},
        )
        request = self.tmp / "request.json"
        request.write_text(
            json.dumps({
                "state": {"work_request": {"title": "x"}},
                "answers": {"evidence_gap": {"type": "bool", "bool": 0.95}},
                "model": rails_kernel.load_judgment("completion-evidence").model,
                "context": {"trigger": "pr", "repo": "example-owner/example-repo"},
            })
        )
        code, record = self.bridge(
            linked, "record", "completion-evidence", str(request)
        )
        assert code == 0, record
        assert (record["outcomes"], record["modes"]) == (
            {"evidence_gap": "yes"},
            {"evidence_gap": "shadow"},
        )
        assert [
            row["mode"]
            for row in self.store(
                "SELECT mode FROM decisions WHERE judgment = 'completion-evidence'"
            )
        ] == ["shadow"]
        assert [
            row["mode"]
            for row in self.store(
                "SELECT mode FROM questions WHERE judgment = 'completion-evidence'"
            )
        ] == ["enforced"], "the questions table keeps the global mode"

    def test_an_invalid_config_refuses_instead_of_falling_back(self) -> None:
        path = write_config(self.repo, config())
        path.write_text("{")
        with pytest.raises(
            rails_kernel.RailsKernelError,
            match=re.escape("(.agentrails/config.json invalid)"),
        ):
            rails_kernel.judgment_config(self.repo)
        code, refused = self.bridge(self.repo, "questions", "in-scope")
        assert code == 1
        assert "is not onboarded" in refused["error"]


PAIR_ID = "src/a.py::get_user<>src/b.py::fetch_user"


class StructureReviewCase(unittest.IsolatedAsyncioTestCase):
    """A repository with one head commit, the structure judgment and stubbed proposers."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="omp-structure-test-")
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "structure@example.test")
        git(self.repo, "config", "user.name", "Structure Test")
        git(self.repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
        (self.repo / "src").mkdir()
        (self.repo / "src/__init__.py").write_text("")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "--allow-empty", "-qm", "base")
        self.parent = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "src/orders").mkdir()
        (self.repo / "src/orders/api.py").write_text("ORDER_LIMIT = 10\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "head")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.judgment = rails_kernel._structure_judgment()
        self.questions, self.thresholds = (
            self.judgment.questions,
            self.judgment.thresholds,
        )
        self.calls: list[Any] = []
        agent = tempfile.TemporaryDirectory(prefix="omp-structure-agent-")
        self.addCleanup(agent.cleanup)
        self.agent = Path(agent.name)
        self.judge_role = self.judgment.model
        self.kinds: list[dict[str, Any]] = [
            {
                "path": "src/models/order.py",
                "language": "python",
                "state": {"file": {}, "folder": "src/models", "importers": []},
            }
        ]
        self.pairs: list[dict[str, Any]] = [
            {
                "id": PAIR_ID,
                "language": "python",
                "proposer_score": 0.5,
                "state": {"first": {"name": "x"}, "second": {"name": "y"}},
            }
        ]
        self.consumers: list[dict[str, Any]] = [
            {
                "path": "src/orders/dash.py",
                "language": "python",
                "state": {"file": {}, "package": {}},
            }
        ]
        # No home-folder candidates unless a test proposes one.
        self.homes: list[dict[str, Any]] = []

    async def review(
        self,
        *,
        score: float = 0.9,
        error: Exception | None = None,
        post_error: Exception | None = None,
    ) -> Any:
        from types import SimpleNamespace

        calls = self.calls

        def answer(questions: dict[str, Any]) -> dict[str, Any]:
            ident = next(iter(questions))
            if questions[ident]["type"] == "bool":
                return {ident: {"bool": score}}
            options = list(questions[ident]["criteria"])
            rest = (1 - score) / (len(options) - 1) if score == score else score
            return {
                ident: {
                    "probabilities": {
                        option: score if option == "finished_tool" else rest
                        for option in options
                    }
                }
            }

        def judge_batch(states: Any, questions: Any, **kwargs: Any) -> Any:
            calls.append((states, questions))

            class Batch:
                async def drain_iter(self) -> Any:
                    for key in states:
                        yield (
                            key,
                            SimpleNamespace(
                                ok=error is None,
                                error=str(error),
                                answers=None if error else answer(questions),
                            ),
                        )

                def close(self) -> None:
                    calls.append("closed")

            return Batch()

        with (
            patch.object(
                rails_kernel, "_structure_judgment", return_value=self.judgment
            ),
            patch.object(
                rails_kernel, "_configured_judge_model", return_value=self.judge_role
            ),
            patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.agent)}),
            patch.object(rails_kernel, "_kind_candidates", return_value=self.kinds),
            patch.object(rails_kernel, "_name_pairs", return_value=self.pairs),
            patch.object(
                rails_kernel, "_consumer_candidates", return_value=self.consumers
            ),
            patch.object(rails_kernel, "_home_candidates", return_value=self.homes),
            patch.object(rails_kernel, "judge_batch", judge_batch, create=True),
            patch.object(
                rails_kernel,
                "_post_structure_comment",
                side_effect=post_error,
                return_value="https://example.test/comment",
            ) as post,
        ):
            result = await rails_kernel.structure_review(
                self.repo, self.parent, self.head, target_ref=self.parent
            )
        post.assert_called_once()
        saved = json.loads(
            (
                rails_kernel._git_common_dir(self.repo)
                / "omp-structure"
                / f"{self.head}.json"
            ).read_text()
        )
        assert saved == result
        return result

    def logged(self) -> list[dict[str, Any]]:
        with closing(
            sqlite3.connect(self.agent / "agent-rails/agent-rails.db")
        ) as store:
            store.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in store.execute("SELECT * FROM decisions ORDER BY rowid")
            ]

    def python(self, ident: str) -> dict[str, Any]:
        """The Python settings of a structure question, which the Python proposals use."""
        settings: dict[str, Any] = self.judgment.decisions[ident]["languages"]["python"]
        return settings

    def shadow(self, *idents: str) -> None:
        for ident in idents:
            self.python(ident).update(mode="shadow", shadow_exit={"labelled_flags": 10})

    def enforce(self, ident: str) -> None:
        self.python(ident)["mode"] = "enforced"
        self.python(ident).pop("shadow_exit", None)


class StructureReviewTests(StructureReviewCase):
    async def test_every_enforced_structure_finding_blocks(
        self,
    ) -> None:
        result = await self.review()
        assert (result["status"], result["halt"], result["head"]) == (
            "blocked",
            True,
            self.head,
        )
        assert {(item["question"], item["mode"]) for item in result["findings"]} == {
            (rails_kernel.KIND_QUESTION, "shadow"),
            (rails_kernel.PAIR_QUESTION, "enforced"),
            (rails_kernel.CONSUMER_QUESTION, "shadow"),
        }
        assert len(result["pairs"][PAIR_ID]["digest"]) == 64
        assert "units" not in result
        assert result["thresholds"] == self.thresholds
        comment = rails_kernel._structure_comment(result)
        assert "raw judgment probabilities" in comment
        assert "Every enforced finding blocks merge" in comment
        assert comment.count("(shadow, not blocking)") == 2
        logged = self.logged()
        assert {
            (row["question"], row["outcome"], row["mode"], row["trigger"], row["item"])
            for row in logged
        } == {
            (rails_kernel.KIND_QUESTION, "flag", "shadow", "pr", "src/models/order.py"),
            (rails_kernel.PAIR_QUESTION, "flag", "enforced", "pr", PAIR_ID),
            (
                rails_kernel.CONSUMER_QUESTION,
                "flag",
                "shadow",
                "pr",
                "src/orders/dash.py",
            ),
        }
        assert {(row["repo"], row["commit_sha"]) for row in logged} == {
            ("owner/repo", self.head)
        }

    async def test_shadow_findings_are_reported_and_logged_but_never_block(
        self,
    ) -> None:
        self.shadow(rails_kernel.PAIR_QUESTION, rails_kernel.CONSUMER_QUESTION)
        result = await self.review()
        assert (result["status"], result["halt"]) == ("pass", False)
        assert {item["mode"] for item in result["findings"]} == {"shadow"}
        comment = rails_kernel._structure_comment(result)
        assert comment.count("(shadow, not blocking)") == 3
        assert "**Blocked:**" not in comment
        assert {(row["mode"], row["outcome"]) for row in self.logged()} == {
            ("shadow", "flag")
        }
        self.enforce(rails_kernel.PAIR_QUESTION)
        mixed = await self.review()
        assert (mixed["status"], mixed["halt"]) == ("blocked", True)
        assert [
            item["question"] for item in mixed["findings"] if item["mode"] == "enforced"
        ] == [rails_kernel.PAIR_QUESTION]

    async def test_the_repo_config_turns_questions_off_or_to_shadow(self) -> None:
        write_config(
            self.repo,
            config(
                judgments={
                    "structure-naming/technical_kind_grouping": {"enabled": False},
                    "structure-naming/same_thing": {"enabled": True, "mode": "shadow"},
                }
            ),
        )
        result = await self.review()
        asked = [list(call[1]) for call in self.calls if call != "closed"]
        assert asked == [["same_thing"], ["kind"], ["kind"]], (
            "an off question is never asked"
        )
        assert result["kind_files"] == {}
        assert (result["status"], result["halt"]) == ("pass", False)
        assert {(item["question"], item["mode"]) for item in result["findings"]} == {
            (rails_kernel.PAIR_QUESTION, "shadow"),
            (rails_kernel.CONSUMER_QUESTION, "shadow"),
        }
        assert {(row["question"], row["mode"]) for row in self.logged()} == {
            (rails_kernel.PAIR_QUESTION, "shadow"),
            (rails_kernel.CONSUMER_QUESTION, "shadow"),
        }

    async def test_scores_below_the_threshold_pass_without_findings(self) -> None:
        result = await self.review(score=0.05)
        assert not result["findings"]
        assert {
            item["outcome"]
            for group in ("kind_files", "pairs", "consumers")
            for item in result[group].values()
        } == {"no"}
        assert (result["status"], result["halt"], result["errors"]) == (
            "pass",
            False,
            [],
        )

    async def test_an_escalated_band_decision_leaves_the_review_incomplete(
        self,
    ) -> None:
        decision = self.python(rails_kernel.KIND_QUESTION)
        del decision["threshold"]
        decision.update(no_at_most=0.3, yes_at_least=0.9, fallback="backup")
        self.pairs, self.consumers = [], []
        result = await self.review(score=0.5)
        assert result["kind_files"]["src/models/order.py"]["outcome"] == "escalate"
        assert (result["status"], result["halt"]) == ("incomplete", False)
        assert any("escalated to backup" in e for e in result["errors"])

    async def test_the_inspector_route_never_serves_the_gate_judgment(self) -> None:
        with patch.dict(os.environ, {"TYPESAFE_BASE_URL": "http://127.0.0.1:8787"}):
            result = await self.review()
        assert result["status"] == "incomplete"
        assert self.calls == []
        assert any("TYPESAFE_BASE_URL" in error for error in result["errors"])

    async def test_another_judge_role_is_incomplete_and_never_judged(self) -> None:
        self.judge_role = "openrouter/typesafe/jev-1.14"
        result = await self.review()
        assert result["status"] == "incomplete"
        assert self.calls == []
        assert any("judge role is openrouter" in error for error in result["errors"])

    async def test_home_folders_ask_the_fits_gate_then_both_option_orders(
        self,
    ) -> None:
        self.kinds, self.pairs, self.consumers = [], [], []
        path = "src/orders/api.py"
        self.homes = [
            {
                "path": path,
                "language": "python",
                "state": {"file": {}, "folders": {"current": {}, "alternative": {}}},
            }
        ]
        result = await self.review(score=0.9)
        asked = [
            (sorted(call[0]), list(call[1])) for call in self.calls if call != "closed"
        ]
        assert asked == [
            ([path], [rails_kernel.HOME_FITS_QUESTION]),
            ([f"{path}##o1"], [rails_kernel.HOME_QUESTION]),
            ([f"{path}##o2"], [rails_kernel.HOME_QUESTION]),
        ]
        assert result["home_fits"][path]["outcome"] == "yes"
        assert result["home_folders"][path]["outcome"] == "no", (
            "P(alternative) of 0.1 stays below the threshold"
        )
        assert (result["status"], result["halt"], result["errors"]) == (
            "pass",
            False,
            [],
        )
        unfit = await self.review(score=0.05)
        assert unfit["home_fits"][path]["outcome"] == "no"
        assert path not in unfit["home_folders"], "no listed folder fits, so no home"

    async def test_a_finding_at_the_threshold_sets_persisted_merge_halt(self) -> None:
        self.kinds, self.consumers = [], []
        self.pairs[0]["proposer_score"] = 0.1704
        result = await self.review(score=1.0)
        assert (result["halt"], result["status"]) == (True, "blocked")
        assert {
            "item": PAIR_ID,
            "question": rails_kernel.PAIR_QUESTION,
            "language": "python",
            "mode": "enforced",
            "score": 0.1704,
            "threshold": 0.1704,
        } in result["findings"]
        below = await self.review(score=0.99)
        assert not below["halt"]

    async def test_judge_and_publication_errors_leave_the_review_incomplete(
        self,
    ) -> None:
        result = await self.review(
            error=RuntimeError("judge offline"),
            post_error=RuntimeError("comment offline"),
        )
        assert not result["halt"]
        assert result["status"] == "incomplete"
        assert not result["findings"]
        assert any("judge offline" in error for error in result["errors"])
        assert any("comment offline" in error for error in result["errors"])
        assert {(row["status"], row["error"]) for row in self.logged()} == {
            ("error", "judge offline")
        }

    async def test_invalid_answer_is_incomplete_not_clean(self) -> None:
        result = await self.review(score=float("nan"))
        assert result["status"] == "incomplete"
        assert not result["halt"]
        assert not result["findings"]

    async def test_every_proposal_question_is_asked_through_one_batch_per_order(
        self,
    ) -> None:
        await self.review()
        asked = [list(call[1]) for call in self.calls if call != "closed"]
        assert asked == [["own_capability"], ["same_thing"], ["kind"], ["kind"]]
        assert self.calls.count("closed") == 4
        assert set(self.calls[2][0]) == {PAIR_ID + "##ab", PAIR_ID + "##ba"}

    def test_proposers_use_isolated_harness_cli_and_exact_commit_range(self) -> None:
        with patch.object(
            rails_kernel, "run_check", return_value=(True, json.dumps({"pairs": []}))
        ) as run:
            assert (
                rails_kernel._name_pairs(
                    self.repo, self.parent, self.head, ("python", "typescript")
                )
                == []
            )
        argv = run.call_args.args[0]
        assert argv[:3] == [sys.executable, "-I", "-c"]
        assert "name-pairs" in argv
        assert argv[-8:] == [
            "--repo",
            str(self.repo),
            "--base",
            self.parent,
            "--head",
            self.head,
            "--languages",
            "python,typescript",
        ]
        assert run.call_args.kwargs["stdout_only"]

    def test_proposers_parse_real_stdout_without_status_line(self) -> None:
        write_config(self.repo, config())
        source = self.repo / "src/models/order.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('class Order:\n    """A customer order."""\n')
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "add order model")
        head = git(self.repo, "rev-parse", "HEAD")

        found = rails_kernel._kind_candidates(self.repo, self.parent, head, ("python",))

        assert [(item["path"], item["language"]) for item in found] == [
            ("src/models/order.py", "python")
        ]
        assert found[0]["state"]["folder"] == "src/models"

    def test_comment_updates_existing_marker_instead_of_posting_again(
        self,
    ) -> None:
        with (
            patch.object(rails_kernel, "_pr_at_head", return_value={"number": 12}),
            patch.object(rails_kernel, "_github_repo", return_value="owner/repo"),
            patch.object(
                rails_kernel,
                "_github",
                side_effect=[
                    [{"id": 7, "body": rails_kernel.STRUCTURE_MARKER}],
                    {"html_url": "https://example.test/comment"},
                ],
            ) as github,
        ):
            result = {"head": self.head, "halt": False, "findings": [], "errors": []}
            assert (
                rails_kernel._post_structure_comment(self.repo, self.head, result)
                == "https://example.test/comment"
            )
        assert "repos/owner/repo/issues/comments/7" in github.call_args.args
        assert "PATCH" in github.call_args.args


if __name__ == "__main__":
    unittest.main()
