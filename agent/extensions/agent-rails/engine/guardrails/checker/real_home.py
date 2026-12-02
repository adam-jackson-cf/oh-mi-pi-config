from __future__ import annotations

import os
from pathlib import Path

from guardrails.foundation.child_env import repo_environment
from guardrails.foundation.inventory import matches_any

XDG_DIRS = {
    "XDG_CONFIG_HOME": "config",
    "XDG_DATA_HOME": "data",
    "XDG_CACHE_HOME": "cache",
    "XDG_STATE_HOME": "state",
    "XDG_RUNTIME_DIR": "runtime",
}

Snapshot = dict[str, tuple[str, int, int]]


def guarded_env(root: Path) -> tuple[dict[str, str], Path]:
    home = root / "home"
    home.mkdir()
    env = repo_environment()
    env.update(HOME=str(home), USERPROFILE=str(home))
    for name, folder in XDG_DIRS.items():
        target = root / "xdg" / folder
        target.mkdir(parents=True, mode=0o700)
        env[name] = str(target)
    return env, home


def snapshot(real_home: Path, watched: list[str], ignore: list[str]) -> Snapshot:
    entries: Snapshot = {}
    for relative in watched:
        root = real_home / relative
        record(real_home, root, ignore, entries)
        if root.is_dir() and not root.is_symlink():
            record_tree(real_home, root, ignore, entries)
    return entries


def record_tree(
    real_home: Path, root: Path, ignore: list[str], entries: Snapshot
) -> None:
    for directory, folders, files in os.walk(root):
        for name in [*folders, *files]:
            record(real_home, Path(directory) / name, ignore, entries)


def record(real_home: Path, path: Path, ignore: list[str], entries: Snapshot) -> None:
    key = path.relative_to(real_home).as_posix()
    if matches_any(key, ignore):
        return
    try:
        stat = path.lstat()
    except OSError:
        return
    kind = "link" if path.is_symlink() else "dir" if path.is_dir() else "file"
    entries[key] = (kind, 0 if kind == "dir" else stat.st_size, stat.st_mtime_ns)


def changed_entries(before: Snapshot, after: Snapshot) -> list[str]:
    changed = []
    for key in sorted(set(before) | set(after)):
        if key not in after:
            changed.append(f"removed {key}")
        elif key not in before:
            changed.append(f"added {key}")
        elif before[key] != after[key] and after[key][0] != "dir":
            changed.append(f"modified {key}")
    return changed
