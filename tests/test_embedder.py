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
