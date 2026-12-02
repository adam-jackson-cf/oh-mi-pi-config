"""The rails' eval-kernel API: the judgment registry (decide, rail_bridge),
dependency-advisory triage, structure_review() and blind labels; %load it in the OMP Python eval kernel."""

import dataclasses
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, TypeGuard
from urllib.parse import urlsplit

MAX_AGENTS = 16
CHECK_TIMEOUT = 900
# A refusal for an invalid or unresolvable .agentrails/config.json routes to onboarding.
ONBOARDING_PREREQUISITE = "ask the owner to run /agentrails onboard"
# A repository with no config (or outside a GitHub repository) does not use agent rails.
OPTED_OUT_KINDS = frozenset({"missing", "outside"})


class RailsKernelError(RuntimeError):
    pass


StrPath = str | os.PathLike[str]
# What Git, gh, a file write or an eval kernel call (agent, wait, judge) raises when
# its infrastructure fails. Each is recorded as a blocking error; any other exception is a bug and
# propagates.
INFRASTRUCTURE_ERRORS = (
    RuntimeError,
    OSError,
    ValueError,
    LookupError,
    TypeError,
    subprocess.SubprocessError,
)

# Harness variables the omp runtime exports to its tools, and the engine's environment the rails
# run the engine in (lib/engine-run.ts). Repo commands must behave as they do without the harness,
# so run_check removes them at the exec boundary.
HARNESS_ENV = ("AGENT", "UV_PROJECT_ENVIRONMENT")
# Captured at load: the eval kernel's %load sets __file__ in the shared namespace, and a later
# %load of another script would overwrite it.
_LOADED_FROM = globals().get("__file__")


def _kernel(name: str) -> Callable[..., Any]:
    """An OMP eval kernel global (agent, wait, judge, judge_batch); the kernel injects them when it %load-s this file."""
    function: object = globals().get(name)
    if not callable(function):
        raise RailsKernelError(
            f"{name}() is unavailable: %load rails_kernel.py in the OMP Python eval kernel"
        )
    return function


def _harness_root() -> Path:
    if not _LOADED_FROM:
        raise RailsKernelError(
            "cannot locate the harness: rails_kernel.py was loaded without __file__"
        )
    return Path(_LOADED_FROM).resolve().parents[4]


_STORE: list[ModuleType] = []
_REPO_CONFIG: list[ModuleType] = []
ENGINE_PATH = "agent/extensions/agent-rails/engine"
# The engine's uv environment, at the checkout root as lib/engine-run.ts places it: uv would
# otherwise create engine/.venv inside the extension's source folders. A linked engine resolves
# to the checkout it links to, so it reuses that checkout's environment.
ENGINE_ENVIRONMENT = ".venv-engine"


def _engine_environment() -> Path:
    return (_harness_root() / ENGINE_PATH).resolve().parents[3] / ENGINE_ENVIRONMENT


def _guardrails_modules(names: tuple[str, ...], purpose: str) -> list[ModuleType]:
    """guardrails modules from the harness engine; an older guardrails copy is refused."""
    engine = (_harness_root() / ENGINE_PATH).resolve()
    package = (engine / "guardrails").resolve()
    loaded = sys.modules.get("guardrails")
    if loaded is not None and not Path(loaded.__file__ or "").resolve().is_relative_to(
        package
    ):
        raise RailsKernelError(
            f"guardrails already loaded from {loaded.__file__}, not the harness engine {engine}"
        )
    sys.path.insert(0, str(engine))
    try:
        return [importlib.import_module(name) for name in names]
    except (OSError, SyntaxError, ImportError) as exc:
        raise RailsKernelError(f"cannot load the {purpose}: {exc}") from exc
    finally:
        sys.path.remove(str(engine))


def _store() -> Any:
    """guardrails' decision store module, loaded once."""
    if not _STORE:
        _STORE.extend(
            _guardrails_modules(
                ("guardrails.foundation.decision_store",), "decision store"
            )
        )
    return _STORE[0]


def _repo_config() -> Any:
    """guardrails' repo config module (the one .agentrails/config.json validator), loaded once."""
    if not _REPO_CONFIG:
        _REPO_CONFIG.extend(
            _guardrails_modules(
                ("guardrails.context.config.validator",), "repo config validator"
            )
        )
    return _REPO_CONFIG[0]


def not_onboarded_reason(repo: StrPath, kind: str) -> str:
    """The refusal for a repo whose config is missing, invalid, unresolved or outside.

    A repo without a config does not use agent rails, so the refusal names no onboarding step.
    """
    if kind in OPTED_OUT_KINDS:
        return (
            f"agent rails: {repo} does not use agent rails (.agentrails/config.json {kind}); "
            "dependency_audit_findings() applies only to repositories with a config"
        )
    return (
        f"agent rails: {repo} is not onboarded (.agentrails/config.json {kind}); "
        f"{ONBOARDING_PREREQUISITE}"
    )


# A config of these kinds does not apply: global judgment modes hold (judgment_config).
UNCONFIGURED_KINDS = frozenset({"missing", "unresolved", "outside"})
# A repo config can only soften a judgment question's global mode.
MODE_RANK = {"off": 0, "shadow": 1, "enforced": 2}


def read_config(repo: StrPath) -> dict[str, Any]:
    """The validated .agentrails/config.json of the clone at `repo` (its main checkout's file).

    A missing, invalid or unresolvable config raises: there is no default policy.
    """
    module = _repo_config()
    try:
        config: dict[str, Any] = module.load_config(repo)
    except module.ConfigError as exc:
        raise RailsKernelError(not_onboarded_reason(repo, exc.kind)) from exc
    return config


def judgment_config(cwd: StrPath) -> dict[str, Any] | None:
    """The repo config whose `judgments` overrides apply at `cwd`, or None when none applies.

    An unconfigured repo (missing), an unresolvable main checkout and a cwd outside a GitHub git
    repository give None, so the global modes hold. An invalid config raises.
    """
    module = _repo_config()
    try:
        config: dict[str, Any] = module.load_config(cwd)
    except module.ConfigError as exc:
        if exc.kind in UNCONFIGURED_KINDS:
            return None
        raise RailsKernelError(not_onboarded_reason(cwd, exc.kind)) from exc
    return config


def _is_argv(value: object) -> TypeGuard[list[str]]:
    return (
        isinstance(value, list)
        and bool(value)
        and all(
            isinstance(arg, str) and arg.strip() and "\0" not in arg for arg in value
        )
    )


def _run_text(
    argv: list[str],
    *,
    cwd: StrPath | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    errors: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        errors=errors,
        timeout=timeout,
    )


def _run_bytes(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(argv, capture_output=True)


def run_check(
    cmd: object,
    cwd: StrPath,
    *,
    timeout: float | None = None,
    stdout_only: bool = False,
) -> tuple[bool, str]:
    """Run without harness variables; retain all diagnostics unless stdout_only selects successful stdout."""
    if not _is_argv(cmd):
        raise RailsKernelError("cmd must be argv")
    env = {key: value for key, value in os.environ.items() if key not in HARNESS_ENV}
    try:
        p = _run_text(
            cmd,
            cwd=cwd,
            env=env,
            errors="replace",
            timeout=CHECK_TIMEOUT if timeout is None else timeout,
        )
    except subprocess.TimeoutExpired as exc:

        def decode(value: bytes | str | None) -> str:
            return (
                value.decode(errors="replace")
                if isinstance(value, bytes)
                else value or ""
            )

        raise RailsKernelError(
            f"timeout: {exc}\n{decode(exc.stdout)}{decode(exc.stderr)}"
        ) from exc
    except (OSError, ValueError) as exc:
        raise RailsKernelError(f"launch error: {exc}") from exc
    ok = p.returncode == 0
    return ok, p.stdout if ok and stdout_only else p.stdout + p.stderr


def _git(repo: StrPath, *args: str) -> str:
    try:
        p = _run_text(["git", "-C", str(repo), *args], errors="surrogateescape")
    except OSError as exc:
        raise RailsKernelError(f"git infrastructure: {exc}") from exc
    if p.returncode:
        raise RailsKernelError(p.stderr.strip() or f"git exited {p.returncode}: {args}")
    return p.stdout


def _gh(repo: StrPath, *args: str) -> str:
    try:
        process = _run_text(["gh", *args], cwd=repo, errors="replace", timeout=20)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise RailsKernelError(f"gh unavailable: {exc}") from exc
    if process.returncode:
        raise RailsKernelError(f"gh failed: {process.stderr.strip()}")
    return process.stdout


def _github(repo: StrPath, *args: str) -> Any:
    output = _gh(repo, *args)
    try:
        return json.loads(output)
    except ValueError as exc:
        raise RailsKernelError(f"gh unavailable or invalid response: {exc}") from exc


def _github_repo(repo: StrPath) -> str:
    """Return OWNER/REPO of origin (or the only remote) when it is a GitHub URL."""
    remotes = _git(repo, "remote").splitlines()
    remote = (
        "origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else None
    )
    if remote is None:
        raise RailsKernelError("cannot resolve primary GitHub remote")
    url = _git(repo, "remote", "get-url", remote).strip()
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?",
        url,
    )
    if not match:
        raise RailsKernelError("primary remote is not a validated GitHub repository")
    return match[1]


def _pr_at_head(repo: StrPath, head: str, fields: tuple[str, ...]) -> dict[str, Any]:
    """The one open PR whose head is exactly `head`, with the requested gh JSON fields."""
    prs = _github(
        repo,
        "pr",
        "list",
        "--search",
        head,
        "--state",
        "open",
        "--json",
        ",".join(("headRefOid", *fields)),
    )
    matches = (
        [pr for pr in prs if isinstance(pr, dict) and pr.get("headRefOid") == head]
        if isinstance(prs, list)
        else []
    )
    if len(matches) != 1:
        raise RailsKernelError("no unique open PR at requested head")
    return matches[0]


def _commit(repo: StrPath, ref: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def _ancestor(repo: StrPath, older: str, newer: str, strict: bool = False) -> bool:
    p = _run_bytes([
        "git",
        "-C",
        str(repo),
        "merge-base",
        "--is-ancestor",
        older,
        newer,
    ])
    if p.returncode not in (0, 1):
        raise RailsKernelError(
            f"ancestry infrastructure: {p.stderr.decode(errors='replace')}"
        )
    return (not strict or older != newer) and p.returncode == 0


def _git_common_dir(repo: StrPath) -> Path:
    common = Path(_git(repo, "rev-parse", "--git-common-dir").strip())
    return (common if common.is_absolute() else Path(repo) / common).resolve()


def _atomic_json(path: StrPath, value: object) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            name = stream.name
            json.dump(value, stream, indent=2)
            stream.write("\n")
        os.replace(name, path)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def _validated_parent(repo: StrPath, parent: str, head: str, target_ref: str) -> str:
    """parent as a commit, once it is a strict ancestor of head and merge-base(target_ref, head)."""
    parent, target = _commit(repo, parent), _commit(repo, target_ref)
    if not _ancestor(repo, parent, head, strict=True):
        raise RailsKernelError("parent must be a strict ancestor of head")
    if parent != _git(repo, "merge-base", target, head).strip():
        raise RailsKernelError("parent must equal merge-base(target_ref, head)")
    return parent


LABEL_FIELDS = frozenset({"id", "label", "evidence", "rationale"})
LABELLERS = ("scout", "reviewer")


def blind_label(
    batch_files: list[StrPath],
    rubric_path: StrPath,
    labels: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Two independent read-only sessions; humans confirm every label before writing."""
    if not isinstance(batch_files, (list, tuple)) or 2 * len(batch_files) > MAX_AGENTS:
        raise RailsKernelError(f"labellers exceeds cap {MAX_AGENTS}; merge batches")
    if (
        not isinstance(labels, (list, tuple))
        or not labels
        or any(not isinstance(x, str) or not x.strip() for x in labels)
    ):
        raise RailsKernelError("labels must be nonblank strings")
    batches = [_label_batch(filename) for filename in batch_files]
    failed: list[dict[str, Any]] = []
    jobs = _start_labellers(batch_files, rubric_path, labels, LABELLERS, failed)
    try:
        results = _kernel("wait")([handle for _, _, handle in jobs], raise_errors=False)
    except INFRASTRUCTURE_ERRORS as exc:
        results = [exc] * len(jobs)
    votes: dict[tuple[int, str], dict[str, dict[str, Any]]] = {}
    duplicates: set[tuple[int, str]] = set()
    for index, (n, who, _) in enumerate(jobs):
        result = results[index] if index < len(results) else None
        cases = result.get("cases") if isinstance(result, dict) else None
        if not isinstance(cases, list) or any(
            not _valid_label(c, labels, batches[n]) for c in cases
        ):
            failed.append({
                "batch": n,
                "labeller": who,
                "error": f"invalid labeller result: {result!r}",
            })
            continue
        for case in cases:
            key = (n, case["id"])
            if who in votes.setdefault(key, {}):
                duplicates.add(key)
            votes[key][who] = case
    agreed, disputed = _tally(batches, votes, duplicates, LABELLERS)
    return {"agreed": agreed, "disputed": disputed, "failed": failed}


def _label_batch(filename: StrPath) -> list[str]:
    """The case IDs of one batch file: nonblank, unique strings."""
    try:
        batch = json.loads(Path(filename).read_text())
    except (OSError, ValueError) as exc:
        raise RailsKernelError(f"invalid batch: {exc}") from exc
    cases = batch.get("cases") if isinstance(batch, dict) else batch
    if not isinstance(cases, list) or any(
        not isinstance(c, dict)
        or not isinstance(c.get("id"), str)
        or not c["id"].strip()
        for c in cases
    ):
        raise RailsKernelError("batch must contain cases with nonblank string IDs")
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise RailsKernelError("duplicate case ID")
    return ids


def _start_labellers(
    batch_files: list[StrPath],
    rubric_path: StrPath,
    labels: list[str],
    labellers: tuple[str, str],
    failed: list[dict[str, Any]],
) -> list[tuple[int, str, Any]]:
    """Spawn one read-only labeller per batch and selector; a spawn failure joins `failed`."""
    schema = {
        "type": "object",
        "required": ["cases"],
        "additionalProperties": False,
        "properties": {
            "cases": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["id", "label", "evidence", "rationale"],
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string"},
                        "label": {"enum": list(labels)},
                        "evidence": {"type": "string"},
                        "rationale": {"type": "string"},
                    },
                },
            }
        },
    }
    jobs = []
    for n, filename in enumerate(batch_files):
        for who in labellers:
            try:
                handle = _kernel("agent")(
                    f"Read-only. Label every case in {filename} using rubric {rubric_path}. Read only those two files. "
                    "Quote deciding evidence; rationale in 1-2 plain sentences. Human confirms every label before writing.",
                    agent=who,
                    label=f"Label{n:02d}{who[:3]}",
                    schema=schema,
                )
                jobs.append((n, who, handle))
            except INFRASTRUCTURE_ERRORS as exc:
                failed.append({"batch": n, "labeller": who, "error": repr(exc)})
    return jobs


def _valid_label(case: object, labels: list[str], ids: list[str]) -> bool:
    return (
        isinstance(case, dict)
        and set(case) == LABEL_FIELDS
        and all(
            isinstance(case.get(k), str)
            for k in ("id", "label", "evidence", "rationale")
        )
        and case["label"] in labels
        and case["id"] in ids
    )


def _tally(
    batches: list[list[str]],
    votes: dict[tuple[int, str], dict[str, dict[str, Any]]],
    duplicates: set[tuple[int, str]],
    labellers: tuple[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Cases both labellers gave the same single label, and every other case with its votes."""
    agreed, disputed = [], []
    for n, ids in enumerate(batches):
        for ident in ids:
            key = (n, ident)
            value = votes.get(key, {})
            if (
                key not in duplicates
                and len(value) == 2
                and value[labellers[0]]["label"] == value[labellers[1]]["label"]
            ):
                agreed.append({
                    "batch": n,
                    "id": ident,
                    "label": value[labellers[0]]["label"],
                })
            else:
                disputed.append({"batch": n, "id": ident, "votes": value})
    return agreed, disputed


# Dependency advisories: the commit gate's SECURITY.dependency-audit findings, assessed by the
# calibrated severity judgment and routed to the owner or to an in-flow fix. The line format is the
# catalogue row's contract (engine/data/guardrail-rules.json); repos print exactly it.
DEPENDENCY_AUDIT = "SECURITY.dependency-audit"
ADVISORY_FIELDS = (
    "lock",
    "ecosystem",
    "package",
    "version",
    "advisory",
    "aliases",
    "fix",
)
ADVISORY_LISTS = ("aliases", "fix")
AUDIT_FAILURE_KINDS = (
    "unknown-lock-format",
    "manifest-without-lock",
    "exception",
    "auditor",
)
_ADVISORY_LINE = re.compile(
    re.escape(DEPENDENCY_AUDIT)
    + "".join(
        rf" {field}=(?P<{field}>\S*)"
        if field in ADVISORY_LISTS
        else rf" {field}=(?P<{field}>\S+)"
        for field in ADVISORY_FIELDS
    )
)
_FAILURE_LINE = re.compile(
    re.escape(DEPENDENCY_AUDIT)
    + r" failure=(?P<kind>\S+) path=(?P<path>\S+) reason=(?P<reason>\S.*)"
)
JUDGMENTS = "agent/extensions/agent-rails/judgments"
JUDGMENT_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# A bool decision is a single cutoff, or a band whose escalations go to a named fallback judgment.
CUTOFF_KEYS = frozenset({"threshold"})
BAND_KEYS = frozenset({"no_at_most", "yes_at_least", "fallback"})
DECISION_KEYS = (
    "option",
    "threshold",
    "no_at_most",
    "yes_at_least",
    "fallback",
    "round_up_floor",
)
# A per-language decision (thresholds.json decisions.<question>.languages) holds these under each
# language, never once for all of them: the question version it asks there, its mode and cutoff.
# A language it has no settings for does not run.
LANGUAGE_KEYS = frozenset({"version_key", "mode", "shadow_exit", *DECISION_KEYS})
LANGUAGE_NAME = re.compile(r"[a-z][a-z0-9]*")
# The language of a decision that holds for every input, in the decision store.
ANY_LANGUAGE = "any"
# Each decision's place in the jev-actions vocabulary (skill://jev-actions/references/design-patterns.md),
# so the decision store can compare judgments by kind.
TAXONOMY_ENUMS: dict[str, tuple[str, ...]] = {
    "approach": ("Gate", "Route", "Rerank", "Select", "Grade", "Verify", "Eval judge"),
    "evidence_unit": ("item", "pair", "placement"),
    "combination": ("jev_only", "proposer_product", "chain_all", "any", "max_per_unit"),
    "action": ("block", "confirm", "review_queue", "log", "route"),
    "mode": ("enforced", "shadow"),
}
OVERLAYS = ("Face-value", "Changing state", "Chain", "Place")
PRIMITIVES = {"bool": "noul", "choice": "choice", "score": "score"}
POLICY_AREA = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TAXONOMY_FIELDS = (
    "approach",
    "primitive",
    "evidence_unit",
    "combination",
    "action",
    "policy_area",
    "mode",
)


def _judgment_digest(value: object) -> str:
    """sha256 of compact, sorted-key JSON: the registry's version keys and state digests."""
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Judgment:
    """One judgments/<name>/ folder, validated: questions, state shape, pinned model, decisions.

    A per-language decision holds its shared fields once and each language's settings under
    languages.<language>; variants holds a question's own wording for a language
    (questions.json variants.<question>.<language>)."""

    name: str
    questions: dict[str, Any]
    state: dict[str, Any]
    model: str
    version_key: str
    decisions: dict[str, Any]
    thresholds: dict[str, Any]
    variants: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)

    def languages(self, ident: str) -> tuple[str, ...] | None:
        """The languages a per-language decision runs for; None for one that holds for every input."""
        found = self.decisions[ident].get("languages")
        return None if found is None else tuple(sorted(found))

    def decision(self, ident: str, language: str | None = None) -> dict[str, Any]:
        """The decision in force for `ident` on an input in `language`: a per-language decision's
        shared fields with that language's settings. A language without settings raises: the
        question does not run there."""
        decision: dict[str, Any] = self.decisions[ident]
        found = decision.get("languages")
        if found is None:
            return decision
        if language not in found:
            raise RailsKernelError(
                f"{self.name}: {ident} has no settings for {language!r}, so it does not run "
                f"there; it runs for {', '.join(sorted(found))}"
            )
        shared = {key: value for key, value in decision.items() if key != "languages"}
        merged: dict[str, Any] = shared | found[language]
        return merged

    def question(self, ident: str, language: str | None = None) -> dict[str, Any]:
        """The question asked for `ident` on an input in `language`: its variant there, else the
        question itself."""
        found = self.variants.get(ident, {})
        question: dict[str, Any] = (
            found[language]
            if language is not None and language in found
            else self.questions[ident]
        )
        return question

    def settings(self) -> list[tuple[str, str, dict[str, Any]]]:
        """Every (question, language, decision in force): ANY_LANGUAGE for a decision that holds
        for every input."""
        return [
            (ident, language, self.decision(ident, language))
            for ident in self.decisions
            for language in self.languages(ident) or (ANY_LANGUAGE,)
        ]


def _fraction(value: object) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= 1
    )


def _check_fallback(name: str, ident: str, fallback: object) -> None:
    """A band's fallback names another registered judgment, which answers what the band escalates."""
    if (
        not isinstance(fallback, str)
        or not JUDGMENT_NAME.fullmatch(fallback)
        or fallback == name
        or not (_harness_root() / JUDGMENTS / fallback / "thresholds.json").is_file()
    ):
        raise RailsKernelError(
            f"{name}: decision {ident} is a band without a fallback judge; "
            "use a single threshold, or name a registered fallback judgment"
        )


def _check_bool_decision(name: str, ident: str, decision: dict[str, Any]) -> None:
    """A single cutoff {threshold}, or a band {no_at_most < yes_at_least, fallback}; never both."""
    keys = set(decision)
    if keys & CUTOFF_KEYS and keys & BAND_KEYS:
        raise RailsKernelError(
            f"{name}: decision {ident} holds both a threshold and a band"
        )
    if "threshold" in decision:
        if not _fraction(decision["threshold"]):
            raise RailsKernelError(
                f"{name}: decision {ident} needs a threshold in [0, 1]"
            )
        return
    low, high = decision.get("no_at_most"), decision.get("yes_at_least")
    if not keys & BAND_KEYS:
        raise RailsKernelError(f"{name}: decision {ident} needs a threshold in [0, 1]")
    if not (_fraction(low) and _fraction(high) and low < high):
        raise RailsKernelError(
            f"{name}: decision {ident} needs 0 <= no_at_most < yes_at_least <= 1"
        )
    _check_fallback(name, ident, decision.get("fallback"))


def _check_decision(name: str, ident: str, question: Any, decision: Any) -> None:
    """A decision fits its question type and carries its taxonomy and mode; none carries a status."""
    if not isinstance(decision, dict) or "status" in decision:
        raise RailsKernelError(
            f"{name}: decision {ident} must be an object without a status "
            "(its mode says whether it is enforced)"
        )
    kind = question.get("type") if isinstance(question, dict) else None
    if kind == "bool":
        _check_bool_decision(name, ident, decision)
    elif kind == "choice":
        if "threshold" in decision:
            if not _fraction(decision["threshold"]) or decision.get("option") not in (
                question.get("criteria") or {}
            ):
                raise RailsKernelError(
                    f"{name}: decision {ident} needs an option of the question "
                    "and a threshold in [0, 1]"
                )
        elif not _fraction(decision.get("round_up_floor")):
            raise RailsKernelError(
                f"{name}: decision {ident} needs a round_up_floor in [0, 1]"
            )
    else:
        raise RailsKernelError(
            f"{name}: question {ident} must be a bool or choice question"
        )
    _check_taxonomy(name, ident, kind, decision)
    _check_mode(name, ident, kind, decision)


def _check_taxonomy(name: str, ident: str, kind: str, decision: dict[str, Any]) -> None:
    """Every taxonomy field is present and inside the jev-actions vocabulary."""
    for field, allowed in TAXONOMY_ENUMS.items():
        if decision.get(field) not in allowed:
            raise RailsKernelError(
                f"{name}: decision {ident} needs {field} in {list(allowed)}"
            )
    overlays = decision.get("overlays")
    if (
        not isinstance(overlays, list)
        or any(overlay not in OVERLAYS for overlay in overlays)
        or len(set(overlays)) != len(overlays)
    ):
        raise RailsKernelError(
            f"{name}: decision {ident} needs overlays, a list of distinct {list(OVERLAYS)}"
        )
    if decision.get("primitive") != PRIMITIVES[kind]:
        raise RailsKernelError(
            f"{name}: decision {ident} answers a {kind} question, so its primitive is {PRIMITIVES[kind]}"
        )
    area = decision.get("policy_area")
    if not isinstance(area, str) or not POLICY_AREA.fullmatch(area):
        raise RailsKernelError(
            f"{name}: decision {ident} needs a kebab-case policy_area"
        )


def _check_mode(name: str, ident: str, kind: str, decision: dict[str, Any]) -> None:
    """An enforced decision has no shadow_exit; a shadow one is a bool with {labelled_flags: n}."""
    if decision["mode"] == "enforced":
        if "shadow_exit" in decision:
            raise RailsKernelError(
                f"{name}: decision {ident} is enforced; remove its shadow_exit"
            )
        return
    if not _store().shadow_capable(kind, decision):
        raise RailsKernelError(
            f"{name}: decision {ident} cannot run in shadow mode: only a bool answer or a "
            "choice option threshold has a non-blocking outcome"
        )
    shadow_exit = decision.get("shadow_exit")
    flags = shadow_exit.get("labelled_flags") if isinstance(shadow_exit, dict) else None
    if (
        not isinstance(shadow_exit, dict)
        or set(shadow_exit) != {"labelled_flags"}
        or not isinstance(flags, int)
        or isinstance(flags, bool)
        or flags < 1
    ):
        raise RailsKernelError(
            f'{name}: decision {ident} runs in shadow mode and needs shadow_exit {{"labelled_flags": n}}, n >= 1'
        )


def _check_versioned(
    name: str, ident: str, question: Any, decision: Any, basis: dict[str, Any]
) -> None:
    """A decision fits its question and was tuned on this exact question with the judgment's
    `basis` (its state and model)."""
    _check_decision(name, ident, question, decision)
    if decision.get("version_key") != _judgment_digest({"question": question, **basis}):
        raise RailsKernelError(
            f"{name}: decision {ident} is stale; re-score and re-tune it"
        )


def _check_decisions(
    name: str,
    questions: dict[str, Any],
    variants: Any,
    decisions: dict[str, Any],
    basis: dict[str, Any],
) -> None:
    """Every decision, each per-language one in each of its languages, fits the question asked
    there and was tuned on it."""
    for ident in questions:
        if isinstance(decisions[ident], dict) and "languages" in decisions[ident]:
            _check_languages(name, ident, decisions[ident])
    _check_variants(name, questions, variants, decisions)
    for ident, question in questions.items():
        decision = decisions[ident]
        if not isinstance(decision, dict) or "languages" not in decision:
            _check_versioned(name, ident, question, decision, basis)
            continue
        shared = {key: value for key, value in decision.items() if key != "languages"}
        for language, settings in decision["languages"].items():
            _check_versioned(
                name,
                f"{ident} for {language}",
                variants.get(ident, {}).get(language, question),
                shared | settings,
                basis,
            )


def _check_languages(name: str, ident: str, decision: dict[str, Any]) -> None:
    """A per-language decision names at least one language, and holds each language's own
    settings (LANGUAGE_KEYS) only under that language."""
    languages = decision["languages"]
    if (
        not isinstance(languages, dict)
        or not languages
        or any(
            not isinstance(language, str)
            or not LANGUAGE_NAME.fullmatch(language)
            or language == ANY_LANGUAGE
            or not isinstance(settings, dict)
            for language, settings in languages.items()
        )
    ):
        raise RailsKernelError(
            f"{name}: decision {ident} needs languages, an object of one settings object per "
            "lower-case language name"
        )
    shared = sorted(LANGUAGE_KEYS & set(decision))
    if shared:
        raise RailsKernelError(
            f"{name}: decision {ident} holds {', '.join(shared)} beside its languages; "
            "each language holds its own"
        )


def _check_variants(
    name: str,
    questions: dict[str, Any],
    variants: Any,
    decisions: dict[str, Any],
) -> None:
    """A question's variant is a question of the same type for a language its per-language
    decision has settings for."""
    if not isinstance(variants, dict):
        raise RailsKernelError(f"{name}: variants must be an object")
    for ident, found in variants.items():
        decision = decisions.get(ident)
        languages = decision.get("languages") if isinstance(decision, dict) else None
        if ident not in questions or not isinstance(found, dict) or not found:
            raise RailsKernelError(
                f"{name}: variants.{ident} must name a question and hold its variants"
            )
        for language, question in found.items():
            if not isinstance(languages, dict) or language not in languages:
                raise RailsKernelError(
                    f"{name}: variants.{ident}.{language} has no settings in decision "
                    f"{ident}'s languages, so it is never asked"
                )
            if not isinstance(question, dict) or question.get("type") != questions[
                ident
            ].get("type"):
                raise RailsKernelError(
                    f"{name}: variants.{ident}.{language} must be a question of the same "
                    "type as the question it varies"
                )


def load_judgment(name: str) -> Judgment:
    """judgments/<name>/ with its thresholds; stale version keys raise (re-score, then re-tune)."""
    if not isinstance(name, str) or not JUDGMENT_NAME.fullmatch(name):
        raise RailsKernelError(f"invalid judgment name: {name!r}")
    directory = _harness_root() / JUDGMENTS / name
    try:
        document = json.loads((directory / "questions.json").read_text())
        thresholds = json.loads((directory / "thresholds.json").read_text())
        questions, state = document["questions"], document["state"]
        variants = document.get("variants", {})
        model, decisions = thresholds["model"], thresholds["decisions"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RailsKernelError(f"cannot read judgment {name}: {exc}") from exc
    if (
        not isinstance(questions, dict)
        or not questions
        or not isinstance(decisions, dict)
    ):
        raise RailsKernelError(
            f"{name}: questions and decisions must be non-empty objects"
        )
    if "status" in thresholds:
        raise RailsKernelError(
            f"{name}: thresholds hold a status; each decision's mode says whether it is enforced"
        )
    if (
        not isinstance(model, str)
        or not model
        or thresholds.get("score_space") != "raw"
    ):
        raise RailsKernelError(
            f"{name}: thresholds need a pinned model and raw score space"
        )
    if thresholds.get("version_key") != _judgment_digest({
        "questions": questions,
        "state": state,
        "model": model,
        **({"variants": variants} if variants else {}),
    }):
        raise RailsKernelError(
            f"{name}: thresholds are stale for the current questions or model; re-score the cases and re-tune"
        )
    if set(decisions) != set(questions):
        raise RailsKernelError(
            f"{name}: thresholds must hold one decision per question"
        )
    _check_decisions(
        name, questions, variants, decisions, {"state": state, "model": model}
    )
    judgment = Judgment(
        name,
        questions,
        state,
        model,
        thresholds["version_key"],
        decisions,
        thresholds,
        variants,
    )
    _register_questions(judgment)
    return judgment


def _question_rows(judgment: Judgment) -> list[dict[str, Any]]:
    """One decision store questions row per question and language: taxonomy, mode and the
    decision in force."""
    loaded = datetime.now(UTC).isoformat(timespec="seconds")
    shared = judgment.thresholds.get("minimums")
    rows = []
    for ident, language, decision in judgment.settings():
        minimums = decision.get("minimums", shared)
        override = decision.get("override", judgment.thresholds.get("override"))
        rows.append({
            "judgment": judgment.name,
            "question": ident,
            "question_version": decision["version_key"],
            "language": language,
            **{field: decision[field] for field in TAXONOMY_FIELDS},
            "overlays": json.dumps(decision["overlays"]),
            "decision": json.dumps(
                {key: decision[key] for key in DECISION_KEYS if key in decision},
                sort_keys=True,
            ),
            "precision_target": minimums.get("precision")
            if isinstance(minimums, dict)
            else None,
            "override": None
            if override is None
            else json.dumps(override, sort_keys=True),
            "shadow_exit": json.dumps(decision["shadow_exit"])
            if "shadow_exit" in decision
            else None,
            "model": judgment.model,
            "loaded_at": loaded,
        })
    return rows


def _register_questions(judgment: Judgment) -> None:
    store = _store()
    try:
        store.record_questions(_question_rows(judgment))
    except store.StoreError as exc:
        raise RailsKernelError(f"{judgment.name}: {exc}") from exc


def effective_judgment(
    judgment: Judgment, config: Mapping[str, Any] | None
) -> Judgment:
    """`judgment` as the repo config runs it: each question (each of its languages, for a
    per-language decision) at the lower of its global mode and the config's
    `judgments["<judgment>/<question>"]` override (off < shadow < enforced).

    An off question leaves both questions and decisions, so it is never asked and writes no
    decisions row. None (no config applies) returns the judgment unchanged. The questions table
    keeps the global decisions: load_judgment registered them, and this writes nothing.
    """
    if config is None:
        return judgment
    overrides = config["judgments"]
    decisions: dict[str, Any] = {}
    for ident, decision in judgment.decisions.items():
        setting = overrides.get(f"{judgment.name}/{ident}")
        wanted = (
            None
            if setting is None
            else setting["mode"]
            if setting["enabled"]
            else "off"
        )
        found = _effective_decision(f"{judgment.name}/{ident}", decision, wanted)
        if found is not None:
            decisions[ident] = found
    return dataclasses.replace(
        judgment,
        questions={
            ident: question
            for ident, question in judgment.questions.items()
            if ident in decisions
        },
        decisions=decisions,
    )


def _capped(settings: dict[str, Any], wanted: str | None) -> dict[str, Any]:
    """`settings` at the lower of its own mode and the config's `wanted` one."""
    mode = settings["mode"]
    if wanted is None or MODE_RANK[wanted] >= MODE_RANK[mode]:
        return settings
    return {**settings, "mode": wanted}


def _effective_decision(
    key: str, decision: dict[str, Any], wanted: str | None
) -> dict[str, Any] | None:
    """One decision as the repo config runs it: None when the config turns it off, else each
    language (or the decision itself) at the lower of its global mode and the config's."""
    if wanted == "off":
        return None
    languages = decision.get("languages")
    modes = (
        [decision["mode"]]
        if languages is None
        else [settings["mode"] for settings in languages.values()]
    )
    highest = max(modes, key=MODE_RANK.__getitem__)
    if wanted is not None and MODE_RANK[wanted] > MODE_RANK[highest]:
        # The config validator refuses this; a config that reached here was not validated.
        raise RailsKernelError(
            f"{key}: the repo config sets {wanted} above the global {highest} mode; "
            "only measurement promotes a question"
        )
    if languages is None:
        return _capped(decision, wanted)
    return {
        **decision,
        "languages": {
            language: _capped(settings, wanted)
            for language, settings in languages.items()
        },
    }


def outcome(decision: dict[str, Any], probability: float) -> str:
    """A cutoff: yes at or above threshold, else no. A band: yes at or above yes_at_least,
    no at or below no_at_most, escalate (to its fallback judge) in between."""
    if "threshold" in decision:
        return "yes" if probability >= decision["threshold"] else "no"
    if probability >= decision["yes_at_least"]:
        return "yes"
    if probability <= decision["no_at_most"]:
        return "no"
    return "escalate"


def _configured_judge_model() -> str:
    """The judge role omp resolves for this directory, from `omp config get modelRoles --json`."""
    try:
        completed = subprocess.run(
            ["omp", "config", "get", "modelRoles", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        model = json.loads(completed.stdout)["value"]["judge"]
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        raise RailsKernelError(
            f"cannot read the configured judge model: {exc}"
        ) from exc
    if completed.returncode != 0 or not isinstance(model, str) or not model:
        raise RailsKernelError("omp config get modelRoles names no judge model")
    return model


def require_direct_judge_route() -> None:
    """Gate judgments run on TypeSafe directly: refuse while TYPESAFE_BASE_URL reroutes judge calls.

    The opt-in Jev Inspector route (inspector.env) sets it; it serves interactive inspection only.
    """
    if os.environ.get("TYPESAFE_BASE_URL", "").strip():
        raise RailsKernelError(
            "gate judgments run on the direct TypeSafe endpoint; start omp without "
            "TYPESAFE_BASE_URL (the Jev Inspector route is for interactive inspection only)"
        )


def require_judge_model(judgment: Judgment) -> None:
    """Refuse a judgment whose thresholds were tuned on another model than the judge role."""
    configured = _configured_judge_model()
    if configured != judgment.model:
        raise RailsKernelError(
            f"{judgment.name}: thresholds are tuned on {judgment.model} but the judge role is "
            f"{configured}; re-score the cases and re-tune"
        )


def _answers(
    judgment: Judgment, answers: object, idents: list[str]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Each asked question's probability (a choice: its class probabilities), and each invalid answer."""
    parsed: dict[str, Any] = {}
    failures: dict[str, str] = {}
    for ident in idents:
        question = judgment.questions[ident]
        try:
            parsed[ident] = (
                _probability(answers, ident, "bool")
                if question["type"] == "bool"
                else _probability(answers, ident, "choice", question["criteria"])
            )
        except RailsKernelError as exc:
            failures[ident] = str(exc)
    return parsed, failures


@dataclass(frozen=True)
class JudgmentCall:
    """One judge call through the registry: the decision store rows share its id and timestamp."""

    judgment: Judgment
    state: object
    context: Any
    call_id: str
    ts: str

    @classmethod
    def start(cls, judgment: Judgment, state: object, context: Any) -> "JudgmentCall":
        store = _store()
        return cls(judgment, state, context, store.new_id(), store.now())

    def row(
        self,
        ident: str,
        answer: Any,
        failure: tuple[str, str] | None,
        language: str | None = None,
    ) -> dict[str, Any]:
        """The decisions row for one asked question: its answer, or (status, error) when it has
        none. A per-language decision needs the input's `language`."""
        store = _store()
        decision = self.judgment.decision(ident, language)
        row: dict[str, Any] = {
            "id": store.new_id(),
            "call_id": self.call_id,
            "ts": self.ts,
            "source": "jev",
            "judgment": self.judgment.name,
            "question": ident,
            "mode": decision["mode"],
            "model": self.judgment.model,
            "question_version": decision["version_key"],
            "language": ANY_LANGUAGE
            if self.judgment.languages(ident) is None
            else language,
            "judgment_version": self.judgment.version_key,
            "machine": store.machine_name(),
            "state_sha256": _judgment_digest(self.state),
            "threshold": decision.get("threshold", decision.get("yes_at_least")),
            **self.context.columns(),
        }
        if failure is not None:
            row |= {"status": failure[0], "error": failure[1]}
            if isinstance(answer, dict):
                row["choice_probabilities"] = json.dumps(answer, sort_keys=True)
            elif answer is not None:
                row["probability"] = answer
        elif isinstance(answer, dict):
            row |= {
                "status": "ok",
                "choice_probabilities": json.dumps(answer, sort_keys=True),
                "threshold": decision["round_up_floor"],
            }
        else:
            row |= {
                "status": "ok",
                "probability": answer,
                "outcome": store.outcome_name(outcome(decision, answer)),
            }
        row["state_kept"] = int(store.keeps_payload(row))
        return row

    def log(
        self,
        rows: list[dict[str, Any]],
        idents: list[str],
        response: object,
        language: str | None = None,
    ) -> None:
        """Write the rows, with the exact state, questions (as asked in `language`) and response
        as the call's payload."""
        store = _store()
        payload = {
            "state": self.state,
            "questions": {
                ident: self.judgment.question(ident, language) for ident in idents
            },
            "response": response,
        }
        try:
            store.record_decisions(rows, payload)
        except store.StoreError as exc:
            raise RailsKernelError(f"{self.judgment.name}: {exc}") from exc


def judgment_record(
    judgment: Judgment,
    state: object,
    answers: object,
    context: Any,
    asked: Collection[str] | None = None,
) -> dict[str, Any]:
    """Probabilities and outcomes for one state's answers (to `asked`, default all), each written
    to the decision store as one decisions row. An invalid answer is logged, then raises."""
    idents = list(judgment.questions if asked is None else asked)
    call = JudgmentCall.start(judgment, state, context)
    parsed, failures = _answers(judgment, answers, idents)
    incomplete = f"the call decided nothing: no valid {', '.join(failures)} answer"
    call.log(
        [
            call.row(
                ident,
                parsed.get(ident),
                None
                if not failures
                else ("error", failures[ident])
                if ident in failures
                else ("incomplete", incomplete),
            )
            for ident in idents
        ],
        idents,
        answers,
    )
    if failures:
        raise RailsKernelError(next(iter(failures.values())))
    return {
        "call_id": call.call_id,
        "judgment": judgment.name,
        "state_sha256": _judgment_digest(state),
        "model": judgment.model,
        "question_version": judgment.version_key,
        "probabilities": parsed,
        "outcomes": {
            ident: outcome(judgment.decisions[ident], probability)
            for ident, probability in parsed.items()
            if judgment.questions[ident]["type"] == "bool"
        },
        "modes": {ident: judgment.decisions[ident]["mode"] for ident in idents},
        "timestamp": call.ts,
    }


def judgment_error(
    judgment: Judgment,
    state: object,
    error: str,
    context: Any,
    asked: Collection[str] | None = None,
) -> str:
    """Log a judge call that returned no answers: one error row per asked question. Returns the call id."""
    idents = list(judgment.questions if asked is None else asked)
    call = JudgmentCall.start(judgment, state, context)
    call.log(
        [call.row(ident, None, ("error", error)) for ident in idents],
        idents,
        {"error": error},
    )
    return call.call_id


def decision_context(value: object) -> Any:
    """A rail's {trigger, repo, commit, pr, item_kind, item} as a decision store context."""
    store = _store()
    if not isinstance(value, dict) or "trigger" not in value:
        raise RailsKernelError("decision context needs at least a trigger")
    try:
        return store.DecisionContext(**value)
    except (TypeError, store.StoreError) as exc:
        raise RailsKernelError(f"invalid decision context: {exc}") from exc


async def decide(name: str, state: dict[str, Any], context: Any) -> dict[str, Any]:
    """Judge `state` with judgments/<name>/: yes | no | escalate per bool question, logged.

    `context` is a decision store DecisionContext: the event that asked and the subject judged.
    The modes are the effective ones for the repo config at the kernel's cwd (effective_judgment):
    an off question is not asked, and a judgment whose every question is off returns
    `{"judgment": name, "off": True}` with no judge call and no row. Refuses stale thresholds and
    a judge role other than the tuned model. A failed or invalid judgment is logged, then raises;
    it is never read as an outcome. Returns the logged record plus `answers`.
    """
    judgment = effective_judgment(load_judgment(name), judgment_config(os.getcwd()))
    if not judgment.questions:
        return {"judgment": name, "off": True}
    return await _decide(judgment, state, context)


async def _decide(
    judgment: Judgment, state: dict[str, Any], context: Any
) -> dict[str, Any]:
    """decide() for an effective judgment with at least one question asked."""
    name = judgment.name
    require_judge_model(judgment)
    if not isinstance(state, dict) or not state:
        raise RailsKernelError(f"{name}: state must be a non-empty object")
    try:
        answers = await _kernel("judge")(state, judgment.questions)
    except Exception as exc:
        judgment_error(judgment, state, f"judgment failed: {exc}", context)
        raise RailsKernelError(f"{name}: judgment failed: {exc}") from exc
    return {**judgment_record(judgment, state, answers, context), "answers": answers}


def judgment_questions(name: str, config: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a rail sends to its own judge call: the pinned model and the questions asked under the
    repo `config` (effective_judgment); `{"judgment": name, "off": True}` when every one is off.

    Rails judge from the extension host, which reports the model that answered, so the model check
    happens in record_answers() rather than through `omp config get`.
    """
    judgment = effective_judgment(load_judgment(name), config)
    if not judgment.questions:
        return {"judgment": name, "off": True}
    require_direct_judge_route()
    return {"judgment": name, "model": judgment.model, "questions": judgment.questions}


def _asked_judgment(name: str, config: Mapping[str, Any] | None) -> Judgment:
    """The effective judgment a rail records against; refused when the config turns it all off."""
    judgment = effective_judgment(load_judgment(name), config)
    if not judgment.questions:
        raise RailsKernelError(
            f"{name}: every question is off in this repo's config; nothing was asked"
        )
    return judgment


def _rail_state(name: str, state: object) -> dict[str, Any]:
    if not isinstance(state, dict) or not state:
        raise RailsKernelError(f"{name}: state must be a non-empty object")
    return state


def record_answers(
    name: str, request: object, config: Mapping[str, Any] | None
) -> dict[str, Any]:
    """decide()'s outcomes and decision store rows for answers a rail's judge call returned,
    under the repo `config`'s effective modes.

    Refuses answers from any model other than the tuned one; a refusal is never an outcome.
    """
    judgment = _asked_judgment(name, config)
    require_direct_judge_route()
    if not isinstance(request, dict) or set(request) != {
        "state",
        "answers",
        "model",
        "context",
    }:
        raise RailsKernelError(
            f"{name}: rail answers need exactly state, answers, model and context"
        )
    model = request["model"]
    if model != judgment.model:
        raise RailsKernelError(
            f"{name}: thresholds are tuned on {judgment.model} but {model!r} answered; "
            "re-score the cases and re-tune"
        )
    state = _rail_state(name, request["state"])
    context = decision_context(request["context"])
    return judgment_record(judgment, state, request["answers"], context)


def record_error(
    name: str, request: object, config: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Log a rail judge call that failed before it answered, under the repo `config`'s
    effective modes; returns the call id."""
    judgment = _asked_judgment(name, config)
    if not isinstance(request, dict) or set(request) != {"state", "error", "context"}:
        raise RailsKernelError(
            f"{name}: a rail judge failure needs exactly state, error and context"
        )
    error = request["error"]
    if not isinstance(error, str) or not error.strip():
        raise RailsKernelError(f"{name}: a rail judge failure needs its error text")
    state = _rail_state(name, request["state"])
    context = decision_context(request["context"])
    return {"call_id": judgment_error(judgment, state, error, context)}


def _rail_request(path: str) -> object:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise RailsKernelError(f"cannot read rail answers {path}: {exc}") from exc


def rail_bridge(argv: list[str], cwd: StrPath) -> int:
    """`questions <name>`, `record <name> <request.json>` or `error <name> <request.json>`:
    one JSON object on stdout. A refusal prints {"error": ...} and exits 1.

    `cwd` is the rail's working directory (the session's): its repo config sets the effective
    judgment modes (judgment_config, effective_judgment).
    """
    try:
        match argv:
            case ["questions", name]:
                result = judgment_questions(name, judgment_config(cwd))
            case ["record", name, request]:
                result = record_answers(
                    name, _rail_request(request), judgment_config(cwd)
                )
            case ["error", name, request]:
                result = record_error(
                    name, _rail_request(request), judgment_config(cwd)
                )
            case _:
                raise RailsKernelError(
                    "usage: questions <judgment> | record <judgment> <request.json> "
                    "| error <judgment> <request.json>"
                )
    except RailsKernelError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


SEVERITY_JUDGMENT = "dependency-severity"
SEVERITIES = ("low", "medium", "high", "critical")
OWNER_SEVERITIES = ("high", "critical")
# The fixed rubric: an impact class sets the base level; each mitigating dimension that the
# judgment clears lowers it one level, never below low. Unclear evidence never lowers it.
IMPACT_LEVEL = {
    "rce": 4,
    "auth_bypass": 4,
    "unclear": 4,
    "data_exposure": 3,
    "integrity_loss": 3,
    "dos": 2,
    "info_leak": 2,
}
PRECONDITIONS = ("local_only", "needs_privileges", "needs_interaction")
MALICIOUS_PREFIX = "MAL-"
EVIDENCE_FIELDS = frozenset({
    "advisory_text",
    "advisory_source",
    "scope",
    "scope_source",
    "code_search",
    "fix_options",
    "blocked_fix",
})
BLOCKED_FIX_FIELDS = frozenset({"blocked_by", "constraint", "constraint_source"})


def advisory_key(advisory: dict[str, Any]) -> str:
    """One advisory finding's identity: lock, package at version, advisory ID."""
    return f"{advisory['lock']}:{advisory['package']}@{advisory['version']}:{advisory['advisory']}"


def _listed(value: str, field: str, line: str) -> list[str]:
    items = value.split(",") if value else []
    if any(not item for item in items):
        raise RailsKernelError(
            f"{DEPENDENCY_AUDIT} line has an empty {field} item: {line}"
        )
    return items


def parse_dependency_audit(output: object) -> dict[str, list[dict[str, Any]]]:
    """Every SECURITY.dependency-audit finding in commit-gate output: ``{advisories, failures}``.

    A line that starts with the rule ID must match the catalogue contract exactly; any other such
    line, or output the rails truncated, raises: a finding is never skipped.
    """
    if not isinstance(output, str):
        raise RailsKernelError("commit-gate output must be text")
    if output.startswith("…"):
        raise RailsKernelError(
            "commit-gate output is truncated; parse the full output of the config's commands.commit"
        )
    advisories, failures, seen = [], [], set()
    for line in output.splitlines():
        line = line.rstrip("\r")
        if line != DEPENDENCY_AUDIT and not line.startswith(DEPENDENCY_AUDIT + " "):
            continue
        if line in seen:
            continue
        seen.add(line)
        match = _ADVISORY_LINE.fullmatch(line)
        if match:
            advisory = match.groupdict()
            for field in ADVISORY_LISTS:
                advisory[field] = _listed(advisory[field], field, line)
            advisories.append(advisory)
            continue
        match = _FAILURE_LINE.fullmatch(line)
        if match and match["kind"] in AUDIT_FAILURE_KINDS:
            failures.append(match.groupdict())
            continue
        raise RailsKernelError(
            f"{DEPENDENCY_AUDIT} line does not match the catalogue contract: {line}"
        )
    return {"advisories": advisories, "failures": failures}


def dependency_audit_findings(repo: StrPath) -> dict[str, Any]:
    """Run the config's commands.commit in `repo` and parse its SECURITY.dependency-audit lines.

    The triage runs whatever gates.audit says: audit lines in commands.commit output always
    block (every commit).
    Returns `{ok, repo, advisories, failures}`; triage_advisories() reads the severity
    judgment's effective modes from `repo`'s config.
    """
    config = read_config(repo)
    ok, output = run_check(config["commands"]["commit"], repo)
    found = parse_dependency_audit(output)
    if ok and (found["advisories"] or found["failures"]):
        raise RailsKernelError(
            f"commands.commit passed but printed {DEPENDENCY_AUDIT} findings; every finding must block"
        )
    return {"ok": ok, "repo": os.fspath(repo), **found}


def _evidence(advisory: dict[str, Any], evidence: object) -> dict[str, Any]:
    """The cited evidence for one advisory, validated; a gap raises naming the advisory."""
    key = advisory_key(advisory)
    if not isinstance(evidence, dict) or set(evidence) != EVIDENCE_FIELDS:
        raise RailsKernelError(
            f"{key}: evidence needs exactly {sorted(EVIDENCE_FIELDS)}"
        )
    for field in ("advisory_text", "advisory_source", "scope_source"):
        if not isinstance(evidence[field], str) or not evidence[field].strip():
            raise RailsKernelError(f"{key}: evidence.{field} must be nonblank")
    if evidence["scope"] not in ("runtime", "dev"):
        raise RailsKernelError(f"{key}: evidence.scope must be runtime or dev")
    search = evidence["code_search"]
    if (
        not isinstance(search, dict)
        or set(search) != {"queries", "hits"}
        or not isinstance(search["queries"], list)
        or not search["queries"]
        or any(not isinstance(q, str) or not q.strip() for q in search["queries"])
        or not isinstance(search["hits"], list)
        or any(
            not isinstance(h, dict)
            or set(h) != {"location", "line"}
            or not all(isinstance(h[k], str) and h[k].strip() for k in h)
            for h in search["hits"]
        )
    ):
        raise RailsKernelError(
            f"{key}: evidence.code_search needs nonblank queries and hits of {{location, line}}"
        )
    if not isinstance(evidence["fix_options"], str) or (
        not advisory["fix"] and not evidence["fix_options"].strip()
    ):
        raise RailsKernelError(
            f"{key}: evidence.fix_options must name a replacement or mitigation when no fixed version exists"
        )
    blocked = evidence["blocked_fix"]
    if blocked is not None:
        if (
            not advisory["fix"]
            or not isinstance(blocked, dict)
            or set(blocked) != BLOCKED_FIX_FIELDS
            or any(not isinstance(v, str) or not v.strip() for v in blocked.values())
        ):
            raise RailsKernelError(
                f"{key}: evidence.blocked_fix needs exactly {sorted(BLOCKED_FIX_FIELDS)} for a fixed release, or null"
            )
        package, separator, version = blocked["blocked_by"].rpartition("@")
        source = urlsplit(blocked["constraint_source"])
        if (
            not separator
            or not package
            or not version
            or any(c.isspace() for c in blocked["blocked_by"])
            or source.scheme != "https"
            or not source.netloc
        ):
            raise RailsKernelError(
                f"{key}: blocked_fix needs package@exact-version and an absolute HTTPS constraint_source"
            )
    return evidence


def _probability(
    answers: object, question: str, kind: str, labels: Collection[str] = IMPACT_LEVEL
) -> Any:
    answer = answers.get(question) if isinstance(answers, dict) else None
    if kind == "choice":
        probabilities = (
            answer.get("probabilities") if isinstance(answer, dict) else None
        )
        if (
            not isinstance(probabilities, dict)
            or set(probabilities) != set(labels)
            or not all(
                isinstance(p, (int, float)) and 0 <= p <= 1
                for p in probabilities.values()
            )
        ):
            raise RailsKernelError(f"judgment returned no valid {question} answer")
        return probabilities
    value = answer.get("bool") if isinstance(answer, dict) else None
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not 0 <= value <= 1
    ):
        raise RailsKernelError(f"judgment returned no valid {question} answer")
    return value


def rate_advisory(
    advisory: dict[str, Any],
    evidence: object,
    answers: object,
    decisions: dict[str, Any],
) -> dict[str, Any]:
    """Apply the fixed rubric to the judgment's answers: severity, route and the cited evidence.

    Rounds up: the impact is the most severe class at or above the round-up floor, a
    mitigating dimension lowers the level only on a yes outcome, and exposure only on a no
    outcome for `reached`; escalate never lowers it. assess_advisory decides a malicious package
    before the rubric, so it never reaches it.
    `decisions` are the effective ones: a question the repo config turns off is absent, was not
    asked, and never lowers the level.
    """
    evidence = _evidence(advisory, evidence)
    probabilities = _probability(answers, "impact", "choice")
    floor = decisions["impact"]["round_up_floor"]
    impact = max(
        (c for c, p in probabilities.items() if p >= floor),
        key=IMPACT_LEVEL.__getitem__,
        default=max(probabilities, key=probabilities.get),
    )
    preconditions = {
        q: _probability(answers, q, "bool") for q in PRECONDITIONS if q in decisions
    }
    reached = (
        _probability(answers, "reached", "bool") if "reached" in decisions else None
    )
    # A shadow decision is logged but never acts, and an off one is never asked: neither lowers
    # the severity level.
    cleared = [
        q
        for q, probability in preconditions.items()
        if decisions[q]["mode"] == "enforced"
        and outcome(decisions[q], probability) == "yes"
    ]
    unreached = (
        reached is not None
        and decisions["reached"]["mode"] == "enforced"
        and outcome(decisions["reached"], reached) == "no"
    )
    level = (
        IMPACT_LEVEL[impact] - bool(cleared) - (evidence["scope"] == "dev") - unreached
    )
    severity = SEVERITIES[max(1, level) - 1]
    reasons = []
    if severity in OWNER_SEVERITIES:
        reasons.append(f"severity {severity}")
    if not advisory["fix"]:
        reasons.append(
            "no fixed release: blocked until the owner approves a dated exception"
        )
    if evidence["blocked_fix"] is not None:
        reasons.append(
            "fixed releases blocked by a pinned dependent: blocked until the owner approves a dated exception"
        )
    upgrade = f"upgrade {advisory['package']} from {advisory['version']} to a fixed version ({', '.join(advisory['fix'])})"
    if advisory["fix"]:
        suggested = upgrade + (
            f"; also: {evidence['fix_options']}"
            if evidence["fix_options"].strip()
            else ""
        )
    else:
        suggested = evidence["fix_options"]
    if evidence["blocked_fix"] is not None:
        blocked = evidence["blocked_fix"]
        suggested = (
            f"owner: approve a dated exception with blocked_by={blocked['blocked_by']}, "
            f"constraint={blocked['constraint']}, constraint_source={blocked['constraint_source']}; "
            "upgrade when the dependent's declared constraint permits a fixed release"
        )
    return {
        "key": advisory_key(advisory),
        "advisory": advisory,
        "severity": severity,
        "route": "owner" if reasons else "fix",
        "reasons": reasons,
        "dimensions": {
            "impact": {
                "class": impact,
                "probabilities": probabilities,
                "source": evidence["advisory_source"],
            },
            "preconditions": {
                "probabilities": preconditions,
                "cleared": cleared,
                "source": evidence["advisory_source"],
            },
            "exposure": {
                "scope": evidence["scope"],
                "scope_source": evidence["scope_source"],
                "reached": reached,
                "unreached": unreached,
                "code_search": evidence["code_search"],
            },
            "fix": {
                "versions": advisory["fix"],
                "options": evidence["fix_options"],
                "blocked_fix": evidence["blocked_fix"],
            },
        },
        "suggested_fix": suggested,
    }


def malicious_package(advisory: dict[str, Any]) -> bool:
    """True when the advisory is an OSV malicious-package record: its ID or an alias starts with MAL-.

    The catalogue contract has the checker report an auditor's own malicious mark the same way.
    """
    return any(
        ident.upper().startswith(MALICIOUS_PREFIX)
        for ident in (advisory["advisory"], *advisory["aliases"])
    )


def malicious_assessment(advisory: dict[str, Any], evidence: object) -> dict[str, Any]:
    """A malicious package is a supply-chain compromise: critical and the owner's, whatever its
    scope, reachability or fix. Decided in code; the severity judgment is never asked."""
    evidence = _evidence(advisory, evidence)
    return {
        "key": advisory_key(advisory),
        "advisory": advisory,
        "severity": "critical",
        "route": "owner",
        "reasons": ["malicious package (OSV MAL- record): supply-chain compromise"],
        "dimensions": {
            "impact": {
                "class": "malicious_package",
                "probabilities": {},
                "source": evidence["advisory_source"],
            },
            "preconditions": {
                "probabilities": {},
                "cleared": [],
                "source": evidence["advisory_source"],
            },
            "exposure": {
                "scope": evidence["scope"],
                "scope_source": evidence["scope_source"],
                "reached": None,
                "unreached": False,
                "code_search": evidence["code_search"],
            },
            "fix": {
                "versions": advisory["fix"],
                "options": evidence["fix_options"],
                "blocked_fix": evidence["blocked_fix"],
            },
        },
        "suggested_fix": (
            f"remove {advisory['package']} or replace it with a trusted package, and rotate every "
            "credential the environments that installed it exposed (CI and developer tokens, keys)"
            + (
                f"; also: {evidence['fix_options']}"
                if evidence["fix_options"].strip()
                else ""
            )
        ),
    }


async def assess_advisory(
    advisory: dict[str, Any], evidence: object, config: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Severity of one advisory: the frozen questions through judge(), then the fixed rubric in code.

    The questions run at their effective modes under the repo `config` (effective_judgment);
    `impact` is never configurable, so the judge is always asked. A malicious package is decided
    in code before any judgment. A failed or invalid judgment raises; it is never read as a low
    severity.
    """
    if malicious_package(advisory):
        return malicious_assessment(advisory, evidence)
    evidence = _evidence(advisory, evidence)
    require_direct_judge_route()
    state = {
        "advisory": {
            "id": advisory["advisory"],
            "aliases": advisory["aliases"],
            "ecosystem": advisory["ecosystem"],
            "package": advisory["package"],
            "version": advisory["version"],
            "fix": advisory["fix"],
            "text": evidence["advisory_text"],
            "source": evidence["advisory_source"],
        },
        "code_search": evidence["code_search"],
    }
    context = _store().DecisionContext(
        "commit", item_kind="advisory", item=advisory_key(advisory)
    )
    try:
        judgment = effective_judgment(load_judgment(SEVERITY_JUDGMENT), config)
        decided = await _decide(judgment, state, context)
    except RailsKernelError as exc:
        raise RailsKernelError(
            f"{advisory_key(advisory)}: severity judgment failed: {exc}"
        ) from exc
    return rate_advisory(advisory, evidence, decided["answers"], judgment.decisions)


def owner_report(
    assessments: list[dict[str, Any]], failures: Iterable[dict[str, Any]] = ()
) -> str:
    """The report triage halts with: each advisory, severity, evidence and suggested fix."""
    lines = [
        f"Dependency advisories need the owner ({DEPENDENCY_AUDIT}). Triage stopped; nothing was changed for them."
    ]
    for item in assessments:
        a, d = item["advisory"], item["dimensions"]
        aliases = f" ({', '.join(a['aliases'])})" if a["aliases"] else ""
        hits = (
            ", ".join(h["location"] for h in d["exposure"]["code_search"]["hits"])
            or "no hits"
        )
        pre = (
            ", ".join(
                f"{q} {p:.2f}" for q, p in d["preconditions"]["probabilities"].items()
            )
            or "not judged"
        )
        lines += [
            f"- {a['advisory']}{aliases}: {a['package']} {a['version']} ({a['ecosystem']}), lock {a['lock']}",
            f"  - Severity: {item['severity']}; why the owner: {'; '.join(item['reasons'])}",
            f"  - Impact: {d['impact']['class']} (advisory: {d['impact']['source']})",
            f"  - Preconditions (raw judgment probabilities, not calibrated confidence): {pre}; "
            f"cleared: {', '.join(d['preconditions']['cleared']) or 'none'}",
            f"  - Exposure: {d['exposure']['scope']} dependency ({d['exposure']['scope_source']}); owned code reaches "
            f"the vulnerable feature: {'no' if d['exposure']['unreached'] else 'yes or unclear'} "
            f"(queries: {', '.join(d['exposure']['code_search']['queries'])}; hits: {hits})",
            f"  - Fix availability: {', '.join(d['fix']['versions']) or 'no fixed release'}",
            f"  - Suggested fix: {item['suggested_fix']}",
        ]
        blocked = d["fix"]["blocked_fix"]
        if blocked is not None:
            lines.append(
                f"  - Pinned dependent: {blocked['blocked_by']}; declaration: {blocked['constraint']} "
                f"(source: {blocked['constraint_source']})"
            )
    for failure in failures:
        lines.append(
            f"- Exception file failure at {failure['path']}: {failure['reason']} (the owner changes the exception file)"
        )
    return "\n".join(lines)


async def triage_advisories(
    found: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any]:
    """Assess every advisory in `found` (from dependency_audit_findings) with its cited evidence.

    The severity questions run at their effective modes under the config of `found["repo"]`.
    Returns ``{halt, owner, fix, failures, report}``. Any high or critical advisory, any advisory
    with no fixed release or a fix blocked by a pinned dependent, and any exception-file failure
    halts the task with ``report`` for the owner; ``fix`` lists only unblocked low and medium
    advisories to upgrade in the same change, and ``failures`` the other checker failures to fix.
    """
    repo = found.get("repo")
    if not isinstance(repo, str) or not repo:
        raise RailsKernelError(
            "found must be dependency_audit_findings(repo)'s result, which names its repo"
        )
    keys = [advisory_key(a) for a in found["advisories"]]
    missing = sorted(set(keys) - set(evidence))
    extra = sorted(set(evidence) - set(keys))
    if missing or extra:
        raise RailsKernelError(
            f"evidence must cover exactly the advisories found; missing {missing}, unknown {extra}"
        )
    config = judgment_config(repo)
    assessed = [
        await assess_advisory(a, evidence[k], config)
        for a, k in zip(found["advisories"], keys, strict=True)
    ]
    owner = [item for item in assessed if item["route"] == "owner"]
    exceptions = [f for f in found["failures"] if f["kind"] == "exception"]
    halt = bool(owner or exceptions)
    return {
        "halt": halt,
        "owner": owner,
        "fix": [item for item in assessed if item["route"] == "fix"],
        "failures": [f for f in found["failures"] if f["kind"] != "exception"],
        "report": owner_report(owner, exceptions) if halt else "",
    }


STRUCTURE_JUDGMENT = "structure-naming"
COMMENT_LIMIT = 60000
STRUCTURE_MARKER = "<!-- omp-structure-review -->"


PAIR_QUESTION = "same_thing"
CONSUMER_QUESTION = "consumer_placement"
KIND_QUESTION = "technical_kind_grouping"
HOME_QUESTION = "home_folder"
HOME_FITS_QUESTION = "home_folder_fits"
STRUCTURE_QUESTIONS = frozenset({
    KIND_QUESTION,
    PAIR_QUESTION,
    CONSUMER_QUESTION,
    HOME_QUESTION,
    HOME_FITS_QUESTION,
})
CHOICE_QUESTIONS = frozenset({CONSUMER_QUESTION, HOME_QUESTION})
# Proposers that read the code index embed definitions, so they run with the engine's index extra.
INDEX_PROPOSERS = frozenset({"home-folder-candidates"})


def _structure_judgment() -> Judgment:
    """The structure-naming judgment: its proposal questions, the placement ones Choices, the rest bool."""
    judgment = load_judgment(STRUCTURE_JUDGMENT)
    if set(judgment.questions) != STRUCTURE_QUESTIONS or any(
        q.get("type") != ("choice" if ident in CHOICE_QUESTIONS else "bool")
        for ident, q in judgment.questions.items()
    ):
        raise RailsKernelError(
            "structure questions must be exactly these, "
            + " and ".join(sorted(CHOICE_QUESTIONS))
            + " choices and the rest bool: "
            + ", ".join(sorted(STRUCTURE_QUESTIONS))
        )
    unsplit = sorted(
        ident for ident in judgment.questions if judgment.languages(ident) is None
    )
    if unsplit:
        raise RailsKernelError(
            "structure questions run per source language, so each decision needs languages "
            f"settings: {', '.join(unsplit)}"
        )
    return judgment


def _proposals(
    repo: Path, subcommand: str, parent: str, head: str, languages: Collection[str]
) -> Any:
    """JSON a harness proposer subcommand prints for `languages`; the config's exceptions drop
    proposals."""
    runner = (
        [
            "env",
            f"UV_PROJECT_ENVIRONMENT={_engine_environment()}",
            "uv",
            "run",
            "--quiet",
            "--project",
            str(_harness_root() / ENGINE_PATH),
            "--extra",
            "index",
            "guardrails",
        ]
        if subcommand in INDEX_PROPOSERS
        else [
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from guardrails.commands.cli import main; raise SystemExit(main())",
            str(_harness_root() / ENGINE_PATH),
        ]
    )
    ok, output = run_check(
        [
            *runner,
            subcommand,
            "--repo",
            str(repo),
            "--base",
            parent,
            "--head",
            head,
            "--languages",
            ",".join(languages),
        ],
        repo,
        stdout_only=True,
    )
    if not ok:
        raise RailsKernelError(f"{subcommand} failed: {output}")
    return json.loads(output)


def _name_pairs(
    repo: Path, parent: str, head: str, languages: Collection[str]
) -> list[dict[str, Any]]:
    """Code-proposed name pairs in `languages` for the same_thing question."""
    pairs = _proposals(repo, "name-pairs", parent, head, languages).get("pairs")
    if not isinstance(pairs, list) or any(
        not isinstance(pair, dict)
        or not isinstance(pair.get("id"), str)
        or pair.get("language") not in languages
        or not _fraction(pair.get("proposer_score"))
        or set(pair.get("state") or {}) != {"first", "second"}
        for pair in pairs
    ):
        raise RailsKernelError(
            "name-pairs must emit {pairs: [{id, language, proposer_score, state}]} "
            f"in the languages asked for ({', '.join(languages)})"
        )
    return pairs


def _consumer_candidates(
    repo: Path, parent: str, head: str, languages: Collection[str]
) -> list[dict[str, Any]]:
    """Code-proposed consumer files in `languages` for the consumer_placement question."""
    found = _proposals(repo, "consumer-candidates", parent, head, languages).get(
        "candidates"
    )
    if not isinstance(found, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("path"), str)
        or item.get("language") not in languages
        or set(item.get("state") or {}) != {"file", "package"}
        for item in found
    ):
        raise RailsKernelError(
            "consumer-candidates must emit {candidates: [{path, language, state}]} "
            f"in the languages asked for ({', '.join(languages)})"
        )
    return found


def _home_candidates(
    repo: Path, parent: str, head: str, languages: Collection[str]
) -> list[dict[str, Any]]:
    """Code-index-proposed changed files in `languages` for the home_folder questions."""
    found = _proposals(repo, "home-folder-candidates", parent, head, languages).get(
        "candidates"
    )
    if not isinstance(found, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("path"), str)
        or item.get("language") not in languages
        or set(item.get("state") or {}) != {"file", "folders"}
        for item in found
    ):
        raise RailsKernelError(
            "home-folder-candidates must emit {candidates: [{path, language, state}]} "
            f"in the languages asked for ({', '.join(languages)})"
        )
    return found


def _kind_candidates(
    repo: Path, parent: str, head: str, languages: Collection[str]
) -> list[dict[str, Any]]:
    """Code-proposed files in technical-kind folders, in `languages`, for the
    technical_kind_grouping question."""
    found = _proposals(repo, "kind-candidates", parent, head, languages).get(
        "candidates"
    )
    if not isinstance(found, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("path"), str)
        or item.get("language") not in languages
        or set(item.get("state") or {}) != {"file", "folder", "importers"}
        for item in found
    ):
        raise RailsKernelError(
            "kind-candidates must emit {candidates: [{path, language, state}]} "
            f"in the languages asked for ({', '.join(languages)})"
        )
    return found


def _structure_comment(result: dict[str, Any]) -> str:
    lines = [
        STRUCTURE_MARKER,
        f"**Structure/naming review** for `{result['head']}`.",
        "Scores are raw judgment probabilities, not calibrated confidence; a same_thing "
        "score is the pair's proposer_score times its mean probability over both orders. "
        "Every enforced finding blocks merge; shadow findings are logged for review and never block.",
    ]
    for item in result["findings"]:
        shadow = " (shadow, not blocking)" if item["mode"] == "shadow" else ""
        lines.append(
            f"- `{item['item']}` · `{item['question']}`: raw {item['score']:.3f} "
            f"≥ {item['threshold']:.3f}{shadow}"
        )
    if not result["findings"]:
        lines.append(
            "- No findings recorded."
            if not result["errors"]
            else "- Review incomplete."
        )
    lines.extend(f"- Infrastructure: {error}" for error in result["errors"])
    if result["halt"]:
        lines.append(
            "**Blocked:** enforced structure findings; rails refuse merge. "
            "Fix them and rerun structure_review() on the new head."
        )
    lines.append(
        f"Full result: `<git-common-dir>/omp-structure/{result['head']}.json`."
    )
    body = "\n".join(lines)
    if len(body) > COMMENT_LIMIT:
        body = body[: COMMENT_LIMIT - 200] + "\n[Truncated; read the full result file.]"
    return body


def _post_structure_comment(repo: StrPath, head: str, result: dict[str, Any]) -> str:
    pr = _pr_at_head(repo, head, ("number",))
    endpoint = f"repos/{_github_repo(repo)}/issues/{pr['number']}/comments"
    comments = _github(repo, "api", endpoint, "--paginate")
    previous = [c for c in comments if STRUCTURE_MARKER in (c.get("body") or "")]
    endpoint = (
        f"repos/{_github_repo(repo)}/issues/comments/{previous[-1]['id']}"
        if previous
        else endpoint
    )
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=".json"
    ) as stream:
        json.dump({"body": _structure_comment(result)}, stream)
        stream.flush()
        response = _github(
            repo,
            "api",
            endpoint,
            "--method",
            "PATCH" if previous else "POST",
            "--input",
            stream.name,
        )
    url: str = response["html_url"]
    return url


async def structure_review(
    repo: StrPath, parent: str, head: str, *, target_ref: str
) -> dict[str, Any]:
    """PR-time structure judgment.

    Rails require this exact-head result and refuse merge when halt is true or it is incomplete.
    Every enforced finding halts; a shadow finding is reported and logged but never halts. An
    infrastructure error or an escalated decision leaves it incomplete.
    """
    result: dict[str, Any] = {
        "head": None,
        "parent": None,
        "status": "incomplete",
        "halt": False,
        "pairs": {},
        "kind_files": {},
        "consumers": {},
        "home_fits": {},
        "home_folders": {},
        "findings": [],
        "errors": [],
        "thresholds": None,
        "version_key": None,
    }
    published = None
    try:
        repo = Path(repo).resolve()
        head = _commit(repo, head)
        result["head"] = head
        published = _git_common_dir(repo) / "omp-structure" / f"{head}.json"
        parent = _validated_parent(repo, parent, head, target_ref)
        result["parent"] = parent
        judgment = effective_judgment(_structure_judgment(), judgment_config(repo))
        result["thresholds"] = judgment.thresholds
        result["version_key"] = judgment.version_key
        # eval's judge API exposes answers, not a reported model: the judge role is checked instead.
        result["model_note"] = (
            f"judge role checked against the tuned model {judgment.model}; "
            "response model metadata unavailable"
        )
        require_direct_judge_route()
        require_judge_model(judgment)
        review = StructureReview(judgment, result, _github_repo(repo))
        # A question the repo config turns off runs neither its proposer nor the judge.
        # Each proposer proposes only for the languages its question has settings for.
        if review.asks(KIND_QUESTION):
            await review.judge_kind_files(
                _kind_candidates(repo, parent, head, review.languages(KIND_QUESTION))
            )
        if review.asks(PAIR_QUESTION):
            await review.judge_pairs(
                _name_pairs(repo, parent, head, review.languages(PAIR_QUESTION))
            )
        if review.asks(CONSUMER_QUESTION):
            await review.judge_consumers(
                _consumer_candidates(
                    repo, parent, head, review.languages(CONSUMER_QUESTION)
                )
            )
        if review.asks(HOME_QUESTION):
            await review.judge_home_folders(
                _home_candidates(repo, parent, head, review.languages(HOME_QUESTION))
            )
    except INFRASTRUCTURE_ERRORS as exc:
        result["errors"].append(f"infrastructure: {exc}")
    except Exception as exc:
        # A bug still leaves an incomplete result and PR comment explaining it, then propagates.
        result["errors"].append(f"unexpected {type(exc).__name__}: {exc}")
        _finish_structure(repo, head, published, result)
        raise
    _finish_structure(repo, head, published, result)
    return result


def _finish_structure(
    repo: StrPath, head: str, published: Any, result: dict[str, Any]
) -> None:
    """Derive halt (enforced findings only) and status, then publish when the head resolved."""
    result["halt"] = any(item["mode"] == "enforced" for item in result["findings"])
    result["status"] = _structure_status(result)
    if published is not None:
        _publish_structure(Path(repo), head, published, result)


def _structure_status(result: dict[str, Any]) -> str:
    """blocked on any enforced finding, incomplete on any error, else pass."""
    if result["halt"]:
        return "blocked"
    return "incomplete" if result["errors"] else "pass"


def _by_language(
    proposals: list[dict[str, Any]],
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Proposals grouped by the language their proposer gave each, in language order."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for proposal in proposals:
        grouped.setdefault(proposal["language"], []).append(proposal)
    return sorted(grouped.items())


class StructureReview:
    """Judge code-proposed files and pairs through the eval kernel; record scores and findings."""

    def __init__(self, judgment: Judgment, result: dict[str, Any], repo: str) -> None:
        self.judgment = judgment
        self.questions = judgment.questions
        self.result = result
        self.repo = repo

    def asks(self, ident: str) -> bool:
        """Whether the effective judgment asks `ident`: a question the repo config turns off is
        never asked and logs nothing."""
        return ident in self.judgment.decisions

    def languages(self, ident: str) -> tuple[str, ...]:
        """The languages `ident` has settings for: its proposer proposes for these only."""
        return self.judgment.languages(ident) or ()

    async def ask(
        self,
        states: dict[str, Any],
        selected: dict[str, Any],
        intent: str,
        read: Callable[[object], float],
    ) -> dict[str, float | str]:
        """One judge_batch(): each key's read answer, or the error that left it unanswered."""
        found: dict[str, float | str] = {}
        batch = _kernel("judge_batch")(states, selected, intent=intent)
        try:
            async for key, item in batch.drain_iter():
                try:
                    if not item.ok:
                        raise RailsKernelError(str(item.error))
                    found[key] = read(item.answers)
                except INFRASTRUCTURE_ERRORS as exc:
                    found[key] = str(exc)
        finally:
            batch.close()
        return found

    def proposal_context(self, kind: str, item: str) -> Any:
        """The decision store context of one code-proposed pair or file at this PR head."""
        return _store().DecisionContext(
            "pr", repo=self.repo, commit=self.result["head"], item_kind=kind, item=item
        )

    def decide_proposal(
        self,
        ident: str,
        proposal: dict[str, Any],
        values: list[float | str | None],
        proposer: float | None = None,
    ) -> None:
        """Combine one proposal's answers (mean, times the proposer's score when it has one),
        log its decisions row and record its outcome and any finding."""
        kind, item_id, language = proposal["kind"], proposal["id"], proposal["language"]
        call = JudgmentCall.start(
            self.judgment, proposal["state"], self.proposal_context(kind, item_id)
        )
        decision = self.judgment.decision(ident, language)
        numbers = [
            value
            for value in values
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        verdict = None
        if len(numbers) < len(values):
            error = next(
                (value for value in values if isinstance(value, str)),
                f"{ident} was not answered in every order",
            )
            self.result["errors"].append(f"{item_id}: judgment: {error}")
            row = call.row(ident, None, ("error", error), language)
        else:
            mean = sum(numbers) / len(numbers)
            score = round(mean if proposer is None else proposer * mean, 6)
            row = call.row(ident, score, None, language)
            row |= {"probability": mean, "combined_score": score}
            if proposer is not None:
                row["proposer_score"] = proposer
            verdict = outcome(decision, score)
        try:
            call.log([row], [ident], {"answers": values}, language)
        except RailsKernelError as exc:
            self.result["errors"].append(f"{item_id}: {exc}")
        if verdict is not None:
            self.record_proposal(ident, proposal, row, verdict)

    def record_proposal(
        self, ident: str, proposal: dict[str, Any], row: dict[str, Any], verdict: str
    ) -> None:
        decision = self.judgment.decision(ident, proposal["language"])
        item_id, score = proposal["id"], row["combined_score"]
        self.result[proposal["record"]][item_id] = {
            "language": proposal["language"],
            "digest": _judgment_digest(proposal["state"]),
            "probability": row["probability"],
            "score": score,
            "outcome": verdict,
            **(
                {"proposer_score": row["proposer_score"]}
                if "proposer_score" in row
                else {}
            ),
        }
        if verdict == "escalate":
            self.result["errors"].append(
                f"{item_id}: {ident} escalated to {decision['fallback']}, "
                "which structure_review() does not run"
            )
        elif verdict == "yes" and ident != HOME_FITS_QUESTION:
            self.result["findings"].append({
                "item": item_id,
                "question": ident,
                "language": proposal["language"],
                "mode": decision["mode"],
                "score": score,
                "threshold": decision.get("threshold", decision.get("yes_at_least")),
            })

    async def judge_kind_files(self, candidates: list[dict[str, Any]]) -> None:
        """Each kind-folder file asks the technical_kind_grouping question once, as worded for
        its language."""
        if not candidates or not self.asks(KIND_QUESTION):
            return
        for language, group in _by_language(candidates):
            asked = self.judgment.decision(KIND_QUESTION, language).get(
                "asked_as", KIND_QUESTION
            )

            def read(answers: object, asked: str = asked) -> float:
                found: float = _probability(answers, asked, "bool")
                return found

            found = await self.ask(
                {item["path"]: item["state"] for item in group},
                {asked: self.judgment.question(KIND_QUESTION, language)},
                "Structure/naming kind-folder files",
                read,
            )
            for item in group:
                self.decide_proposal(
                    KIND_QUESTION,
                    {
                        "kind": "file",
                        "id": item["path"],
                        "language": language,
                        "state": item["state"],
                        "record": "kind_files",
                    },
                    [found.get(item["path"])],
                )

    async def judge_pairs(self, pairs: list[dict[str, Any]]) -> None:
        """Each name pair asks same_thing in both orders; score = proposer_score * mean P(true)."""
        if not pairs or not self.asks(PAIR_QUESTION):
            return
        for language, group in _by_language(pairs):
            states: dict[str, dict[str, Any]] = {}
            for pair in group:
                first, second = pair["state"]["first"], pair["state"]["second"]
                states[pair["id"] + "##ab"] = {"first": first, "second": second}
                states[pair["id"] + "##ba"] = {"first": second, "second": first}
            found = await self.ask(
                states,
                {PAIR_QUESTION: self.judgment.question(PAIR_QUESTION, language)},
                "Structure/naming name pairs",
                lambda answers: _probability(answers, PAIR_QUESTION, "bool"),
            )
            for pair in group:
                self.decide_proposal(
                    PAIR_QUESTION,
                    {
                        "kind": "pair",
                        "id": pair["id"],
                        "language": language,
                        "state": pair["state"],
                        "record": "pairs",
                    },
                    [found.get(pair["id"] + suffix) for suffix in ("##ab", "##ba")],
                    pair["proposer_score"],
                )

    async def judge_consumers(self, candidates: list[dict[str, Any]]) -> None:
        """Each candidate in both option orders; score = mean P(option)."""
        if not candidates or not self.asks(CONSUMER_QUESTION):
            return
        for language, group in _by_language(candidates):
            await self.judge_consumer_group(language, group)

    async def judge_consumer_group(
        self, language: str, candidates: list[dict[str, Any]]
    ) -> None:
        """One language's candidates, asked the consumer question as worded for it."""
        decision = self.judgment.decision(CONSUMER_QUESTION, language)
        question = self.judgment.question(CONSUMER_QUESTION, language)
        asked = decision.get("asked_as", CONSUMER_QUESTION)
        criteria = question["criteria"]

        def read(answers: object) -> float:
            found: float = _probability(answers, asked, "choice", criteria)[
                decision["option"]
            ]
            return found

        answers: dict[str, float | str] = {}
        for suffix, ordered, mark in _option_orders(criteria):
            answers |= await self.ask(
                {
                    item["path"] + suffix: {**item["state"], **mark}
                    for item in candidates
                },
                {asked: {**question, "criteria": ordered}},
                "Structure/naming consumer files",
                read,
            )
        for item in candidates:
            self.decide_proposal(
                CONSUMER_QUESTION,
                {
                    "kind": "file",
                    "id": item["path"],
                    "language": language,
                    "state": item["state"],
                    "record": "consumers",
                },
                [answers.get(item["path"] + suffix) for suffix in ("##o1", "##o2")],
            )

    async def judge_home_folders(self, candidates: list[dict[str, Any]]) -> None:
        """home_folder_fits once and home_folder in both option orders per file, as worded for
        its language; a file is flagged only when some listed folder fits and P(alternative)
        passes its threshold."""
        if not candidates or not self.asks(HOME_QUESTION):
            return
        for language, group in _by_language(candidates):
            await self.judge_home_group(language, group)

    async def judge_home_group(
        self, language: str, candidates: list[dict[str, Any]]
    ) -> None:
        """One language's candidates: the fits gate, then the home question in both orders."""
        fits = await self.ask(
            {item["path"]: item["state"] for item in candidates},
            {HOME_FITS_QUESTION: self.judgment.question(HOME_FITS_QUESTION, language)},
            "Structure/naming home folders",
            lambda answers: _probability(answers, HOME_FITS_QUESTION, "bool"),
        )
        decision = self.judgment.decision(HOME_QUESTION, language)
        question = self.judgment.question(HOME_QUESTION, language)
        criteria = question["criteria"]

        def read(answers: object) -> float:
            found: float = _probability(answers, HOME_QUESTION, "choice", criteria)[
                decision["option"]
            ]
            return found

        answers: dict[str, float | str] = {}
        for suffix, ordered, mark in _option_orders(criteria):
            answers |= await self.ask(
                {
                    item["path"] + suffix: {**item["state"], **mark}
                    for item in candidates
                },
                {HOME_QUESTION: {**question, "criteria": ordered}},
                "Structure/naming home folders",
                read,
            )
        for item in candidates:
            proposal = {
                "kind": "file",
                "id": item["path"],
                "language": language,
                "state": item["state"],
            }
            self.decide_proposal(
                HOME_FITS_QUESTION,
                {**proposal, "record": "home_fits"},
                [fits.get(item["path"])],
            )
            if self.result["home_fits"].get(item["path"], {}).get("outcome") != "yes":
                continue
            self.decide_proposal(
                HOME_QUESTION,
                {**proposal, "record": "home_folders"},
                [answers.get(item["path"] + suffix) for suffix in ("##o1", "##o2")],
            )


def _option_orders(
    criteria: dict[str, Any],
) -> tuple[tuple[str, dict[str, Any], dict[str, str]], ...]:
    """(key suffix, criteria in that order, state mark) for both option orders. The judge cache
    keys on state and question wording but not option order, so the reversed order marks its
    state; without the mark it gets the first order's cached answer back."""
    return (
        ("##o1", criteria, {}),
        ("##o2", dict(reversed(list(criteria.items()))), {"option_order": "reversed"}),
    )


def _publish_structure(
    repo: StrPath, head: str, published: Path, result: dict[str, Any]
) -> None:
    """Write the result file, post the PR comment, then rewrite the file with the final status."""
    try:
        _atomic_json(published, result)
    except INFRASTRUCTURE_ERRORS as exc:
        result["errors"].append(f"writing structure result: {exc}")
    try:
        result["prComment"] = _post_structure_comment(repo, head, result)
    except INFRASTRUCTURE_ERRORS as exc:
        result["errors"].append(f"posting structure result: {exc}")
    result["status"] = _structure_status(result)
    try:
        _atomic_json(published, result)
    except INFRASTRUCTURE_ERRORS as exc:
        result["errors"].append(f"writing structure result: {exc}")
