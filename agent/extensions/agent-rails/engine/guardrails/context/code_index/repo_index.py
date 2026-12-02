"""Build the definition index of one tree, optionally overlaid with proposed file contents."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from guardrails.context.code_index import store
from guardrails.context.code_index.definitions import Definition, extract
from guardrails.context.code_index.embedding import embed
from guardrails.context.code_index.languages import grammar_for
from guardrails.foundation.inventory import InventoryError, matches_any
from guardrails.host.process import run_bytes

if TYPE_CHECKING:
    import numpy as np

# Definitions shorter than this carry too little behaviour to compare; tune as an arm.
MIN_LINES = 3


@dataclass(frozen=True)
class Index:
    definitions: list[Definition]
    vectors: np.ndarray

    def position(self, key: str) -> int | None:
        return next(
            (i for i, item in enumerate(self.definitions) if item.key == key), None
        )

    def folder(self, position: int) -> str:
        return str(PurePosixPath(self.definitions[position].path).parent)


def _git(repo: Path, *args: str, data: bytes = b"") -> bytes:
    result = run_bytes(["git", "-C", str(repo), *args], data=data, check=False)
    if result.returncode:
        raise InventoryError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def changed_paths(
    repo: Path,
    base: str,
    head: str,
    excluded_paths: list[str] | None = None,
) -> list[str]:
    """Code files the range adds, modifies or renames, at their head paths."""
    excluded = excluded_paths or []
    rows = _git(
        repo, "diff", "--name-only", "-z", "--diff-filter=AMR", base, head, "--"
    )
    return sorted(
        path
        for path in rows.decode().split("\0")
        if path and grammar_for(path) and not matches_any(path, excluded)
    )


def tree_blobs(
    repo: Path, tree: str, excluded_paths: list[str] | None = None
) -> dict[str, str]:
    """path -> blob id for every tracked code file in a tree."""
    excluded = excluded_paths or []
    found = {}
    for row in _git(repo, "ls-tree", "-r", "-z", tree).decode().split("\0"):
        if not row:
            continue
        meta, path = row.split("\t", 1)
        mode, kind, blob = meta.split()
        if (
            kind == "blob"
            and mode != "120000"
            and grammar_for(path)
            and not matches_any(path, excluded)
        ):
            found[path] = blob
    return found


def blob_id(text: str) -> str:
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def read_blobs(repo: Path, blobs: list[str]) -> dict[str, str]:
    out = _git(
        repo, "cat-file", "--batch", data="".join(f"{b}\n" for b in blobs).encode()
    )
    texts, offset = {}, 0
    for blob in blobs:
        header_end = out.index(b"\n", offset)
        size = int(out[offset:header_end].split()[2])
        start = header_end + 1
        texts[blob] = out[start : start + size].decode(errors="replace")
        offset = start + size + 1
    return texts


def _extracted(
    repo: Path, files: dict[str, str], overlay: dict[str, str]
) -> list[Definition]:
    grammar = {path: grammar_for(path) or "" for path in files}
    keys = sorted({(blob, grammar[path]) for path, blob in files.items()})
    cached = store.cached_definitions(keys)
    missing = [key for key in keys if key not in cached]
    texts = overlay_blobs(overlay)
    texts |= read_blobs(repo, sorted({blob for blob, _ in missing} - set(texts)))
    some_path = {(files[path], grammar[path]): path for path in files}
    fresh = {key: extract(some_path[key], texts[key[0]], key[1]) for key in missing}
    store.save_definitions(fresh)
    rows = cached | {
        key: [item.as_json() for item in found] for key, found in fresh.items()
    }
    return [
        Definition(**{**row, "path": path})
        for path in sorted(files)
        for row in rows[files[path], grammar[path]]
    ]


def overlay_blobs(overlay: dict[str, str]) -> dict[str, str]:
    return {blob_id(text): text for text in overlay.values()}


def embedding_text(item: Definition) -> str:
    """The definition's code once. The code holds the signature, and a Python docstring; a
    comment docstring sits outside it and leads. Repeating either would spend the model's
    character budget before the body."""
    if item.docstring and item.docstring not in item.text:
        return f"{item.docstring}\n{item.text}"
    return item.text


def vectors_for(found: list[Definition]) -> np.ndarray:
    import numpy as np

    shas = [store.text_sha(embedding_text(item)) for item in found]
    cached = store.cached_vectors(sorted(set(shas)))
    todo = sorted(
        {
            sha: item
            for sha, item in zip(shas, found, strict=True)
            if sha not in cached
        }.items()
    )
    if todo:
        fresh = embed([embedding_text(item) for _, item in todo])
        new = {sha: fresh[i] for i, (sha, _) in enumerate(todo)}
        store.save_vectors(new)
        cached |= new
    return np.stack([cached[sha] for sha in shas]) if shas else embed([])


def build(
    repo: Path,
    tree: str = "HEAD",
    overlay: dict[str, str] | None = None,
    min_lines: int = MIN_LINES,
    excluded_paths: list[str] | None = None,
) -> Index:
    """The index of every owned code definition at `tree`, with `overlay` files replacing theirs."""
    excluded = excluded_paths or []
    overlay = {
        path: text
        for path, text in (overlay or {}).items()
        if grammar_for(path) and not matches_any(path, excluded)
    }
    files = tree_blobs(repo, tree, excluded) | {
        path: blob_id(text) for path, text in overlay.items()
    }
    found = [
        item for item in _extracted(repo, files, overlay) if item.lines >= min_lines
    ]
    return Index(found, vectors_for(found))
