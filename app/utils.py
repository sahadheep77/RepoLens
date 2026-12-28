import hashlib
import os
import shutil
from pathlib import Path

from app.exceptions import GitCloneError, RepoLimitExceededError
import git

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")

MAX_REPO_BYTES = int(os.environ.get("REPOLENS_MAX_REPO_MB", "250")) * 1024 * 1024
MAX_FILES = int(os.environ.get("REPOLENS_MAX_FILES", "2000"))
MAX_FILE_BYTES = int(os.environ.get("REPOLENS_MAX_FILE_BYTES", str(1 * 1024 * 1024)))

SKIP_DIRS = {
    "node_modules", ".git", "venv", ".venv", "env",
    "build", "dist", "__pycache__", ".pytest_cache",
    ".tox", "coverage", ".eggs", "*.egg-info",
    "target",
}

SUPPORTED_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".java": "java",
}

REPOS_DIR = Path(__file__).parent.parent / "repos"


def _dir_size_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if path.is_file():
            try:
                total += path.stat().st_size
            except OSError:
                continue
    return total


def clone_repo(url: str) -> Path:
    REPOS_DIR.mkdir(exist_ok=True)

    clean = url.rstrip("/").replace("https://github.com/", "").replace("/", "__")
    clone_path = REPOS_DIR / clean

    is_existing = (clone_path / ".git").exists()
    if is_existing:
        try:
            # GitPython library
            repo = git.Repo(clone_path) 
            if os.name == "nt":
                repo.remotes.origin.pull()
            else:
                repo.remotes.origin.pull(kill_after_timeout=30)
            print(f"[GIT] Pulled latest: {clone_path}")
        except git.GitCommandError as e:
            safe_msg = str(e).encode("ascii", errors="replace").decode("ascii")
            raise GitCloneError(f"Git pull failed: {safe_msg}") from e
        except git.InvalidGitRepositoryError as e:
            raise GitCloneError(f"Invalid local git repository at {clone_path}") from e
    else:
        if clone_path.exists():
            shutil.rmtree(clone_path,ignore_errors = True)
        try:
            # GitPython library
            if os.name == "nt":
                git.Repo.clone_from(url, clone_path, depth=1)
            else:
                git.Repo.clone_from(url, clone_path, depth=1, kill_after_timeout=60)
            print(f"[GIT] Cloned {url} -> {clone_path}")
        except git.GitCommandError as e:
            shutil.rmtree(clone_path,ignore_errors = True)
            safe_msg = str(e).encode("ascii", errors="replace").decode("ascii")
            if "not found" in safe_msg.lower() or "repository" in safe_msg.lower():
                raise GitCloneError(f"Repo not found or is private: {url}") from e
            raise GitCloneError(f"Git clone failed: {safe_msg}") from e

    repo_size = _dir_size_bytes(clone_path)
    if repo_size > MAX_REPO_BYTES:
        if not is_existing:
            shutil.rmtree(clone_path, ignore_errors=True)
        size_mb = repo_size / (1024 * 1024)
        limit_mb = MAX_REPO_BYTES / (1024 * 1024)
        raise RepoLimitExceededError(
            f"Repository size ({size_mb:.1f} MB) exceeds maximum allowed limit ({limit_mb:.1f} MB)."
        )

    return clone_path


def walk_source_files(root: Path) -> list[tuple[Path, str]]:
    results = []
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        if path.is_file():
            lang = SUPPORTED_EXTENSIONS.get(path.suffix.lower())
            if lang:
                try:
                    if path.stat().st_size > MAX_FILE_BYTES:
                        print(f"[WALK] Skipping oversized file ({path.stat().st_size} bytes): {path}")
                        continue
                except OSError:
                    continue
                if len(results) >= MAX_FILES:
                    raise RepoLimitExceededError(
                        f"Repository exceeds maximum supported file limit ({MAX_FILES} files)."
                    )
                results.append((path, lang))
    return results


def hash_file(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha.update(chunk)
    return sha.hexdigest()


def delete_repo(clone_path: Path) -> None:
    if clone_path.exists():
        shutil.rmtree(clone_path)
