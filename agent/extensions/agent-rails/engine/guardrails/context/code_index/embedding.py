"""The pinned code-embedding model: installed at deploy, verified and loaded offline at check time."""

from __future__ import annotations

import hashlib
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from guardrails.foundation.decision_store import agent_dir

if TYPE_CHECKING:
    import numpy as np
    from fastembed import TextEmbedding

MODEL = "jinaai/jina-embeddings-v2-base-code"
REVISION = "516f4baf13dec4ddddda8631e019b5737c8bc250"
DIMENSIONS = 768
# sha256 of every file that shapes a vector; a different file means a different model.
FILES = {
    "onnx/model.onnx": "63363fc178428b74620c6f3780cbc7191883fa5c7f84c0945c45eb5c4256733b",
    "tokenizer.json": "b01c78a902aa4facb2f47f95449f48e2f7bbfea5d2472ee2f6ce92323c6f86e5",
    "tokenizer_config.json": "f477aeb15ff9f78d3c1ddf2361d2b0b8b20cf55220f839f29a37f3a18efddd89",
    "special_tokens_map.json": "06e405a36dfe4b9604f484f6a1e619af1a7f7d09e34a8555eb0b77b66318067f",
    "config.json": "e426aa684c7f9a95c5f020aa855faf93a24f065f5fad0c9e17b124670cabdea6",
}
# Embedded text per definition: signature, docstring and the start of the body.
MAX_EMBED_CHARS = 1500
BATCH = 32


class ModelError(RuntimeError):
    pass


def model_dir() -> Path:
    return agent_dir() / "agent-rails" / "models"


def snapshot() -> Path:
    folder = "models--" + MODEL.replace("/", "--")
    return model_dir() / folder / "snapshots" / REVISION


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def problems() -> list[str]:
    """Each pinned file that is missing or differs from its digest."""
    found = []
    for name, expected in FILES.items():
        path = snapshot() / name
        if not path.is_file():
            found.append(f"{name} is missing from {snapshot()}")
        elif _sha256(path) != expected:
            found.append(f"{name} does not match its pinned sha256")
    return found


def install() -> list[str]:
    """Fetch the pinned revision's files into the agent dir; the deploy step runs this, never a
    check. The revision is named, so a newer default branch on the hub never changes what lands."""
    from huggingface_hub import snapshot_download

    snapshot_download(
        MODEL, revision=REVISION, cache_dir=str(model_dir()), allow_patterns=list(FILES)
    )
    return problems()


@cache
def model() -> TextEmbedding:
    from fastembed import TextEmbedding

    found = problems()
    if found:
        raise ModelError(
            "the code-embedding model is not installed as pinned: "
            + "; ".join(found)
            + ". Run `guardrails code-index install-model` (the deploy step does this)."
        )
    # Load the verified snapshot itself, never whatever revision the cache's refs name.
    return TextEmbedding(MODEL, specific_model_path=str(snapshot()))


def embed(texts: list[str]) -> np.ndarray:
    """Unit-length vectors, one row per text."""
    import numpy as np

    if not texts:
        return np.zeros((0, DIMENSIONS), dtype=np.float32)
    rows = np.asarray(
        list(
            model().embed([text[:MAX_EMBED_CHARS] for text in texts], batch_size=BATCH)
        ),
        dtype=np.float32,
    )
    norms = np.linalg.norm(rows, axis=1, keepdims=True)
    return rows / np.where(norms == 0, 1, norms)
