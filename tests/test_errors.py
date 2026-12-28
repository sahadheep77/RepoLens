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
        import subprocess
        from app import utils
        from app.exceptions import GitCloneError

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        repo_dir = tmp_path / "org__sample"
        (repo_dir / ".git").mkdir(parents=True)

        def fake_run_git(args, *, timeout, cwd=None):
            assert args == ["pull"]
            assert timeout == utils.GIT_PULL_TIMEOUT_SECONDS
            assert cwd == repo_dir
            return subprocess.CompletedProcess(["git", *args], 128, "", "network error")

        monkeypatch.setattr(utils, "_run_git", fake_run_git)

        with pytest.raises(GitCloneError, match="Git pull failed") as exc_info:
            utils.clone_repo("https://github.com/org/sample")
        assert "network error" not in str(exc_info.value)

    def test_git_errors_do_not_expose_paths_or_raw_stderr(self, tmp_path, monkeypatch):
        import subprocess
        from app import utils
        from app.exceptions import GitCloneError

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        repo_dir = tmp_path / "org__bad"
        (repo_dir / ".git").mkdir(parents=True)

        monkeypatch.setattr(
            utils,
            "_run_git",
            lambda args, *, timeout, cwd=None: subprocess.CompletedProcess(
                ["git", *args], 128, "", f"fatal: not a git repository: {repo_dir}"
            ),
        )
        with pytest.raises(GitCloneError) as exc_info:
            utils.clone_repo("https://github.com/org/bad")
        assert str(repo_dir) not in str(exc_info.value)
        assert str(exc_info.value) == "Invalid local git repository."

        monkeypatch.setattr(
            utils,
            "_run_git",
            lambda args, *, timeout, cwd=None: subprocess.CompletedProcess(
                ["git", *args], 128, "", "fatal: internal proxy http://secret-host:3128 refused"
            ),
        )
        with pytest.raises(GitCloneError) as exc_info:
            utils.clone_repo("https://github.com/org/fresh")
        assert "secret-host" not in str(exc_info.value)
        assert str(exc_info.value) == "Git clone failed."

    def test_unhandled_500_returns_generic_detail(self, tmp_path, monkeypatch):
        from fastapi.testclient import TestClient
        from app import analyzer, database
        from app.exceptions import RepoLensError
        from app.main import app

        monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_500.db")
        monkeypatch.setattr(database, "_initialized", False)
        database.init_db()
        safe_client = TestClient(app, raise_server_exceptions=False)

        def boom_domain(repo_id):
            raise RepoLensError("secret sqlite table path C:\\private\\repolens.db")

        monkeypatch.setattr(analyzer, "get_repo_structure", boom_domain)
        res = safe_client.get("/repos/1/structure")
        assert res.status_code == 500
        assert res.json() == {"detail": "Internal server error."}

        def boom_unexpected(repo_id):
            raise RuntimeError("secret stack detail")

        monkeypatch.setattr(analyzer, "get_repo_structure", boom_unexpected)
        res2 = safe_client.get("/repos/1/structure")
        assert res2.status_code == 500
        assert res2.json() == {"detail": "Internal server error."}

    def test_repo_limit_exceeded_returns_413(self, client, monkeypatch):
        from app import analyzer
        from app.exceptions import RepoLimitExceededError

        def fail_limit(url):
            raise RepoLimitExceededError("Repository exceeds maximum supported file limit (2000 files).")

        monkeypatch.setattr(analyzer, "clone_repo", fail_limit)
        res = client.post("/analyze", json={"url": "https://github.com/org/huge-repo", "sync": True})
        assert res.status_code == 413
        assert "exceeds maximum" in res.json()["detail"]


class TestRepoLimits:

    def test_walk_skips_oversized_file(self, tmp_path, monkeypatch):
        from app import utils

        monkeypatch.setattr(utils, "MAX_FILE_BYTES", 50)
        small = tmp_path / "small.py"
        small.write_text("def ok(): pass\n", encoding="utf-8")
        big = tmp_path / "big.js"
        big.write_text("x" * 200, encoding="utf-8")

        results = utils.walk_source_files(tmp_path)
        assert [p.name for p, _ in results] == ["small.py"]

    def test_walk_raises_when_file_count_exceeds_limit(self, tmp_path, monkeypatch):
        from app import utils
        from app.exceptions import RepoLimitExceededError

        monkeypatch.setattr(utils, "MAX_FILES", 2)
        for i in range(3):
            (tmp_path / f"f{i}.py").write_text("def f(): pass\n", encoding="utf-8")

        with pytest.raises(RepoLimitExceededError, match="file limit"):
            utils.walk_source_files(tmp_path)

    def test_parse_file_skips_oversized_file(self, tmp_path, monkeypatch):
        from app import utils
        from app.parser import parse_file

        monkeypatch.setattr(utils, "MAX_FILE_BYTES", 50)
        big = tmp_path / "big.py"
        big.write_text("def big(): pass\n" * 10, encoding="utf-8")
        assert parse_file(big, tmp_path) is None

    def test_clone_repo_rejects_and_removes_oversized_fresh_clone(self, tmp_path, monkeypatch):
        import subprocess
        from app import utils
        from app.exceptions import RepoLimitExceededError

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        monkeypatch.setattr(utils, "MAX_REPO_BYTES", 100)

        def fake_run_git(args, *, timeout, cwd=None):
            clone_path = tmp_path / "org__huge-repo"
            clone_path.mkdir(parents=True)
            (clone_path / "big.bin").write_bytes(b"a" * 500)
            return subprocess.CompletedProcess(["git", *args], 0, "", "")

        monkeypatch.setattr(utils, "_run_git", fake_run_git)

        with pytest.raises(RepoLimitExceededError, match="Repository size"):
            utils.clone_repo("https://github.com/org/huge-repo")
        assert not (tmp_path / "org__huge-repo").exists()


class TestSymlinkContainment:

    def test_is_within_root_checks_boundaries_and_symlinks(self, tmp_path, monkeypatch):
        from pathlib import Path
        from app import utils

        root = tmp_path / "repo"
        sibling = tmp_path / "repo-secret"
        root.mkdir()
        sibling.mkdir()
        inside = root / "app.py"
        inside.write_text("def ok(): pass\n", encoding="utf-8")
        outside = sibling / "secret.py"
        outside.write_text("SECRET = 1\n", encoding="utf-8")

        assert utils.is_within_root(inside, root) is True
        assert utils.is_within_root(root, root) is False
        assert utils.is_within_root(root, root, allow_root=True) is True
        assert utils.is_within_root(outside, root) is False
        assert utils.is_within_root(root / ".." / "repo-secret" / "secret.py", root) is False

        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == inside or orig_is_symlink(self))
        assert utils.is_within_root(inside, root) is False

    def test_clone_and_delete_reject_paths_outside_repos_dir(self, tmp_path, monkeypatch):
        from app import utils
        from app.exceptions import InvalidRepoUrlError

        repos_dir = tmp_path / "repos"
        repos_dir.mkdir()
        monkeypatch.setattr(utils, "REPOS_DIR", repos_dir)

        with pytest.raises(InvalidRepoUrlError, match="escapes repos directory"):
            utils.clone_repo("https://github.com/..")

        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        with pytest.raises(ValueError, match="outside repos directory"):
            utils.delete_repo(outside_dir)
        assert outside_dir.exists()

    def test_clone_repo_disables_symlinks_and_sets_timeout(self, tmp_path, monkeypatch):
        import subprocess
        from app import utils

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        captured = {}

        class FakeProc:
            pid = 12345
            returncode = 0

            def communicate(self, timeout=None):
                captured["timeout"] = timeout
                return "", ""

            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs["env"]
            (tmp_path / "org__sample").mkdir(parents=True, exist_ok=True)
            return FakeProc()

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        utils.clone_repo("https://github.com/org/sample")

        assert captured["cmd"][:4] == ["git", "-c", "core.symlinks=false", "clone"]
        assert "--" in captured["cmd"]
        assert captured["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert captured["timeout"] == utils.GIT_CLONE_TIMEOUT_SECONDS

    def test_walk_size_hash_and_parse_reject_escaping_path(self, tmp_path, monkeypatch):
        from app import utils
        from app.parser import parse_file

        repo = tmp_path / "repo"
        repo.mkdir()
        good = repo / "good.py"
        good.write_text("def ok():\n    return 1\n", encoding="utf-8")
        outside = tmp_path / "outside.py"
        outside.write_text("def secret():\n    return 42\n" * 10, encoding="utf-8")

        assert parse_file(outside, repo) is None
        with pytest.raises(ValueError, match="escapes repository root"):
            utils.hash_file(outside, root=repo)

        link = repo / "evil.py"
        try:
            link.symlink_to(outside)
        except OSError:
            # Windows without admin/Developer Mode disallows creating symlinks; simulate via is_within_root / is_symlink
            from pathlib import Path
            monkeypatch.setattr(Path, "is_symlink", lambda self: self == link)
            link.write_text("def fake():\n    return 9\n", encoding="utf-8")

        assert [p.name for p, _ in utils.walk_source_files(repo)] == ["good.py"]
        assert utils._dir_size_bytes(repo) == good.stat().st_size
        assert parse_file(link, repo) is None
        with pytest.raises(ValueError, match="symlink"):
            utils.hash_file(link, root=repo)


class TestGitTimeouts:

    def test_clone_timeout_cleans_up_partial_clone_and_raises(self, tmp_path, monkeypatch):
        import subprocess
        from app import utils
        from app.exceptions import GitCloneError

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        monkeypatch.setattr(utils, "GIT_CLONE_TIMEOUT_SECONDS", 7)
        killed = []

        class FakeProc:
            pid = 4321

            def communicate(self, timeout=None):
                if not killed:
                    raise subprocess.TimeoutExpired(cmd=["git", "clone"], timeout=timeout)
                return "", ""

            def poll(self):
                return 1 if killed else None

        def fake_popen(cmd, **kwargs):
            clone_dir = tmp_path / "org__slow"
            clone_dir.mkdir(parents=True, exist_ok=True)
            (clone_dir / "partial.py").write_text("x = 1\n", encoding="utf-8")
            return FakeProc()

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        monkeypatch.setattr(utils, "_kill_process_tree", lambda proc: killed.append(proc.pid))

        with pytest.raises(GitCloneError, match="Git clone timed out after 7s"):
            utils.clone_repo("https://github.com/org/slow")
        assert killed == [4321]
        assert not (tmp_path / "org__slow").exists()

    def test_pull_timeout_preserves_existing_repo_and_raises(self, tmp_path, monkeypatch):
        import subprocess
        from app import utils
        from app.exceptions import GitCloneError

        monkeypatch.setattr(utils, "REPOS_DIR", tmp_path)
        monkeypatch.setattr(utils, "GIT_PULL_TIMEOUT_SECONDS", 5)
        repo_dir = tmp_path / "org__sample"
        (repo_dir / ".git").mkdir(parents=True)

        def fake_run_git(args, *, timeout, cwd=None):
            raise subprocess.TimeoutExpired(cmd=["git", *args], timeout=timeout)

        monkeypatch.setattr(utils, "_run_git", fake_run_git)

        with pytest.raises(GitCloneError, match="Git pull timed out after 5s"):
            utils.clone_repo("https://github.com/org/sample")
        assert repo_dir.exists()

    def test_kill_process_tree_terminates_running_child(self):
        import os
        import subprocess
        import sys
        from app import utils

        popen_kwargs = {"start_new_session": True} if os.name != "nt" else {}
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **popen_kwargs,
        )
        utils._kill_process_tree(proc)
        assert proc.poll() is not None
