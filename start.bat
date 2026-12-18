@echo off

set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set GIT_TERMINAL_PROMPT=0

echo Starting RepoLens server...
echo API docs: http://localhost:8000/docs
echo.

call venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
