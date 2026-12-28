import io
import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
from sentence_transformers import SentenceTransformer

MODEL_NAME = "all-MiniLM-L6-v2"
EMBED_BATCH_SIZE = max(1, int(os.environ.get("REPOLENS_EMBED_BATCH_SIZE", "64")))
_model: SentenceTransformer | None = None
_model_lock = threading.Lock()


def get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                print(f"[EMBED] Loading model '{MODEL_NAME}' (first run may download it)…")
                _model = SentenceTransformer(MODEL_NAME)
                print("[EMBED] Model ready.")
    return _model


def _array_to_bytes(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    np.save(buf, arr.astype(np.float32))
    return buf.getvalue()


def _bytes_to_array(data: bytes) -> np.ndarray:
    buf = io.BytesIO(data)
    return np.load(buf)


def embed_text(text: str) -> np.ndarray:
    model = get_model()
    vec = model.encode(text, normalize_embeddings=True)
    return vec.astype(np.float32)


def embed_symbols(
    conn: sqlite3.Connection,
    repo_id: int,
    *,
    batch_size: int = EMBED_BATCH_SIZE,
    on_progress: Callable[[int, int], None] | None = None,
) -> int:
    batch_size = max(1, batch_size)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT s.id
        FROM symbols s
        JOIN files f ON f.id = s.file_id
        LEFT JOIN embeddings e ON e.symbol_id = s.id
        WHERE f.repo_id = ?
          AND e.symbol_id IS NULL
        ORDER BY s.id
    """, (repo_id,))
    pending_ids = [row["id"] for row in cursor.fetchall()]

    total = len(pending_ids)
    if total == 0:
        return 0

    print(f"[EMBED] Embedding {total} symbols in batches of {batch_size}…")
    model = get_model()
    saved = 0

    for start in range(0, total, batch_size):
        chunk_ids = pending_ids[start:start + batch_size]
        placeholders = ",".join("?" for _ in chunk_ids)
        cursor.execute(
            f"SELECT id, kind, name, source FROM symbols WHERE id IN ({placeholders}) ORDER BY id",
            chunk_ids,
        )
        rows = cursor.fetchall()
        if not rows:
            continue

        ids = [row["id"] for row in rows]
        texts = [f"{row['kind']} {row['name']}:\n{row['source'][:1000]}" for row in rows]

        vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        payload = [
            (sym_id, _array_to_bytes(np.asarray(vec, dtype=np.float32)))
            for sym_id, vec in zip(ids, vectors)
        ]
        cursor.executemany(
            "INSERT OR REPLACE INTO embeddings (symbol_id, vector) VALUES (?, ?)",
            payload,
        )
        conn.commit()
        saved += len(payload)
        if on_progress is not None:
            on_progress(saved, total)

    print(f"[EMBED] Saved {saved} embeddings.")
    return saved


def search(
    conn: sqlite3.Connection,
    repo_id: int,
    query: str,
    top_k: int = 5,
) -> list[dict]:
    cursor = conn.cursor()
    query_vec = embed_text(query)

    cursor.execute("""
        SELECT
            e.symbol_id,
            e.vector,
            s.name    AS symbol_name,
            s.kind,
            s.start_line,
            s.end_line,
            s.source,
            f.path    AS file_path
        FROM embeddings e
        JOIN symbols  s ON s.id = e.symbol_id
        JOIN files    f ON f.id = s.file_id
        WHERE f.repo_id = ?
    """, (repo_id,))
    rows = cursor.fetchall()

    if not rows:
        return []

    vecs = np.stack([_bytes_to_array(row["vector"]) for row in rows])
    scores = vecs @ query_vec
    top_indices = np.argsort(scores)[::-1][:top_k]

    results = []
    for idx in top_indices:
        row = rows[int(idx)]
        results.append({
            "file_path":   row["file_path"],
            "symbol_name": row["symbol_name"],
            "kind":        row["kind"],
            "start_line":  row["start_line"],
            "end_line":    row["end_line"],
            "score":       float(scores[idx]),
            "snippet":     row["source"][:300],
        })

    return results
