import hashlib
import logging
import os
import shutil
import signal
import subprocess
from pathlib import Path

from app.exceptions import GitCloneError, InvalidRepoUrlError, RepoLimitExceededError

logger = logging.getLogger(__name__)

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")

MAX_REPO_BYTES = int(os.environ.get("REPOLENS_MAX_REPO_MB", "250")) * 1024 * 1024
MAX_FILES = int(os.environ.get("REPOLENS_MAX_FILES", "2000"))
MAX_FILE_BYTES = int(os.environ.get("REPOLENS_MAX_FILE_BYTES", str(1 * 1024 * 1024)))
GIT_PULL_TIMEOUT_SECONDS = int(os.environ.get("REPOLENS_GIT_PULL_TIMEOUT", "30"))
GIT_CLONE_TIMEOUT_SECONDS = int(os.environ.get("REPOLENS_GIT_CLONE_TIMEOUT", "60"))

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


def is_within_root(path: Path, root: Path, *, allow_root: bool = False) -> bool:
    try:
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            return False
        root_resolved = root.resolve()
        target_resolved = path.resolve()
    except (OSError, RuntimeError):
        return False
    if not target_resolved.is_relative_to(root_resolved):
        return False
    if not allow_root and target_resolved == root_resolved:
        return False
    return True


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.communicate(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _run_git(
    args: list[str],
    *,
    timeout: int,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    cmd = ["git", "-c", "core.symlinks=false", *args]
    popen_kwargs = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **popen_kwargs,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _dir_size_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if not is_within_root(path, root):
            continue
        if path.is_file():
            try:
                total += path.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def clone_repo(url: str) -> Path:
    REPOS_DIR.mkdir(exist_ok=True)

    clean = url.rstrip("/").replace("https://github.com/", "").replace("/", "__")
    clone_path = REPOS_DIR / clean
    if not is_within_root(clone_path, REPOS_DIR):
        raise InvalidRepoUrlError(f"Repository path escapes repos directory: {url}")

    is_existing = (clone_path / ".git").exists()
    if is_existing:
        try:
            result = _run_git(["pull"], timeout=GIT_PULL_TIMEOUT_SECONDS, cwd=clone_path)
        except subprocess.TimeoutExpired as e:
            raise GitCloneError(
                f"Git pull timed out after {GIT_PULL_TIMEOUT_SECONDS}s for {url}"
            ) from e
        except OSError as e:
            logger.exception("Git pull OS error for %s", url)
            raise GitCloneError("Git pull failed.") from e
        if result.returncode != 0:
            safe_msg = (result.stderr or result.stdout or "").strip().encode("ascii", errors="replace").decode("ascii")
            logger.error("Git pull failed for %s: %s", url, safe_msg)
            if "not a git repository" in safe_msg.lower():
                raise GitCloneError("Invalid local git repository.")
            raise GitCloneError("Git pull failed.")
        print(f"[GIT] Pulled latest: {clone_path}")
    else:
        if clone_path.exists():
            shutil.rmtree(clone_path, ignore_errors=True)
        try:
            result = _run_git(
                ["clone", "--depth", "1", "--", url, str(clone_path)],
                timeout=GIT_CLONE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as e:
            if is_within_root(clone_path, REPOS_DIR):
                shutil.rmtree(clone_path, ignore_errors=True)
            raise GitCloneError(
                f"Git clone timed out after {GIT_CLONE_TIMEOUT_SECONDS}s for {url}"
            ) from e
        except OSError as e:
            if is_within_root(clone_path, REPOS_DIR):
                shutil.rmtree(clone_path, ignore_errors=True)
            logger.exception("Git clone OS error for %s", url)
            raise GitCloneError("Git clone failed.") from e
        if result.returncode != 0:
            if is_within_root(clone_path, REPOS_DIR):
                shutil.rmtree(clone_path, ignore_errors=True)
            safe_msg = (result.stderr or result.stdout or "").strip().encode("ascii", errors="replace").decode("ascii")
            logger.error("Git clone failed for %s: %s", url, safe_msg)
            if "not found" in safe_msg.lower() or "repository" in safe_msg.lower():
                raise GitCloneError(f"Repo not found or is private: {url}")
            raise GitCloneError("Git clone failed.")
        print(f"[GIT] Cloned {url} -> {clone_path}")

    repo_size = _dir_size_bytes(clone_path)
    if repo_size > MAX_REPO_BYTES:
        if not is_existing and is_within_root(clone_path, REPOS_DIR):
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
        if not is_within_root(path, root):
            continue
        if path.is_file():
            lang = SUPPORTED_EXTENSIONS.get(path.suffix.lower())
            if lang:
                try:
                    file_size = path.stat(follow_symlinks=False).st_size
                    if file_size > MAX_FILE_BYTES:
                        print(f"[WALK] Skipping oversized file ({file_size} bytes): {path}")
                        continue
                except OSError:
                    continue
                if len(results) >= MAX_FILES:
                    raise RepoLimitExceededError(
                        f"Repository exceeds maximum supported file limit ({MAX_FILES} files)."
                    )
                results.append((path, lang))
    return results


def hash_file(path: Path, root: Path | None = None) -> str:
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError(f"Refusing to hash symlink: {path}")
    if root is not None and not is_within_root(path, root):
        raise ValueError(f"Path escapes repository root: {path}")
    sha = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha.update(chunk)
    return sha.hexdigest()


def delete_repo(clone_path: Path) -> None:
    if not is_within_root(clone_path, REPOS_DIR):
        raise ValueError(f"Refusing to delete path outside repos directory: {clone_path}")
    if clone_path.exists():
        shutil.rmtree(clone_path)
