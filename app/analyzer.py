import json
import logging
import threading
from pathlib import Path

from app.exceptions import (
    EmptyRepoError,
    EmbeddingsNotFoundError,
    GitCloneError,
    InvalidRepoUrlError,
    RepoLimitExceededError,
    RepoNotFoundError,
    RepoNotReadyError,
)

logger = logging.getLogger(__name__)
_PUBLIC_DOMAIN_ERRORS = (
    InvalidRepoUrlError,
    GitCloneError,
    EmptyRepoError,
    RepoLimitExceededError,
    RepoNotFoundError,
    EmbeddingsNotFoundError,
)


def _public_error_message(exc: Exception) -> str:
    if isinstance(exc, _PUBLIC_DOMAIN_ERRORS):
        return str(exc)
    return "Analysis failed due to an internal error."
from app import database, embedder, parser
from app.parser import parse_file
from app.graph import build_graph, rank_files
from app.utils import clone_repo, walk_source_files, hash_file
from datetime import datetime, timezone
ACTIVE_STATUSES = {"PENDING", "CLONING", "PARSING", "INDEXING"}
VALID_STATUSES = ACTIVE_STATUSES | {"READY", "FAILED"}
STALE_JOB_MINUTES = 15
_active_embeddings: set[tuple[str, int]] = set()
_rerun_embeddings: set[tuple[str, int]] = set()
_embedding_lock = threading.Lock()
_EMBEDDING_WARNING = "Embeddings skipped due to an internal error."


def _run_embeddings_safely(repo_id: int, db_path: Path, job_key: tuple[str, int]) -> None:
    bg_conn = None
    prev_failed = False
    try:
        bg_conn = database.get_connection(db_path=db_path)
        while True:
            failed = False
            try:
                embedder.embed_symbols(bg_conn, repo_id)
            except Exception:
                failed = True
                bg_conn.rollback()
                logger.exception("Background embedding generation failed for repo %s", repo_id)

            with _embedding_lock:
                if job_key in _rerun_embeddings:
                    _rerun_embeddings.discard(job_key)
                    prev_failed = prev_failed or failed
                    continue

            if failed:
                prev_failed = True
                try:
                    bg_conn.execute(
                        """UPDATE repos
                           SET error_message = ?, updated_at = datetime('now')
                           WHERE id = ? AND status = 'READY'""",
                        (_EMBEDDING_WARNING, repo_id),
                    )
                    bg_conn.commit()
                except Exception:
                    logger.exception("Failed to record embedding warning for repo %s", repo_id)
            elif prev_failed:
                prev_failed = False
                try:
                    bg_conn.execute(
                        """UPDATE repos
                           SET error_message = NULL, updated_at = datetime('now')
                           WHERE id = ? AND status = 'READY' AND error_message = ?""",
                        (repo_id, _EMBEDDING_WARNING),
                    )
                    bg_conn.commit()
                except Exception:
                    logger.exception("Failed to clear embedding warning for repo %s", repo_id)

            with _embedding_lock:
                if job_key in _rerun_embeddings:
                    _rerun_embeddings.discard(job_key)
                    continue
                _active_embeddings.discard(job_key)
                break
    finally:
        if bg_conn is not None:
            bg_conn.close()
        with _embedding_lock:
            _active_embeddings.discard(job_key)
            _rerun_embeddings.discard(job_key)


def start_background_embeddings(repo_id: int) -> threading.Thread | None:
    db_path = database.DB_PATH
    job_key = (str(db_path.resolve()), repo_id)
    with _embedding_lock:
        if job_key in _active_embeddings:
            _rerun_embeddings.add(job_key)
            return None
        _active_embeddings.add(job_key)

    thread = threading.Thread(
        target=_run_embeddings_safely,
        args=(repo_id, db_path, job_key),
        name=f"repolens-embed-{repo_id}",
        daemon=True,
    )
    thread.start()
    return thread

def validate_github_url(url: str) -> str:
    url = url.strip().rstrip("/")
    prefix = "https://github.com/"
    if not url.lower().startswith(prefix):
        raise InvalidRepoUrlError("Only public GitHub URLs are supported (https://github.com/…)")
    parts = url[len(prefix):].split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise InvalidRepoUrlError("URL must be in the form https://github.com/owner/repo")
    owner, repo = parts[0].lower(), parts[1].lower()
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not repo or "?" in repo or "#" in repo:
        raise InvalidRepoUrlError("URL must be in the form https://github.com/owner/repo")
    return f"https://github.com/{owner}/{repo}"


def prepare_repo(url: str) -> int:
    clean_url = validate_github_url(url)
    clean_name = clean_url.rstrip("/").replace("https://github.com/", "").replace("/", "__")
    clone_path = Path(__file__).parent.parent / "repos" / clean_name

    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO repos (url, clone_path, status, progress, error_message, updated_at)
               VALUES (?, ?, 'PENDING', 0, NULL, datetime('now'))
               ON CONFLICT(url) DO UPDATE SET
                   status = 'PENDING',
                   progress = 0,
                   error_message = NULL,
                   updated_at = datetime('now')""",
            (clean_url, str(clone_path)),
        )
        conn.commit()
        cursor.execute("SELECT id FROM repos WHERE url = ?", (clean_url,))
        return cursor.fetchone()["id"]
    finally:
        conn.close()


def claim_repo_for_analysis(url: str) -> tuple[dict, bool]:
    clean_url = validate_github_url(url)
    clean_name = clean_url.rstrip("/").replace("https://github.com/", "").replace("/", "__")
    clone_path = Path(__file__).parent.parent / "repos" / clean_name

    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, url, status, progress, files_processed, error_message, updated_at FROM repos WHERE url = ?",
            (clean_url,),
        )
        row = cursor.fetchone()
        existing = dict(row) if row else None
        if is_job_active(existing):
            conn.rollback()
            return existing, False

        cursor.execute(
            """INSERT INTO repos (url, clone_path, status, progress, error_message, updated_at)
               VALUES (?, ?, 'PENDING', 0, NULL, datetime('now'))
               ON CONFLICT(url) DO UPDATE SET
                   status = 'PENDING',
                   progress = 0,
                   error_message = NULL,
                   updated_at = datetime('now')""",
            (clean_url, str(clone_path)),
        )
        cursor.execute(
            "SELECT id, url, status, progress, files_processed, error_message, updated_at FROM repos WHERE url = ?",
            (clean_url,),
        )
        claimed_row = dict(cursor.fetchone())
        conn.commit()
        return claimed_row, True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_repo_status(
    repo_id: int,
    status: str,
    progress: int = 0,
    error_message: str | None = None,
    files_processed: int |None = None,
    conn=None,
):
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid repo status: {status}")

    if not (0 <= progress <= 100):
        raise ValueError(f"Progress must be between 0 and 100, got {progress}")

    should_close = False
    if conn is None:
        conn = database.get_connection()
        should_close = True
    try:
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE repos
               SET status = ?, progress = ?, error_message = ?, files_processed = COALESCE(?, files_processed), updated_at = datetime('now')
               WHERE id = ?""",
            (status, progress, error_message, files_processed, repo_id),
        )
        if cursor.rowcount == 0:
            raise RepoNotFoundError(repo_id)
        conn.commit()
    finally:
        if should_close:
            conn.close()


def get_repo_status(repo_id: int | None = None, url: str | None = None) -> dict | None:
    if repo_id is None and url is None:
        raise ValueError("Either repo_id or url must be provided.")

    if repo_id is not None:
        column, value = "id", repo_id
    else:
        column, value = "url", validate_github_url(url)

    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT id, url, status, progress, files_processed, error_message, updated_at FROM repos WHERE {column} = ?",
            (value,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()

def is_job_active(repo: dict | None) -> bool:
    if not repo or repo.get("status") not in ACTIVE_STATUSES:
        return False
    updated_at = repo.get("updated_at")
    if not updated_at:
        return False
    try:
        last_update = datetime.fromisoformat(updated_at).replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - last_update).total_seconds()
        return age_seconds <= STALE_JOB_MINUTES * 60
    except ValueError:
        return False
    
    
def _query_repo_files(cursor, repo_id: int) -> list[dict]:
    cursor.execute(
        "SELECT id, path, language FROM files WHERE repo_id = ?",
        (repo_id,),
    )
    files_rows = cursor.fetchall()

    cursor.execute(
        """SELECT s.file_id, s.kind, s.name, s.start_line, s.end_line,
                  s.symbol_id, s.enclosing_class, s.signature, s.fields_json, s.calls_json
           FROM symbols s
           JOIN files f ON f.id = s.file_id
           WHERE f.repo_id = ?""",
        (repo_id,),
    )
    symbols_by_file: dict[int, list[dict]] = {}
    for r in cursor.fetchall():
        keys = r.keys()
        fields_list = json.loads(r["fields_json"]) if "fields_json" in keys and r["fields_json"] else []
        calls_list = json.loads(r["calls_json"]) if "calls_json" in keys and r["calls_json"] else []
        symbols_by_file.setdefault(r["file_id"], []).append({
            "kind": r["kind"],
            "name": r["name"],
            "start_line": r["start_line"],
            "end_line": r["end_line"],
            "id": r["symbol_id"] if "symbol_id" in keys else None,
            "enclosing_class": r["enclosing_class"] if "enclosing_class" in keys else None,
            "signature": r["signature"] if "signature" in keys else None,
            "fields": fields_list,
            "calls": calls_list,
        })

    cursor.execute(
        "SELECT from_file, to_module FROM imports WHERE repo_id = ?",
        (repo_id,),
    )
    imports_by_file: dict[str, list[str]] = {}
    for r in cursor.fetchall():
        imports_by_file.setdefault(r["from_file"], []).append(r["to_module"])

    return [
        {
            "path": f_row["path"],
            "language": f_row["language"],
            "symbols": symbols_by_file.get(f_row["id"], []),
            "imports": imports_by_file.get(f_row["path"], []),
        }
        for f_row in files_rows
    ]


def ensure_repo_exists(cursor, repo_id: int) -> None:
    cursor.execute("SELECT id FROM repos WHERE id = ?", (repo_id,))
    if not cursor.fetchone():
        raise RepoNotFoundError(repo_id)


def get_repo_structure(repo_id: int) -> dict:
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        ensure_repo_exists(cursor, repo_id)

        return {
            "repo_id": repo_id,
            "files": _query_repo_files(cursor, repo_id),
        }
    finally:
        conn.close()


def get_files_with_imports(repo_id: int) -> list[tuple[str, list[str]]]:
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        ensure_repo_exists(cursor, repo_id)

        cursor.execute("SELECT path FROM files WHERE repo_id = ?", (repo_id,))
        file_paths = [r["path"] for r in cursor.fetchall()]

        cursor.execute(
            "SELECT from_file, to_module FROM imports WHERE repo_id = ?",
            (repo_id,),
        )
        imports_by_file: dict[str, list[str]] = {}
        for r in cursor.fetchall():
            imports_by_file.setdefault(r["from_file"], []).append(r["to_module"])

        return [(path, imports_by_file.get(path, [])) for path in file_paths]
    finally:
        conn.close()


def get_repo_dump(repo_id: int) -> dict:
    conn = database.get_connection()
    try:
        conn.execute("BEGIN")
        cursor = conn.cursor()
        cursor.execute(
            "SELECT clone_path, status, error_message FROM repos WHERE id = ?",
            (repo_id,),
        )
        repo_row = cursor.fetchone()
        if not repo_row:
            raise RepoNotFoundError(repo_id)

        if repo_row["status"] != "READY":
            raise RepoNotReadyError(repo_id, repo_row["status"], repo_row["error_message"])

        files = _query_repo_files(cursor, repo_id)
        cursor.execute("SELECT caller, callee FROM call_edges WHERE repo_id = ?", (repo_id,))
        calls = [{"caller": r["caller"], "callee": r["callee"]} for r in cursor.fetchall()]

        return {
            "repo_id": repo_id,
            "repo_root": repo_row["clone_path"],
            "files": files,
            "call_graph": calls,
        }
    finally:
        conn.rollback()
        conn.close()


def _resolve_wildcard_callee(
    callee: str,
    own_pkg: str | None,
    wildcard_pkgs: list[str],
    classes_by_id: set[str],
) -> str:
    if "#" not in callee:
        return callee
    cls_part, method_part = callee.split("#", 1)
    if not cls_part or "." in cls_part:
        return callee
    if own_pkg and f"{own_pkg}.{cls_part}" in classes_by_id:
        return f"{own_pkg}.{cls_part}#{method_part}"
    matches = [
        f"{pkg}.{cls_part}"
        for pkg in dict.fromkeys(wildcard_pkgs)
        if f"{pkg}.{cls_part}" in classes_by_id
    ]
    if len(matches) == 1:
        return f"{matches[0]}#{method_part}"
    return callee


def _resolve_wildcard_call_edges(conn, repo_id: int) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "SELECT from_file, to_module FROM imports WHERE repo_id = ? AND to_module LIKE '%.*'",
        (repo_id,),
    )
    wildcards_by_file: dict[str, list[str]] = {}
    for row in cursor.fetchall():
        pkg = row["to_module"][:-2].strip()
        if pkg:
            wildcards_by_file.setdefault(row["from_file"], []).append(pkg)
    if not wildcards_by_file:
        return

    cursor.execute(
        """SELECT f.path, s.symbol_id
           FROM symbols s
           JOIN files f ON f.id = s.file_id
           WHERE f.repo_id = ? AND s.kind = 'class' AND s.symbol_id IS NOT NULL
           ORDER BY s.id""",
        (repo_id,),
    )
    classes_by_id: set[str] = set()
    file_package: dict[str, str] = {}
    for row in cursor.fetchall():
        sid = row["symbol_id"]
        classes_by_id.add(sid)
        if row["path"] not in file_package and "." in sid:
            file_package[row["path"]] = sid.rsplit(".", 1)[0]

    updated = False
    cursor.execute(
        """SELECT s.id, f.path, s.calls_json, s.raw_calls_json
           FROM symbols s
           JOIN files f ON f.id = s.file_id
           WHERE f.repo_id = ? AND COALESCE(s.raw_calls_json, s.calls_json) IS NOT NULL""",
        (repo_id,),
    )
    for row in cursor.fetchall():
        path = row["path"]
        wildcard_pkgs = wildcards_by_file.get(path)
        if not wildcard_pkgs:
            continue
        raw_calls_str = row["raw_calls_json"] if row["raw_calls_json"] is not None else row["calls_json"]
        raw_calls = json.loads(raw_calls_str)
        own_pkg = file_package.get(path)
        new_calls: list[str] = []
        for callee in raw_calls:
            resolved = _resolve_wildcard_callee(callee, own_pkg, wildcard_pkgs, classes_by_id)
            if resolved not in new_calls:
                new_calls.append(resolved)
        new_calls_str = json.dumps(new_calls)
        if new_calls_str != row["calls_json"]:
            cursor.execute(
                "UPDATE symbols SET calls_json = ? WHERE id = ?",
                (new_calls_str, row["id"]),
            )
            updated = True

    cursor.execute(
        """SELECT ce.id, f.path, ce.callee, ce.raw_callee
           FROM call_edges ce
           JOIN files f ON f.id = ce.file_id
           WHERE ce.repo_id = ?""",
        (repo_id,),
    )
    for row in cursor.fetchall():
        path = row["path"]
        wildcard_pkgs = wildcards_by_file.get(path)
        if not wildcard_pkgs:
            continue
        raw_callee = row["raw_callee"] if row["raw_callee"] is not None else row["callee"]
        resolved = _resolve_wildcard_callee(raw_callee, file_package.get(path), wildcard_pkgs, classes_by_id)
        if resolved != row["callee"]:
            cursor.execute(
                "UPDATE call_edges SET callee = ? WHERE id = ?",
                (resolved, row["id"]),
            )
            updated = True

    if updated:
        conn.commit()


def analyze_repo(url: str, repo_id: int | None = None) -> dict:
    clean_url = validate_github_url(url)
    
    if repo_id is None:
        repo_id = prepare_repo(clean_url)

    conn = database.get_connection()
    try:
        set_repo_status(repo_id, "CLONING", progress=15, conn=conn)
        clone_path = clone_repo(clean_url)

        cursor = conn.cursor()
        cursor.execute(
            "UPDATE repos SET clone_path = ?, updated_at = datetime('now') WHERE id = ?",
            (str(clone_path), repo_id),
        )
        conn.commit()

        set_repo_status(repo_id, "PARSING", progress=35, conn=conn)
        source_files = walk_source_files(clone_path)
        current_paths = {str(p.relative_to(clone_path)) for p,_ in source_files}
        cursor.execute("SELECT id, path FROM files WHERE repo_id = ?", (repo_id,))
        stale_files = []
        for r in cursor.fetchall():
            if r["path"] not in current_paths:
                stale_files.append((r["id"],r["path"]))
        for f_id, f_path in stale_files:
            cursor.execute("DELETE FROM symbols WHERE file_id = ?", (f_id,))
            cursor.execute("DELETE FROM call_edges WHERE file_id = ?", (f_id,))
            cursor.execute(
                "DELETE FROM imports WHERE repo_id = ? AND from_file = ?",
                (repo_id, f_path),
            )
            cursor.execute("DELETE FROM files WHERE id = ?", (f_id,))
        if stale_files:
            conn.commit()

        if not source_files:
            raise EmptyRepoError("No supported source files (Python, JavaScript, Java) found in this repo.")

        processed = 0
        skipped = 0

        total_source_count = len(source_files)

        for idx, (file_path, language) in enumerate(source_files):
            rel_path = str(file_path.relative_to(clone_path))
            new_hash = hash_file(file_path, root=clone_path)

            cursor.execute(
                "SELECT id, file_hash, parser_version FROM files WHERE repo_id = ? AND path = ?",
                (repo_id, rel_path),
            )
            existing = cursor.fetchone()

            if (
                existing
                and existing["file_hash"] == new_hash
                and existing["parser_version"] == parser.PARSER_VERSION
            ):
                skipped += 1
                continue

            analysis = parse_file(file_path, clone_path)
            if analysis is None:
                if existing:
                    cursor.execute(
                        "DELETE FROM imports WHERE repo_id = ? AND from_file = ?",
                        (repo_id, rel_path),
                    )
                    cursor.execute("DELETE FROM files WHERE id = ?", (existing["id"],))
                    conn.commit()
                continue
            if existing:
                file_id = existing["id"]
                cursor.execute(
                    "UPDATE files SET file_hash = ?, parser_version = ? WHERE id = ?",
                    (new_hash, parser.PARSER_VERSION, file_id),
                )
                cursor.execute("DELETE FROM symbols WHERE file_id = ?", (file_id,))
                cursor.execute("DELETE FROM call_edges WHERE file_id = ?", (file_id,))
                cursor.execute(
                    "DELETE FROM imports WHERE repo_id = ? AND from_file = ?",
                    (repo_id, rel_path),
                )
            else:
                cursor.execute(
                    "INSERT INTO files (repo_id, path, language, file_hash, parser_version) VALUES (?, ?, ?, ?, ?)",
                    (repo_id, rel_path, language, new_hash, parser.PARSER_VERSION),
                )
                file_id = cursor.lastrowid
            
            for sym in analysis.symbols:
                fields_str = json.dumps(sym.fields) if sym.fields else None
                calls_str = json.dumps(sym.calls) if sym.calls else None

                cursor.execute(
                    """INSERT INTO symbols (file_id, kind, name, start_line, end_line, source, symbol_id, enclosing_class, signature, fields_json, calls_json, raw_calls_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (file_id, sym.kind, sym.name, sym.start_line, sym.end_line, sym.source, sym.id, sym.enclosing_class, sym.signature, fields_str, calls_str, calls_str),
                )

                if sym.id and sym.calls:
                    cursor.executemany(
                        "INSERT INTO call_edges (repo_id, file_id, caller, callee, raw_callee) VALUES (?, ?, ?, ?, ?)",
                        [(repo_id, file_id, sym.id, callee, callee) for callee in sym.calls],
                    )

            for imp in analysis.imports:
                cursor.execute(
                    "INSERT INTO imports (repo_id, from_file, to_module) VALUES (?, ?, ?)",
                    (repo_id, rel_path, imp),
                )

            processed += 1

            conn.commit()

            if idx % 10 == 0:
                cur_progress = 35 + int((idx / max(1, total_source_count)) * 35)
                set_repo_status(repo_id, "PARSING", progress=cur_progress, files_processed=processed + skipped, conn=conn)

        total_files = processed + skipped
        if total_files == 0:
            raise EmptyRepoError("No parseable source files (Python, JavaScript, Java) found in this repo.")

        _resolve_wildcard_call_edges(conn, repo_id)

        msg = f"Done. {processed} files parsed, {skipped} unchanged (skipped). Embeddings running in background."
        set_repo_status(
            repo_id,
            "READY",
            progress=100,
            error_message=None,
            files_processed=total_files,
            conn=conn,
        )
        start_background_embeddings(repo_id)

        return {
            "repo_id": repo_id,
            "url": clean_url,
            "status": "READY",
            "files_processed": total_files,
            "message": msg,
        }
    except Exception as e:
        conn.rollback()
        logger.exception("Repository analysis failed for repo %s", repo_id)
        set_repo_status(
            repo_id,
            "FAILED",
            progress=0,
            error_message=_public_error_message(e),
            files_processed=0 if isinstance(e, EmptyRepoError) else None,
            conn=conn,
        )
        raise
    finally:
        conn.close()
