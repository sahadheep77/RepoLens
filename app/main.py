from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware

from app import database
from app import analyzer as repo_analyzer
from app import embedder
from app.graph import build_graph, rank_files, get_graph_data
from app.models import (
    AnalyzeRequest, AnalyzeResponse,
    StructureResponse,
    ImportantFilesResponse, ImportantFile,
    SearchRequest, SearchResponse, SearchResult,
    GraphResponse, RepoStatusResponse,
    RepoDumpResponse,
)

app = FastAPI(
    title="RepoLens",
    description="Static code analysis, AST dependency graph, and local semantic search engine.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup():
    database.init_db()


@app.get("/", tags=["health"])
def root():
    return {"status": "ok", "message": "RepoLens is running. POST /analyze to start."}


@app.get("/health", tags=["health"])
def health():
    return {"status": "ok", "message": "RepoLens is running."}


@app.post("/analyze", response_model=AnalyzeResponse, tags=["analysis"], status_code=202)
def analyze(request: AnalyzeRequest, background_tasks: BackgroundTasks):
    try:
        existing = repo_analyzer.get_repo_status(url=request.url)
        if existing and existing["status"] in repo_analyzer.ACTIVE_STATUSES:
            return AnalyzeResponse(
                repo_id=existing["id"],
                url=existing["url"],
                status=existing["status"],
                files_processed=existing["files_processed"],
                message=f"Analysis already in progress ({existing['status']} - {existing['progress']}%). Monitor GET /repos/{existing['id']}/status for live progress.",
            )

        repo_id = repo_analyzer.prepare_repo(request.url)
        if request.sync:
            result = repo_analyzer.analyze_repo(request.url, repo_id=repo_id)
            return AnalyzeResponse(**result)

        background_tasks.add_task(repo_analyzer.analyze_repo, request.url, repo_id)
        return AnalyzeResponse(
            repo_id=repo_id,
            url=request.url,
            status="PENDING",
            files_processed=0,
            message=f"Analysis started in background. Monitor GET /repos/{repo_id}/status for live progress."
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")


@app.get("/repos/{repo_id}/status", response_model=RepoStatusResponse, tags=["analysis"])
def repo_status(repo_id: int):
    row = repo_analyzer.get_repo_status(repo_id=repo_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found.")

    return RepoStatusResponse(
        repo_id=row["id"],
        url=row["url"],
        status=row["status"],
        progress=row["progress"],
        files_processed=row["files_processed"],
        error_message=row["error_message"],
        message=f"Current status: {row['status']} ({row['progress']}%)",
    )


@app.get("/repos/{repo_id}/dump", response_model=RepoDumpResponse, tags=["export"])
def repo_dump(repo_id: int):
    try:
        dump = repo_analyzer.get_repo_dump(repo_id)
    except repo_analyzer.RepoNotReadyError as e:
        raise HTTPException(status_code=409, detail=str(e))

    if not dump:
        raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found.")
    return RepoDumpResponse(**dump)


@app.get("/repos/{repo_id}/structure", response_model=StructureResponse, tags=["analysis"])
def structure(repo_id: int):
    struct = repo_analyzer.get_repo_structure(repo_id)
    if not struct:
        raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found.")
    return StructureResponse(**struct)


@app.get("/repos/{repo_id}/important", response_model=ImportantFilesResponse, tags=["analysis"])
def important_files(repo_id: int):
    conn = database.get_connection()
    try:
        cursor = conn.cursor()

        cursor.execute("SELECT id FROM repos WHERE id = ?", (repo_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found.")

        cursor.execute("SELECT path FROM files WHERE repo_id = ?", (repo_id,))
        file_paths = [r["path"] for r in cursor.fetchall()]

        files_with_imports = []
        for path in file_paths:
            cursor.execute(
                "SELECT to_module FROM imports WHERE repo_id = ? AND from_file = ?",
                (repo_id, path),
            )
            imps = [r["to_module"] for r in cursor.fetchall()]
            files_with_imports.append((path, imps))

        graph = build_graph(files_with_imports)
        ranked = rank_files(graph, top_n=10)

        result = [
            ImportantFile(path=path, score=round(score, 6), rank=i + 1)
            for i, (path, score) in enumerate(ranked)
        ]

        return ImportantFilesResponse(repo_id=repo_id, files=result)

    finally:
        conn.close()


@app.get("/repos/{repo_id}/graph", response_model=GraphResponse, tags=["analysis"])
def repo_graph(repo_id: int):
    conn = database.get_connection()
    try:
        cursor = conn.cursor()

        cursor.execute("SELECT id FROM repos WHERE id = ?", (repo_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found.")

        cursor.execute("SELECT path FROM files WHERE repo_id = ?", (repo_id,))
        file_paths = [r["path"] for r in cursor.fetchall()]

        files_with_imports = []
        for path in file_paths:
            cursor.execute(
                "SELECT to_module FROM imports WHERE repo_id = ? AND from_file = ?",
                (repo_id, path),
            )
            imps = [r["to_module"] for r in cursor.fetchall()]
            files_with_imports.append((path, imps))

        graph = build_graph(files_with_imports)
        graph_data = get_graph_data(graph)

        return GraphResponse(
            repo_id=repo_id,
            nodes=graph_data["nodes"],
            edges=graph_data["edges"],
        )

    finally:
        conn.close()


@app.post("/repos/{repo_id}/search", response_model=SearchResponse, tags=["search"])
def search(repo_id: int, request: SearchRequest):
    conn = database.get_connection()
    try:
        cursor = conn.cursor()

        cursor.execute("SELECT id FROM repos WHERE id = ?", (repo_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found.")

        cursor.execute("""
            SELECT COUNT(*) as cnt FROM embeddings e
            JOIN symbols s ON s.id = e.symbol_id
            JOIN files f ON f.id = s.file_id
            WHERE f.repo_id = ?
        """, (repo_id,))
        if cursor.fetchone()["cnt"] == 0:
            raise HTTPException(
                status_code=400,
                detail="No embeddings found. Run POST /analyze first.",
            )

        raw_results = embedder.search(conn, repo_id, request.query, top_k=request.top_k)

        results = [
            SearchResult(
                file_path=r["file_path"],
                symbol_name=r["symbol_name"],
                kind=r["kind"],
                start_line=r["start_line"],
                end_line=r["end_line"],
                score=round(r["score"], 4),
                snippet=r["snippet"],
            )
            for r in raw_results
        ]

        return SearchResponse(repo_id=repo_id, query=request.query, results=results)

    finally:
        conn.close()


@app.get("/repos", tags=["analysis"])
def list_repos():
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT r.id, r.url, r.status, r.progress, r.created_at, r.updated_at,
                   COUNT(DISTINCT f.id) AS file_count,
                   COUNT(DISTINCT s.id) AS symbol_count
            FROM repos r
            LEFT JOIN files   f ON f.repo_id = r.id
            LEFT JOIN symbols s ON s.file_id = f.id
            GROUP BY r.id
            ORDER BY r.updated_at DESC
        """)
        rows = cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
