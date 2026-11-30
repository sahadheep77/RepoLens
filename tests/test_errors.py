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
