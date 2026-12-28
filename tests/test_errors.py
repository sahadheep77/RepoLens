import pytest

from app.utils import walk_source_files, hash_file


class TestBadInputs:

    def test_bad_url_format(self):
        from app.analyzer import analyze_repo
        with pytest.raises(ValueError, match="Only public GitHub URLs"):
            analyze_repo("https://gitlab.com/user/repo")

    def test_missing_repo_name(self):
        from app.analyzer import analyze_repo
        with pytest.raises(ValueError, match="owner/repo"):
            analyze_repo("https://github.com/justausername")

    def test_empty_url(self):
        from app.analyzer import analyze_repo
        with pytest.raises(ValueError):
            analyze_repo("")

    def test_non_github_url(self):
        from app.analyzer import analyze_repo
        with pytest.raises(ValueError):
            analyze_repo("not-a-url-at-all")

    def test_private_or_nonexistent_repo_raises(self):
        from app.analyzer import analyze_repo
        with pytest.raises(ValueError):
            analyze_repo("https://github.com/this-user-definitely-does-not-exist-xyzxyz/fake-repo-abc123")


class TestEmptyRepo:

    def test_empty_directory_raises(self, tmp_path):
        results = walk_source_files(tmp_path)
        assert results == []

    def test_directory_with_only_txt_files_returns_empty(self, tmp_path):
        (tmp_path / "README.txt").write_text("hello")
        (tmp_path / "LICENSE").write_text("MIT")
        (tmp_path / "data.csv").write_text("a,b,c")
        results = walk_source_files(tmp_path)
        assert results == []

    def test_directory_with_only_skipped_folders_returns_empty(self, tmp_path):
        node_mod = tmp_path / "node_modules" / "some_lib"
        node_mod.mkdir(parents=True)
        (node_mod / "index.js").write_text("module.exports = {}")

        venv_dir = tmp_path / "venv" / "lib"
        venv_dir.mkdir(parents=True)
        (venv_dir / "site.py").write_text("pass")

        results = walk_source_files(tmp_path)
        assert results == [], "Files inside skipped folders should not be found"


class TestHashEdgeCases:

    def test_binary_file_hashes_without_crash(self, tmp_path):
        f = tmp_path / "image.bin"
        f.write_bytes(bytes(range(256)))
        result = hash_file(f)
        assert len(result) == 64

    def test_empty_file_has_stable_hash(self, tmp_path):
        f = tmp_path / "empty.py"
        f.write_bytes(b"")
        result = hash_file(f)
        expected = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        assert result == expected

    def test_large_file_hashes_correctly(self, tmp_path):
        f = tmp_path / "big.py"
        content = "x = 1\n" * 33334
        f.write_text(content)
        result = hash_file(f)
        assert len(result) == 64
        assert hash_file(f) == result


class TestGlobalExceptionHandlers:

    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        from fastapi.testclient import TestClient
        from app import database
        from app.main import app

        monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_errors.db")
        monkeypatch.setattr(database, "_initialized", False)
        database.init_db()
        return TestClient(app)

    def test_invalid_url_returns_400(self, client):
        res = client.post("/analyze", json={"url": "https://gitlab.com/user/repo"})
        assert res.status_code == 400
        assert "GitHub" in res.json()["detail"]

    def test_missing_repo_returns_404_across_routes(self, client):
        for path in ("/repos/999/status", "/repos/999/structure", "/repos/999/dump", "/repos/999/important", "/repos/999/graph"):
            res = client.get(path)
            assert res.status_code == 404, f"Expected 404 on {path}, got {res.status_code}"
            assert res.json()["detail"] == "Repo 999 not found."

        search_res = client.post("/repos/999/search", json={"query": "hello"})
        assert search_res.status_code == 404
        assert search_res.json()["detail"] == "Repo 999 not found."

    def test_search_without_embeddings_returns_400(self, client):
        from app import analyzer

        repo_id = analyzer.prepare_repo("https://github.com/org/empty-embeddings")
        res = client.post(f"/repos/{repo_id}/search", json={"query": "hello"})
        assert res.status_code == 400
        assert "No embeddings found" in res.json()["detail"]

    def test_git_clone_error_returns_502(self, client, monkeypatch):
        from app import analyzer
        from app.exceptions import GitCloneError

        def fail_clone(url):
            raise GitCloneError(f"Repo not found or is private: {url}")

        monkeypatch.setattr(analyzer, "clone_repo", fail_clone)
        res = client.post("/analyze", json={"url": "https://github.com/org/private-repo", "sync": True})
        assert res.status_code == 502
        assert "Repo not found or is private" in res.json()["detail"]

    def test_failed_git_pull_raises_instead_of_using_stale_code(self, tmp_path, monkeypatch):
        import git
        from app import utils
        from app.exceptions import GitCloneError

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        repo_dir = tmp_path / "org__sample"
        (repo_dir / ".git").mkdir(parents=True)

        class FakeOrigin:
            def pull(self, **kwargs):
                raise git.GitCommandError("git pull", 128, stderr=b"network error")

        class FakeRemotes:
            origin = FakeOrigin()

        class FakeRepo:
            remotes = FakeRemotes()

        monkeypatch.setattr(git, "Repo", lambda path: FakeRepo())

        with pytest.raises(GitCloneError, match="Git pull failed"):
            utils.clone_repo("https://github.com/org/sample")
