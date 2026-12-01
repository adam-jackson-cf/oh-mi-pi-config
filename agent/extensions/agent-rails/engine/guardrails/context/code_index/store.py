"""Content-addressed cache: definitions per file blob, vectors per embedded text.

Keys are content digests, so a cached row is never stale: changed code or a changed extractor
produces a new key, and the index holds no per-repository state.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from guardrails.context.code_index import definitions, languages
from guardrails.context.code_index.definitions import Definition
from guardrails.context.code_index.embedding import REVISION
from guardrails.foundation.decision_store import agent_dir

if TYPE_CHECKING:
    import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_definitions (
  blob TEXT NOT NULL,
  grammar TEXT NOT NULL,
  extractor TEXT NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (blob, grammar, extractor)
);
CREATE TABLE IF NOT EXISTS vectors (
  text_sha TEXT NOT NULL,
  model TEXT NOT NULL,
  vector BLOB NOT NULL,
  PRIMARY KEY (text_sha, model)
);
"""


def cache_path() -> Path:
    return agent_dir() / "agent-rails" / "code-index.db"


@cache
def extractor() -> str:
    """Digest of the extraction code: an extractor change re-extracts every file."""
    digest = hashlib.sha256()
    for module in (definitions, languages):
        digest.update(Path(module.__file__ or "").read_bytes())
    return digest.hexdigest()


def connect() -> sqlite3.Connection:
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA)
    return connection


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def cached_definitions(
    blobs: list[tuple[str, str]],
) -> dict[tuple[str, str], list[dict[str, object]]]:
    """(blob, grammar) -> stored definition rows, for the pairs already extracted."""
    found: dict[tuple[str, str], list[dict[str, object]]] = {}
    with closing(connect()) as connection:
        for blob, grammar in blobs:
            row = connection.execute(
                "SELECT payload FROM file_definitions "
                "WHERE blob = ? AND grammar = ? AND extractor = ?",
                (blob, grammar, extractor()),
            ).fetchone()
            if row is not None:
                found[blob, grammar] = json.loads(row[0])
    return found


def save_definitions(rows: dict[tuple[str, str], list[Definition]]) -> None:
    with closing(connect()) as connection, connection:
        connection.executemany(
            "INSERT OR REPLACE INTO file_definitions VALUES (?, ?, ?, ?)",
            [
                (blob, grammar, extractor(), json.dumps([d.as_json() for d in found]))
                for (blob, grammar), found in rows.items()
            ],
        )


def cached_vectors(shas: list[str]) -> dict[str, np.ndarray]:
    import numpy as np

    found = {}
    with closing(connect()) as connection:
        for sha in shas:
            row = connection.execute(
                "SELECT vector FROM vectors WHERE text_sha = ? AND model = ?",
                (sha, REVISION),
            ).fetchone()
            if row is not None:
                found[sha] = np.frombuffer(row[0], dtype=np.float32)
    return found


def save_vectors(rows: dict[str, np.ndarray]) -> None:
    with closing(connect()) as connection, connection:
        connection.executemany(
            "INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)",
            [(sha, REVISION, vector.tobytes()) for sha, vector in rows.items()],
        )
