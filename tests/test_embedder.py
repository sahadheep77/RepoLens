import numpy as np
import pytest

from app.embedder import _array_to_bytes, _bytes_to_array, embed_text


class TestSerialization:

    def test_round_trip(self):
        original = np.array([0.1, 0.2, 0.3, 0.4], dtype=np.float32)
        blob = _array_to_bytes(original)
        restored = _bytes_to_array(blob)
        np.testing.assert_array_almost_equal(original, restored)

    def test_returns_bytes(self):
        arr = np.zeros(10, dtype=np.float32)
        result = _array_to_bytes(arr)
        assert isinstance(result, bytes)

    def test_large_vector(self):
        big = np.random.rand(384).astype(np.float32)
        blob = _array_to_bytes(big)
        restored = _bytes_to_array(blob)
        np.testing.assert_array_almost_equal(big, restored)


class TestCosineSimilarity:

    def test_identical_vectors_have_similarity_1(self):
        v = np.array([1.0, 0.0, 0.0], dtype=np.float32)
        v_norm = v / np.linalg.norm(v)
        score = float(v_norm @ v_norm)
        assert abs(score - 1.0) < 1e-6

    def test_orthogonal_vectors_have_similarity_0(self):
        a = np.array([1.0, 0.0], dtype=np.float32)
        b = np.array([0.0, 1.0], dtype=np.float32)
        score = float(a @ b)
        assert abs(score) < 1e-6

    def test_opposite_vectors_have_negative_similarity(self):
        a = np.array([1.0, 0.0], dtype=np.float32)
        b = np.array([-1.0, 0.0], dtype=np.float32)
        score = float(a @ b)
        assert abs(score - (-1.0)) < 1e-6

    def test_batch_dot_product(self):
        stored = np.array([
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.7, 0.7, 0.0, 0.0],
        ], dtype=np.float32)

        query = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        scores = stored @ query

        assert abs(scores[0] - 1.0) < 1e-6
        assert abs(scores[1]) < 1e-6
        assert scores[2] > 0


class TestEmbedText:

    def test_embed_returns_array(self):
        vec = embed_text("def login(user, password): pass")
        assert isinstance(vec, np.ndarray)
        assert vec.dtype == np.float32

    def test_embed_is_normalized(self):
        vec = embed_text("def logout(): pass")
        norm = float(np.linalg.norm(vec))
        assert abs(norm - 1.0) < 1e-5

    def test_similar_queries_closer_than_different(self):
        login1 = embed_text("user login function")
        login2 = embed_text("authenticate user credentials")
        unrelated = embed_text("sort a list of numbers in ascending order")

        sim_login = float(login1 @ login2)
        sim_unrelated = float(login1 @ unrelated)

        assert sim_login > sim_unrelated, (
            f"Expected login similarity ({sim_login:.3f}) > "
            f"unrelated similarity ({sim_unrelated:.3f})"
        )


class TestGetModelConcurrency:

    def test_get_model_loads_only_once_under_concurrency(self, monkeypatch):
        import threading
        import time
        from app import embedder

        monkeypatch.setattr(embedder, "_model", None)
        load_count = 0
        count_lock = threading.Lock()
        barrier = threading.Barrier(6)
        results = []

        def fake_ctor(name):
            nonlocal load_count
            time.sleep(0.05)
            with count_lock:
                load_count += 1
            return object()

        monkeypatch.setattr(embedder, "SentenceTransformer", fake_ctor)

        def worker():
            barrier.wait()
            results.append(embedder.get_model())

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert load_count == 1
        assert len({id(r) for r in results}) == 1


class TestEmbedSymbolsBatching:

    def test_embed_symbols_batches_commits_and_reports_progress(self, tmp_path, monkeypatch):
        from app import database, embedder

        monkeypatch.setattr(database, "DB_PATH", tmp_path / "batch.db")
        monkeypatch.setattr(database, "_initialized", False)
        conn = database.get_connection()
        try:
            cur = conn.cursor()
            cur.execute("INSERT INTO repos (url, clone_path, status) VALUES (?, ?, 'INDEXING')", ("https://github.com/o/r", str(tmp_path)))
            repo_id = cur.lastrowid
            cur.execute("INSERT INTO files (repo_id, path, language, file_hash) VALUES (?, 'a.py', 'python', 'h1')", (repo_id,))
            file_id = cur.lastrowid
            for i in range(5):
                cur.execute(
                    "INSERT INTO symbols (file_id, kind, name, start_line, end_line, source) VALUES (?, 'function', ?, 1, 2, ?)",
                    (file_id, f"fn_{i}", f"def fn_{i}(): pass"),
                )
            conn.commit()

            batch_sizes = []
            progress_calls = []

            class FakeModel:
                def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
                    batch_sizes.append(len(texts))
                    return np.ones((len(texts), 4), dtype=np.float32)

            monkeypatch.setattr(embedder, "get_model", lambda: FakeModel())

            saved = embedder.embed_symbols(
                conn,
                repo_id,
                batch_size=2,
                on_progress=lambda done, total: progress_calls.append((done, total)),
            )
            assert saved == 5
            assert batch_sizes == [2, 2, 1]
            assert progress_calls == [(2, 5), (4, 5), (5, 5)]

            # Re-running skips symbols already embedded (LEFT JOIN check)
            assert embedder.embed_symbols(conn, repo_id, batch_size=2) == 0
        finally:
            conn.close()

    def test_embed_symbols_preserves_committed_batches_on_mid_run_error(self, tmp_path, monkeypatch):
        from app import database, embedder

        monkeypatch.setattr(database, "DB_PATH", tmp_path / "partial.db")
        monkeypatch.setattr(database, "_initialized", False)
        conn = database.get_connection()
        try:
            cur = conn.cursor()
            cur.execute("INSERT INTO repos (url, clone_path, status) VALUES (?, ?, 'INDEXING')", ("https://github.com/o/r2", str(tmp_path)))
            repo_id = cur.lastrowid
            cur.execute("INSERT INTO files (repo_id, path, language, file_hash) VALUES (?, 'a.py', 'python', 'h1')", (repo_id,))
            file_id = cur.lastrowid
            for i in range(4):
                cur.execute(
                    "INSERT INTO symbols (file_id, kind, name, start_line, end_line, source) VALUES (?, 'function', ?, 1, 2, ?)",
                    (file_id, f"fn_{i}", f"def fn_{i}(): pass"),
                )
            conn.commit()

            calls = 0

            class FlakyModel:
                def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        raise RuntimeError("oom")
                    return np.ones((len(texts), 4), dtype=np.float32)

            monkeypatch.setattr(embedder, "get_model", lambda: FlakyModel())

            with pytest.raises(RuntimeError, match="oom"):
                embedder.embed_symbols(conn, repo_id, batch_size=2)

            # First committed batch must remain persisted in a fresh connection
            check_conn = database.get_connection()
            try:
                cnt = check_conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
                assert cnt == 2
            finally:
                check_conn.close()
        finally:
            conn.close()
