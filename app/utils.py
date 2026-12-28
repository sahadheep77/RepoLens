import hashlib
import os
import shutil
from pathlib import Path

from app.exceptions import GitCloneError
import git

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")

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


def clone_repo(url: str) -> Path:
    REPOS_DIR.mkdir(exist_ok=True)

    clean = url.rstrip("/").replace("https://github.com/", "").replace("/", "__")
    clone_path = REPOS_DIR / clean

    if (clone_path / ".git").exists():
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
