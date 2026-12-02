from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from guardrails.commands.config import rule_packs
from guardrails.context.config import packs, validator
from guardrails.context.config.validator import ConfigError
from guardrails.foundation.findings import catalogue_rules
from guardrails.foundation.inventory import InventoryError

DESCRIPTION = """Validate an agent-rails config (<main checkout>/.agentrails/config.json).

Each problem is a CONFIG.complete problem: a value missing, malformed or contradicting an approval.

  --repo DIR                     the main checkout's config, checked against DIR's origin
                                 and against the language packs DIR's checkout holds:
                                 checkers.check.run may not name a step for a missing pack
  --file PATH [--slug OWNER/NAME]  any config file; --slug checks repo.slug against it
  --file PATH --checkout DIR     a candidate config, checked against DIR's origin and packs
  --section NAME --file PATH     one section value
  --list-rules DIR               the code-check rule ids gates.rules may switch off that
                                 apply to the language packs DIR's checkout holds, and
                                 each one that does not, with its reason
  --list-questions               the judgment questions the judgments section may override
  --needed-approvals PATH [--previous PATH]  the owner approvals a tests section needs
                                 for fast-tier limits raised over the previous section

A check prints one JSON line {ok, kind, path, problems}; it exits 0 when ok and 1 otherwise.
kind is ok, missing, invalid, unresolved or outside. A list prints one JSON line,
{rules: [{id, summary}], not_applicable: [{id, reason}]}, {questions: [{key, mode, shadowable}]} or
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
        "--list-rules",
        type=Path,
        metavar="DIR",
        help="list the switchable code rules for a repository's language packs",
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
    root.add_argument(
        "--checkout", type=Path, help="validate a candidate for this checkout"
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


def listed_rules(present: frozenset[str], paths: list[str]) -> dict[str, Any]:
    summaries = {rule["id"]: rule.get("summary", "") for rule in catalogue_rules()}
    rules: list[dict[str, str]] = []
    excluded: list[dict[str, str]] = []
    for ident in sorted(validator.code_check_rules()):
        reason = rule_packs.not_applicable_reason(ident, present, paths)
        if reason is None:
            rules.append({"id": ident, "summary": summaries[ident]})
        else:
            excluded.append({"id": ident, "reason": reason})
    return {"rules": rules, "not_applicable": excluded}


def repo_rules(repo: Path) -> dict[str, Any]:
    paths = packs.owned_paths(repo, {})
    return listed_rules(packs.packs_of(repo, paths), paths)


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
        if args.checkout is not None:
            validator.load_config(args.checkout, file=args.file)
            return outcome("ok", args.file, [])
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


def check_options(root: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.checkout is not None and (
        args.file is None or args.slug is not None or args.section is not None
    ):
        root.error("--checkout requires --file with no --slug or --section")
    if args.repo is not None and (args.slug is not None or args.section is not None):
        root.error("--slug and --section go with --file, not --repo")
    if args.slug is not None and args.section is not None:
        root.error("--slug checks a whole config; drop it with --section")
    if args.slug is not None and not validator.SLUG.fullmatch(args.slug):
        root.error(f"--slug {args.slug!r} is not a lowercase owner/name")


def main(argv: list[str]) -> int:
    root = parser()
    args = root.parse_args(argv)
    check_options(root, args)
    listing = (
        args.list_rules is not None
        or args.list_questions
        or args.needed_approvals is not None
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
    if args.list_rules is not None:
        try:
            print(json.dumps(repo_rules(args.list_rules)))
        except InventoryError as error:
            root.error(f"--list-rules {args.list_rules}: {error}")
        return 0
    if listing:
        print(json.dumps(listed_questions()))
        return 0
    result = checked(args)
    print(json.dumps(result))
    return 0 if result["ok"] else 1
