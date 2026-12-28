import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.exceptions import (
    EmptyRepoError,
    EmbeddingsNotFoundError,
    GitCloneError,
    InvalidRepoUrlError,
    RepoLensError,
    RepoLimitExceededError,
    RepoNotFoundError,
    RepoNotReadyError,
)

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach centralized domain-to-HTTP exception handlers to the FastAPI app."""

    @app.exception_handler(RepoNotFoundError)
    async def repo_not_found_handler(request: Request, exc: RepoNotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(RepoNotReadyError)
    async def repo_not_ready_handler(request: Request, exc: RepoNotReadyError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(InvalidRepoUrlError)
    @app.exception_handler(EmptyRepoError)
    @app.exception_handler(EmbeddingsNotFoundError)
    async def bad_request_handler(request: Request, exc: RepoLensError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(GitCloneError)
    async def git_clone_handler(request: Request, exc: GitCloneError):
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(RepoLimitExceededError)
    async def repo_limit_handler(request: Request, exc: RepoLimitExceededError):
        return JSONResponse(status_code=413, content={"detail": str(exc)})

    @app.exception_handler(RepoLensError)
    async def fallback_domain_handler(request: Request, exc: RepoLensError):
        logger.exception("Unhandled domain error on %s", request.url.path, exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled server error on %s", request.url.path, exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})