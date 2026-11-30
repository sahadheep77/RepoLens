import pytest
from fastapi.testclient import TestClient

from app import analyzer, database
from app.main import app


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_repolens.db")
    monkeypatch.setattr(database, "_initialized", False)
    database.init_db()
    return tmp_path / "test_repolens.db"


class TestGetRepoStatus:

    def test_returns_none_when_missing(self, isolated_db):
        assert analyzer.get_repo_status(repo_id=999) is None
        assert analyzer.get_repo_status(url="https://github.com/org/missing") is None

    def test_requires_id_or_url(self, isolated_db):
        with pytest.raises(ValueError):
            analyzer.get_repo_status()

    def test_lookup_by_id_and_url(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/sample/")
        analyzer.set_repo_status(repo_id, "PARSING", progress=55, files_processed=12)

        by_id = analyzer.get_repo_status(repo_id=repo_id)
        by_url = analyzer.get_repo_status(url="https://github.com/org/sample")

        assert by_id == by_url
        assert by_id["id"] == repo_id
        assert by_id["status"] == "PARSING"
        assert by_id["progress"] == 55
        assert by_id["files_processed"] == 12


class TestStatusAndDuplicateAnalyzeApi:

    def test_status_endpoint_returns_404_when_missing(self, isolated_db):
        client = TestClient(app)
        res = client.get("/repos/999/status")
        assert res.status_code == 404

    def test_status_endpoint_returns_live_status(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/demo")
        analyzer.set_repo_status(repo_id, "INDEXING", progress=85, files_processed=18)

        client = TestClient(app)
        res = client.get(f"/repos/{repo_id}/status")
        assert res.status_code == 200
        body = res.json()
        assert body["repo_id"] == repo_id
        assert body["status"] == "INDEXING"
        assert body["progress"] == 85
        assert body["files_processed"] == 18

    def test_analyze_skips_duplicate_when_job_active(self, isolated_db, monkeypatch):
        calls = []
        monkeypatch.setattr(analyzer, "analyze_repo", lambda url, repo_id=None: calls.append((url, repo_id)))

        repo_id = analyzer.prepare_repo("https://github.com/org/busy-repo")
        analyzer.set_repo_status(repo_id, "CLONING", progress=15)

        client = TestClient(app)
        res = client.post("/analyze", json={"url": "https://github.com/org/busy-repo"})
        assert res.status_code == 202
        body = res.json()
        assert body["repo_id"] == repo_id
        assert body["status"] == "CLONING"
        assert calls == []
        assert analyzer.get_repo_status(repo_id=repo_id)["status"] == "CLONING"

    def test_analyze_runs_again_when_ready(self, isolated_db, monkeypatch):
        calls = []

        def fake_analyze(url, repo_id=None):
            calls.append((url, repo_id))
            return {
                "repo_id": repo_id,
                "url": url,
                "status": "READY",
                "files_processed": 5,
                "message": "Done.",
            }

        monkeypatch.setattr(analyzer, "analyze_repo", fake_analyze)

        repo_id = analyzer.prepare_repo("https://github.com/org/done-repo")
        analyzer.set_repo_status(repo_id, "READY", progress=100, files_processed=5)

        client = TestClient(app)
        res = client.post("/analyze", json={"url": "https://github.com/org/done-repo"})
        assert res.status_code == 202
        body = res.json()
        assert body["repo_id"] == repo_id
        assert body["status"] == "PENDING"
        assert len(calls) == 1
