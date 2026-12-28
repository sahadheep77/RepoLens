class RepoLensError(Exception):
    """Base exception for all RepoLens domain errors."""


class RepoNotFoundError(RepoLensError, ValueError):
    """Raised when a requested repository ID does not exist."""

    def __init__(self, repo_id: int):
        self.repo_id = repo_id
        super().__init__(f"Repo {repo_id} not found.")


class RepoNotReadyError(RepoLensError):
    """Raised when a repo artifact (e.g. dump) is requested before READY."""

    def __init__(self, repo_id: int, status: str, error_message: str | None = None):
        self.repo_id = repo_id
        self.status = status
        detail = f"Repo {repo_id} dump is unavailable while status is '{status}'."
        if error_message:
            detail = f"{detail} Error: {error_message}"
        super().__init__(detail)


class InvalidRepoUrlError(RepoLensError, ValueError):
    """Raised when a provided GitHub repository URL is invalid."""


class GitCloneError(RepoLensError, ValueError):
    """Raised when cloning a remote repository fails."""


class EmptyRepoError(RepoLensError, ValueError):
    """Raised when a repository contains no supported source files."""


class RepoLimitExceededError(RepoLensError, ValueError):
    """Raised when a repository exceeds configured size or file count limits."""


class EmbeddingsNotFoundError(RepoLensError):
    """Raised when semantic search is run before embeddings are indexed."""

    def __init__(self):
        super().__init__("No embeddings found. Run POST /analyze first.")