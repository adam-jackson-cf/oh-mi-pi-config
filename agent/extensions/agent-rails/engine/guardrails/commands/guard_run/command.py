from __future__ import annotations

import argparse
import shlex
import tempfile
from pathlib import Path
from typing import Any

from guardrails.checker.real_home import changed_entries, guarded_env, snapshot
from guardrails.context.config.reader import checker_settings, tests_settings
from guardrails.foundation.findings import CONFIG_LABEL, Finding, config_label
from guardrails.foundation.inventory import as_list
from guardrails.host.process import run_attached

USER_DATA = "TEST.user-data-guard"
ISOLATION = "TEST.t1-isolation"
PROPAGATION = "TEST.failure-propagation"
CHECKER = "guard_run"
LISTED_CHANGES = 10


class GuardError(Exception):
    pass


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    command: list[str] = []
    if "--" in argv:
        split = argv.index("--")
        argv, command = argv[:split], argv[split + 1 :]
    parser = argparse.ArgumentParser(prog="guardrails guard-run", add_help=False)
    parser.add_argument("--tier")
    parser.add_argument("--network-none", action="store_true")
    options, _ = parser.parse_known_args(argv)
    return options, command


def resolve_command(
    options: argparse.Namespace, command: list[str], config: dict[str, Any]
) -> list[str]:
    if command:
        return command
    if not options.tier:
        raise GuardError("pass --tier <tier> or a command after '--'")
    tiers = tests_settings(config, "tiers")
    tier = tiers.get(options.tier) if isinstance(tiers, dict) else None
    text = tier.get("command") if isinstance(tier, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise GuardError(
            f"tests.tiers.{options.tier}.command is not set in {CONFIG_LABEL}"
        )
    return shlex.split(text)


def network_prefix(opts: dict[str, Any], home: Path) -> list[str] | None:
    value = opts.get("network_none_command")
    prefix = shlex.split(value) if isinstance(value, str) else as_list(value)
    return [part.replace("{home}", str(home)) for part in prefix] or None


def user_data_finding(changed: list[str]) -> Finding:
    listed = "; ".join(changed[:LISTED_CHANGES])
    more = len(changed) - LISTED_CHANGES
    suffix = f"; and {more} more" if more > 0 else ""
    return Finding(
        USER_DATA,
        "~",
        f"the test command changed real user data: {listed}{suffix}",
        "make the tests write only under HOME/XDG or a temporary directory they create",
    )


def run(repo: Path, config: dict[str, Any], argv: list[str]) -> list[Finding]:
    opts = checker_settings(config, CHECKER)
    options, command = parse(argv)
    try:
        command = resolve_command(options, command, config)
    except GuardError as error:
        return [
            Finding(
                USER_DATA,
                config_label("tests"),
                str(error),
                "name the command to guard",
            )
        ]
    watched = as_list(opts.get("watch"))
    if not watched:
        return [
            Finding(
                USER_DATA,
                config_label("checkers"),
                "checkers.guard_run.watch names no real-home paths to protect",
                "list the user-data paths the product and its tools write, relative to home",
            )
        ]
    ignore = as_list(opts.get("ignore"))
    real_home = Path.home()
    with tempfile.TemporaryDirectory(prefix="agent-rails-guard-") as scratch:
        env, home = guarded_env(Path(scratch))
        if options.network_none:
            prefix = network_prefix(opts, home)
            if prefix is None:
                return [
                    Finding(
                        ISOLATION,
                        config_label("checkers"),
                        "--network-none needs checkers.guard_run.network_none_command",
                        "set it in .agentrails/config.json to the container or sandbox prefix that "
                        "denies network access",
                    )
                ]
            command = [*prefix, *command]
        before = snapshot(real_home, watched, ignore)
        try:
            returncode = run_attached(
                command, cwd=repo, env=env, check=False
            ).returncode
        except OSError as error:
            return [
                Finding(
                    PROPAGATION, command[0], f"cannot start: {error}", "fix the command"
                )
            ]
        after = snapshot(real_home, watched, ignore)
    found = []
    changed = changed_entries(before, after)
    if changed:
        found.append(user_data_finding(changed))
    if returncode != 0:
        found.append(
            Finding(
                PROPAGATION,
                command[0],
                f"guarded command exited {returncode}: {shlex.join(command)}",
                "fix the failing tests; the guard never turns a failure into a pass",
            )
        )
    return found
