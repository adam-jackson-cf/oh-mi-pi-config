from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from guardrails.context.config import validator
from guardrails.context.config.validator import ConfigError
from guardrails.foundation.findings import catalogue_rules

DESCRIPTION = """Validate an agent-rails config (<main checkout>/.agentrails/config.json).

Each problem is a CONFIG.complete problem: a value missing, malformed or contradicting an approval.

  --repo DIR                     the main checkout's config, checked against DIR's origin
                                 and against the language packs DIR's checkout holds:
                                 checkers.check.run may not name a step for a missing pack
  --file PATH [--slug OWNER/NAME]  any config file; --slug checks repo.slug against it
  --section NAME --file PATH     one section value
  --list-rules                   the code-check rule ids gates.rules may switch off
  --list-questions               the judgment questions the judgments section may override
  --needed-approvals PATH [--previous PATH]  the owner approvals a tests section needs
                                 for fast-tier limits raised over the previous section

A check prints one JSON line {ok, kind, path, problems}; it exits 0 when ok and 1 otherwise.
kind is ok, missing, invalid, unresolved or outside. A list prints one JSON line,
{rules: [{id, summary}]}, {questions: [{key, mode, shadowable}]} or
{approvals: [{kind, target, detail}]}, and exits 0.
"""


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="guardrails config-check",
        description=DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    target = root.add_mutually_exclusive_group(required=True)
    target.add_argument("--repo", type=Path, help="a directory in the repository")
    target.add_argument("--file", type=Path, help="a config or section file")
    target.add_argument(
        "--list-rules", action="store_true", help="list the switchable code rules"
    )
    target.add_argument(
        "--list-questions",
        action="store_true",
        help="list the configurable judgment questions",
    )
    target.add_argument(
        "--needed-approvals",
        type=Path,
        metavar="PATH",
        help="list the owner approvals a tests section file needs",
    )
    root.add_argument("--slug", help="the lowercase GitHub owner/name of the origin")
    root.add_argument("--section", choices=validator.CHECKED_SECTIONS)
    root.add_argument(
        "--previous", type=Path, metavar="PATH", help="the previous tests section file"
    )
    return root


def outcome(kind: str, path: Path | None, problems: list[str]) -> dict[str, Any]:
    return {
        "ok": kind == "ok",
        "kind": kind,
        "path": None if path is None else str(path),
        "problems": problems,
    }


def checked_file(path: Path, slug: str | None, section: str | None) -> dict[str, Any]:
    value = validator.read_config(path)
    problems = (
        validator.validate(value, origin=slug)
        if section is None
        else validator.validate_section(section, value)
    )
    return outcome("invalid" if problems else "ok", path, problems)


def listed_rules() -> dict[str, Any]:
    summaries = {rule["id"]: rule.get("summary", "") for rule in catalogue_rules()}
    return {
        "rules": [
            {"id": ident, "summary": summaries[ident]}
            for ident in sorted(validator.code_check_rules())
        ]
    }


def listed_questions() -> dict[str, Any]:
    return {
        "questions": [
            {"key": key, "mode": question.mode, "shadowable": question.shadowable}
            for key, question in sorted(validator.offered_questions().items())
        ]
    }


def checked(args: argparse.Namespace) -> dict[str, Any]:
    try:
        if args.repo is not None:
            validator.load_config(args.repo)
            return outcome("ok", validator.config_path(args.repo), [])
        return checked_file(args.file, args.slug, args.section)
    except ConfigError as error:
        return outcome(error.kind, error.path, error.problems)


def tests_section(path: Path) -> dict[str, Any]:
    value = validator.read_config(path)
    if not isinstance(value, dict):
        raise ConfigError("invalid", path, ["tests: must be an object"])
    return value


def needed(path: Path, previous: Path | None) -> tuple[dict[str, Any], int]:
    try:
        tests = tests_section(path)
        recorded = None if previous is None else tests_section(previous)
    except ConfigError as error:
        return outcome(error.kind, error.path, error.problems), 1
    return {"approvals": validator.needed_approvals(tests, recorded)}, 0


def main(argv: list[str]) -> int:
    root = parser()
    args = root.parse_args(argv)
    listing = (
        args.list_rules or args.list_questions or args.needed_approvals is not None
    )
    if listing and (args.slug is not None or args.section is not None):
        root.error(
            "--list-rules, --list-questions and --needed-approvals take no other option"
        )
    if args.previous is not None and args.needed_approvals is None:
        root.error("--previous goes with --needed-approvals")
    if args.needed_approvals is not None:
        result, code = needed(args.needed_approvals, args.previous)
        print(json.dumps(result))
        return code
    if listing:
        print(json.dumps(listed_rules() if args.list_rules else listed_questions()))
        return 0
    if args.repo is not None and (args.slug is not None or args.section is not None):
        root.error("--slug and --section go with --file, not --repo")
    if args.slug is not None and args.section is not None:
        root.error("--slug checks a whole config; drop it with --section")
    if args.slug is not None and not validator.SLUG.fullmatch(args.slug):
        root.error(f"--slug {args.slug!r} is not a lowercase owner/name")
    result = checked(args)
    print(json.dumps(result))
    return 0 if result["ok"] else 1
