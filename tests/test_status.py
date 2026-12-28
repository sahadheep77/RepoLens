import pytest
from fastapi.testclient import TestClient

from app import analyzer, database
from app.main import app


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_repolens.db")
    monkeypatch.setattr(database, "_initialized", False)
    database.init_db()
    return tmp_path / "test_repolens.db"


class TestGetRepoStatus:

    def test_returns_none_when_missing(self, isolated_db):
        assert analyzer.get_repo_status(repo_id=999) is None
        assert analyzer.get_repo_status(url="https://github.com/org/missing") is None

    def test_requires_id_or_url(self, isolated_db):
        with pytest.raises(ValueError):
            analyzer.get_repo_status()

    def test_lookup_by_id_and_url(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/sample/")
        analyzer.set_repo_status(repo_id, "PARSING", progress=55, files_processed=12)

        by_id = analyzer.get_repo_status(repo_id=repo_id)
        by_url = analyzer.get_repo_status(url="https://github.com/org/sample")

        assert by_id == by_url
        assert by_id["id"] == repo_id
        assert by_id["status"] == "PARSING"
        assert by_id["progress"] == 55
        assert by_id["files_processed"] == 12


class TestStatusAndDuplicateAnalyzeApi:

    def test_status_endpoint_returns_404_when_missing(self, isolated_db):
        client = TestClient(app)
        res = client.get("/repos/999/status")
        assert res.status_code == 404

    def test_status_endpoint_returns_live_status(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/demo")
        analyzer.set_repo_status(repo_id, "INDEXING", progress=85, files_processed=18)

        client = TestClient(app)
        res = client.get(f"/repos/{repo_id}/status")
        assert res.status_code == 200
        body = res.json()
        assert body["repo_id"] == repo_id
        assert body["status"] == "INDEXING"
        assert body["progress"] == 85
        assert body["files_processed"] == 18

    def test_analyze_skips_duplicate_when_job_active(self, isolated_db, monkeypatch):
        calls = []
        monkeypatch.setattr(analyzer, "analyze_repo", lambda url, repo_id=None: calls.append((url, repo_id)))

        repo_id = analyzer.prepare_repo("https://github.com/org/busy-repo")
        analyzer.set_repo_status(repo_id, "CLONING", progress=15)

        client = TestClient(app)
        res = client.post("/analyze", json={"url": "https://github.com/org/busy-repo"})
        assert res.status_code == 202
        body = res.json()
        assert body["repo_id"] == repo_id
        assert body["status"] == "CLONING"
        assert calls == []
        assert analyzer.get_repo_status(repo_id=repo_id)["status"] == "CLONING"

    def test_analyze_runs_again_when_ready(self, isolated_db, monkeypatch):
        calls = []

        def fake_analyze(url, repo_id=None):
            calls.append((url, repo_id))
            return {
                "repo_id": repo_id,
                "url": url,
                "status": "READY",
                "files_processed": 5,
                "message": "Done.",
            }

        monkeypatch.setattr(analyzer, "analyze_repo", fake_analyze)

        repo_id = analyzer.prepare_repo("https://github.com/org/done-repo")
        analyzer.set_repo_status(repo_id, "READY", progress=100, files_processed=5)

        client = TestClient(app)
        res = client.post("/analyze", json={"url": "https://github.com/org/done-repo"})
        assert res.status_code == 202
        body = res.json()
        assert body["repo_id"] == repo_id
        assert body["status"] == "PENDING"
        assert len(calls) == 1


class TestStructureAndDumpApi:

    def test_structure_and_dump_return_404_when_missing(self, isolated_db):
        client = TestClient(app)
        assert client.get("/repos/999/structure").status_code == 404
        assert client.get("/repos/999/dump").status_code == 404

    def test_structure_and_dump_return_files_symbols_and_calls(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/order-service")
        conn = database.get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO files (repo_id, path, language, file_hash) VALUES (?, ?, ?, ?)",
                (repo_id, "src/OrderService.java", "java", "abc123"),
            )
            file_id = cursor.lastrowid
            cursor.execute(
                """INSERT INTO symbols (file_id, kind, name, start_line, end_line, source, symbol_id, enclosing_class, signature, fields_json, calls_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    file_id,
                    "method",
                    "processOrder",
                    10,
                    25,
                    "public void processOrder(Long id) {}",
                    "com.example.OrderService#processOrder(Long)",
                    "com.example.OrderService",
                    "public void processOrder(Long id)",
                    '["private final OrderRepo repo;"]',
                    '["com.example.OrderRepo#findById"]',
                ),
            )
            cursor.execute(
                "INSERT INTO imports (repo_id, from_file, to_module) VALUES (?, ?, ?)",
                (repo_id, "src/OrderService.java", "com.example.OrderRepo"),
            )
            cursor.execute(
                "INSERT INTO call_edges (repo_id, caller, callee) VALUES (?, ?, ?)",
                (repo_id, "com.example.OrderService#processOrder(Long)", "com.example.OrderRepo#findById"),
            )
            conn.commit()
        finally:
            conn.close()

        client = TestClient(app)

        struct_res = client.get(f"/repos/{repo_id}/structure")
        assert struct_res.status_code == 200
        struct_body = struct_res.json()
        assert struct_body["repo_id"] == repo_id
        assert len(struct_body["files"]) == 1
        f = struct_body["files"][0]
        assert f["path"] == "src/OrderService.java"
        assert f["imports"] == ["com.example.OrderRepo"]
        assert f["symbols"][0]["id"] == "com.example.OrderService#processOrder(Long)"
        assert f["symbols"][0]["fields"] == ["private final OrderRepo repo;"]
        assert f["symbols"][0]["calls"] == ["com.example.OrderRepo#findById"]

        analyzer.set_repo_status(repo_id, "READY", progress=100, files_processed=1)
        dump_res = client.get(f"/repos/{repo_id}/dump")
        assert dump_res.status_code == 200
        dump_body = dump_res.json()
        assert dump_body["repo_id"] == repo_id
        assert "order-service" in dump_body["repo_root"]
        assert dump_body["files"] == struct_body["files"]
        assert dump_body["call_graph"] == [
            {
                "caller": "com.example.OrderService#processOrder(Long)",
                "callee": "com.example.OrderRepo#findById",
            }
        ]

    def test_dump_returns_409_when_not_ready(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/in-progress")
        client = TestClient(app)

        res_pending = client.get(f"/repos/{repo_id}/dump")
        assert res_pending.status_code == 409
        assert "PENDING" in res_pending.json()["detail"]

        analyzer.set_repo_status(repo_id, "PARSING", progress=50)
        res_parsing = client.get(f"/repos/{repo_id}/dump")
        assert res_parsing.status_code == 409
        assert "PARSING" in res_parsing.json()["detail"]

        analyzer.set_repo_status(repo_id, "FAILED", progress=0, error_message="clone failed")
        res_failed = client.get(f"/repos/{repo_id}/dump")
        assert res_failed.status_code == 409
        assert "FAILED" in res_failed.json()["detail"]
        assert "clone failed" in res_failed.json()["detail"]


class TestSetRepoStatusValidation:

    def test_rejects_invalid_status(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/status-check")
        with pytest.raises(ValueError, match="Invalid repo status"):
            analyzer.set_repo_status(repo_id, "UNKNOWN", progress=10)

    def test_rejects_out_of_range_progress(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/progress-check")
        with pytest.raises(ValueError, match="between 0 and 100"):
            analyzer.set_repo_status(repo_id, "PARSING", progress=-1)
        with pytest.raises(ValueError, match="between 0 and 100"):
            analyzer.set_repo_status(repo_id, "PARSING", progress=101)

    def test_raises_when_repo_id_missing(self, isolated_db):
        with pytest.raises(ValueError, match="not found"):
            analyzer.set_repo_status(999, "READY", progress=100)

    def test_preserves_files_processed_when_omitted(self, isolated_db):
        repo_id = analyzer.prepare_repo("https://github.com/org/preserve-count")
        analyzer.set_repo_status(repo_id, "PARSING", progress=50, files_processed=14)
        analyzer.set_repo_status(repo_id, "FAILED", progress=0, error_message="network drop")

        status = analyzer.get_repo_status(repo_id=repo_id)
        assert status["status"] == "FAILED"
        assert status["files_processed"] == 14


class TestAnalyzeRepoLocking:

    def test_analyze_repo_with_files_does_not_lock_sqlite(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "sample_repo"
        repo_dir.mkdir()
        (repo_dir / "main.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (repo_dir / "utils.py").write_text("def helper():\n    return 42\n", encoding="utf-8")

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        started = []
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: started.append(rid))

        result = analyzer.analyze_repo("https://github.com/org/sample-repo")
        assert result["status"] == "READY"
        assert result["files_processed"] == 2
        assert started == [result["repo_id"]]

        status = analyzer.get_repo_status(repo_id=result["repo_id"])
        assert status["status"] == "READY"
        assert status["progress"] == 100
        assert status["files_processed"] == 2

    def test_analyze_repo_rolls_back_and_marks_failed_on_error(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "broken_repo"
        repo_dir.mkdir()
        (repo_dir / "main.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)

        def broken_parse(file_path, repo_root):
            conn = analyzer.database.get_connection()
            conn.close()
            raise RuntimeError("parse boom")

        monkeypatch.setattr(analyzer, "parse_file", broken_parse)

        with pytest.raises(RuntimeError, match="parse boom"):
            analyzer.analyze_repo("https://github.com/org/broken-repo")

        status = analyzer.get_repo_status(url="https://github.com/org/broken-repo")
        assert status["status"] == "FAILED"
        assert status["error_message"] == "Analysis failed due to an internal error."
        assert "parse boom" not in status["error_message"]

    def test_embedding_failure_rolls_back_uncommitted_and_still_marks_ready(self, isolated_db, tmp_path, monkeypatch):
        import threading

        repo_dir = tmp_path / "embed_warn_repo"
        repo_dir.mkdir()
        (repo_dir / "main.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        done_event = threading.Event()
        threads = []
        real_start = analyzer.start_background_embeddings

        def capture_start(rid):
            t = real_start(rid)
            if t is not None:
                threads.append(t)
            return t

        def broken_embed(conn, repo_id, **kwargs):
            try:
                conn.execute(
                    "INSERT INTO files (repo_id, path, language, file_hash) VALUES (?, ?, ?, ?)",
                    (repo_id, "uncommitted.py", "python", "xyz"),
                )
                raise RuntimeError("embedding boom")
            finally:
                done_event.set()

        monkeypatch.setattr(analyzer, "start_background_embeddings", capture_start)
        monkeypatch.setattr(analyzer.embedder, "embed_symbols", broken_embed)

        result = analyzer.analyze_repo("https://github.com/org/embed-warn-repo")
        assert result["status"] == "READY"
        assert done_event.wait(timeout=5)
        for t in threads:
            t.join(timeout=5)

        status = analyzer.get_repo_status(repo_id=result["repo_id"])
        assert status["status"] == "READY"
        assert status["progress"] == 100
        assert status["files_processed"] == 1
        assert status["error_message"] == "Embeddings skipped due to an internal error."
        assert "embedding boom" not in status["error_message"]

        dump = analyzer.get_repo_dump(result["repo_id"])
        assert [f["path"] for f in dump["files"]] == ["main.py"]

    def test_ready_and_dump_do_not_wait_for_embeddings(self, isolated_db, tmp_path, monkeypatch):
        import threading

        repo_dir = tmp_path / "slow_embed_repo"
        repo_dir.mkdir()
        (repo_dir / "main.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

        entered = threading.Event()
        release = threading.Event()
        threads = []
        real_start = analyzer.start_background_embeddings

        def capture_start(rid):
            t = real_start(rid)
            if t is not None:
                threads.append(t)
            return t

        def slow_embed(conn, repo_id, **kwargs):
            entered.set()
            release.wait(timeout=5)
            return 0

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", capture_start)
        monkeypatch.setattr(analyzer.embedder, "embed_symbols", slow_embed)

        result = analyzer.analyze_repo("https://github.com/org/slow-embed-repo")
        assert result["status"] == "READY"
        assert entered.wait(timeout=5)
        assert len(threads) == 1
        assert threads[0].is_alive()

        # Starting a second embedding job for the same repo is deduplicated while running.
        assert real_start(result["repo_id"]) is None

        # Dump is immediately available while embeddings are still blocked.
        dump = analyzer.get_repo_dump(result["repo_id"])
        assert [f["path"] for f in dump["files"]] == ["main.py"]

        release.set()
        threads[0].join(timeout=5)
        assert not threads[0].is_alive()

    def test_rerun_preserves_call_edges_for_unchanged_files(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "java_repo"
        repo_dir.mkdir()
        (repo_dir / "OrderService.java").write_text(
            "package com.example;\n"
            "public class OrderService {\n"
            "    public void checkout() { process(); }\n"
            "    public void process() {}\n"
            "}\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        first = analyzer.analyze_repo("https://github.com/org/java-repo")
        second = analyzer.analyze_repo("https://github.com/org/java-repo", repo_id=first["repo_id"])

        assert "1 unchanged (skipped)" in second["message"]
        dump = analyzer.get_repo_dump(first["repo_id"])
        assert len(dump["call_graph"]) == 1
        assert dump["call_graph"][0]["caller"] == "com.example.OrderService#checkout()"

    def test_rerun_prunes_deleted_renamed_and_emptied_files(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "prune_repo"
        repo_dir.mkdir()
        (repo_dir / "A.java").write_text(
            "package p; class A { void run() { go(); } void go() {} }\n", encoding="utf-8"
        )
        (repo_dir / "B.java").write_text(
            "package p; class B { void hi() {} }\n", encoding="utf-8"
        )
        (repo_dir / "C.java").write_text(
            "package p; class C { void yo() {} }\n", encoding="utf-8"
        )

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        first = analyzer.analyze_repo("https://github.com/org/prune-repo")
        rid = first["repo_id"]
        assert len(analyzer.get_repo_dump(rid)["call_graph"]) == 1

        (repo_dir / "A.java").unlink()
        (repo_dir / "B.java").rename(repo_dir / "B2.java")
        (repo_dir / "C.java").write_text("  ", encoding="utf-8")

        analyzer.analyze_repo("https://github.com/org/prune-repo", repo_id=rid)
        dump = analyzer.get_repo_dump(rid)
        assert [f["path"] for f in dump["files"]] == ["B2.java"]
        assert dump["call_graph"] == []

    def test_interrupted_parse_preserves_call_edges_for_committed_files(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "crash_repo"
        repo_dir.mkdir()
        (repo_dir / "A.java").write_text(
            "package p; class A { void run() { go(); } void go() {} }\n", encoding="utf-8"
        )
        (repo_dir / "B.java").write_text(
            "package p; class B { void hi() { bye(); } void bye() {} }\n", encoding="utf-8"
        )

        real_parse = analyzer.parse_file
        state = {"crash_on_b": True}

        def flaky_parse(file_path, repo_root):
            if state["crash_on_b"] and file_path.name == "B.java":
                raise RuntimeError("simulated mid-parse crash")
            return real_parse(file_path, repo_root)

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "parse_file", flaky_parse)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        with pytest.raises(RuntimeError, match="simulated mid-parse crash"):
            analyzer.analyze_repo("https://github.com/org/crash-repo")

        state["crash_on_b"] = False
        second = analyzer.analyze_repo("https://github.com/org/crash-repo")
        assert "1 unchanged (skipped)" in second["message"]

        dump = analyzer.get_repo_dump(second["repo_id"])
        callers = {e["caller"] for e in dump["call_graph"]}
        assert "p.A#run()" in callers
        assert "p.B#hi()" in callers

    def test_concurrent_claim_allows_only_one_winner(self, isolated_db):
        import threading

        barrier = threading.Barrier(6)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait()
                results.append(analyzer.claim_repo_for_analysis("https://github.com/org/race-repo"))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        winners = [row for row, claimed in results if claimed]
        losers = [row for row, claimed in results if not claimed]
        assert len(winners) == 1
        assert len(losers) == 5
        assert {r["id"] for r, _ in results} == {winners[0]["id"]}

    def test_rerun_reparses_when_parser_version_changes_or_missing(self, isolated_db, tmp_path, monkeypatch):
        from app import database, parser

        repo_dir = tmp_path / "version_repo"
        repo_dir.mkdir()
        (repo_dir / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        first = analyzer.analyze_repo("https://github.com/org/version-repo")
        assert "1 files parsed, 0 unchanged" in first["message"]

        second = analyzer.analyze_repo("https://github.com/org/version-repo", repo_id=first["repo_id"])
        assert "0 files parsed, 1 unchanged" in second["message"]

        monkeypatch.setattr(parser, "PARSER_VERSION", "999")
        third = analyzer.analyze_repo("https://github.com/org/version-repo", repo_id=first["repo_id"])
        assert "1 files parsed, 0 unchanged" in third["message"]

        conn = database.get_connection()
        try:
            stored = conn.execute(
                "SELECT parser_version FROM files WHERE repo_id = ?", (first["repo_id"],)
            ).fetchone()["parser_version"]
            assert stored == "999"

            conn.execute("UPDATE files SET parser_version = NULL WHERE repo_id = ?", (first["repo_id"],))
            conn.commit()
        finally:
            conn.close()

        fourth = analyzer.analyze_repo("https://github.com/org/version-repo", repo_id=first["repo_id"])
        assert "1 files parsed, 0 unchanged" in fourth["message"]

    def test_empty_repo_and_deleted_all_files_prune_stale_and_fail(self, isolated_db, tmp_path, monkeypatch):
        from app.exceptions import EmptyRepoError

        repo_dir = tmp_path / "empty_transition_repo"
        repo_dir.mkdir()
        (repo_dir / "README.md").write_text("# empty\n", encoding="utf-8")
        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        with pytest.raises(EmptyRepoError, match="No supported source files"):
            analyzer.analyze_repo("https://github.com/org/empty-repo")
        status = analyzer.get_repo_status(url="https://github.com/org/empty-repo")
        assert status["status"] == "FAILED"
        assert status["files_processed"] == 0

        # Now index a repo with one file, then delete it and re-run.
        (repo_dir / "A.java").write_text("package p; class A { void run() { go(); } void go() {} }\n", encoding="utf-8")
        first = analyzer.analyze_repo("https://github.com/org/empty-transition")
        rid = first["repo_id"]
        assert len(analyzer.get_repo_structure(rid)["files"]) == 1

        (repo_dir / "A.java").unlink()
        with pytest.raises(EmptyRepoError, match="No supported source files"):
            analyzer.analyze_repo("https://github.com/org/empty-transition", repo_id=rid)
        status = analyzer.get_repo_status(repo_id=rid)
        assert status["status"] == "FAILED"
        assert status["files_processed"] == 0
        assert analyzer.get_repo_structure(rid)["files"] == []

    def test_whitespace_only_repo_fails_instead_of_ready(self, isolated_db, tmp_path, monkeypatch):
        from app.exceptions import EmptyRepoError

        repo_dir = tmp_path / "ws_repo"
        repo_dir.mkdir()
        (repo_dir / "blank.py").write_text("   \n\t ", encoding="utf-8")
        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        with pytest.raises(EmptyRepoError, match="No parseable source files"):
            analyzer.analyze_repo("https://github.com/org/ws-repo")
        status = analyzer.get_repo_status(url="https://github.com/org/ws-repo")
        assert status["status"] == "FAILED"
        assert status["files_processed"] == 0

    def test_wildcard_imports_resolve_internal_java_callees_across_repo(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "wildcard_repo"
        (repo_dir / "app").mkdir(parents=True)
        (repo_dir / "svc").mkdir(parents=True)
        (repo_dir / "other").mkdir(parents=True)

        (repo_dir / "app" / "OrderController.java").write_text(
            "package com.example.app;\n"
            "import com.example.svc.*;\n"
            "import com.example.other.*;\n"
            "import java.util.*;\n"
            "public class OrderController {\n"
            "    private OrderService service;\n"
            "    private Shared dup;\n"
            "    private LocalHelper local;\n"
            "    private List<String> items;\n"
            "    public void run() {\n"
            "        service.checkout();\n"
            "        dup.ping();\n"
            "        local.help();\n"
            "        items.size();\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        (repo_dir / "app" / "LocalHelper.java").write_text(
            "package com.example.app;\npublic class LocalHelper { public void help() {} }\n",
            encoding="utf-8",
        )
        (repo_dir / "svc" / "Shared.java").write_text(
            "package com.example.svc;\npublic class Shared { public void ping() {} }\n",
            encoding="utf-8",
        )
        (repo_dir / "other" / "Shared.java").write_text(
            "package com.example.other;\npublic class Shared { public void ping() {} }\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        first = analyzer.analyze_repo("https://github.com/org/wildcard-repo")
        rid = first["repo_id"]
        dump1 = analyzer.get_repo_dump(rid)
        callees1 = {e["callee"] for e in dump1["call_graph"]}
        # Before OrderService.java exists, stays unqualified; same-package wins; ambiguous & JDK stay unqualified.
        assert "OrderService#checkout" in callees1
        assert "com.example.app.LocalHelper#help" in callees1
        assert "Shared#ping" in callees1
        assert "List#size" in callees1

        # Adding OrderService.java on a re-run resolves the existing edge without re-parsing OrderController.java.
        (repo_dir / "svc" / "OrderService.java").write_text(
            "package com.example.svc;\npublic class OrderService { public void checkout() {} }\n",
            encoding="utf-8",
        )
        second = analyzer.analyze_repo("https://github.com/org/wildcard-repo", repo_id=rid)
        assert "4 unchanged (skipped)" in second["message"]

        dump2 = analyzer.get_repo_dump(rid)
        callees2 = {e["callee"] for e in dump2["call_graph"]}
        assert "com.example.svc.OrderService#checkout" in callees2
        assert "OrderService#checkout" not in callees2

        ctrl_file = next(f for f in dump2["files"] if f["path"].endswith("OrderController.java"))
        run_sym = next(s for s in ctrl_file["symbols"] if s["name"] == "run")
        assert "com.example.svc.OrderService#checkout" in run_sym["calls"]
        assert "com.example.app.LocalHelper#help" in run_sym["calls"]
        assert "Shared#ping" in run_sym["calls"]
        assert "List#size" in run_sym["calls"]

    def test_moving_java_class_between_packages_updates_unchanged_caller(self, isolated_db, tmp_path, monkeypatch):
        repo_dir = tmp_path / "move_pkg_repo"
        (repo_dir / "app").mkdir(parents=True)
        (repo_dir / "pkg1").mkdir(parents=True)
        (repo_dir / "pkg2").mkdir(parents=True)

        (repo_dir / "app" / "OrderController.java").write_text(
            "package com.example.app;\n"
            "import com.example.pkg1.*;\n"
            "import com.example.pkg2.*;\n"
            "public class OrderController {\n"
            "    private OrderService service;\n"
            "    public void run() { service.checkout(); }\n"
            "}\n",
            encoding="utf-8",
        )
        (repo_dir / "pkg1" / "OrderService.java").write_text(
            "package com.example.pkg1;\npublic class OrderService { public void checkout() {} }\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", lambda rid: None)

        first = analyzer.analyze_repo("https://github.com/org/move-pkg-repo")
        rid = first["repo_id"]
        assert {e["callee"] for e in analyzer.get_repo_dump(rid)["call_graph"]} == {
            "com.example.pkg1.OrderService#checkout"
        }

        # Move OrderService from pkg1 -> pkg2 while leaving OrderController.java untouched.
        (repo_dir / "pkg1" / "OrderService.java").unlink()
        (repo_dir / "pkg2" / "OrderService.java").write_text(
            "package com.example.pkg2;\npublic class OrderService { public void checkout() {} }\n",
            encoding="utf-8",
        )
        second = analyzer.analyze_repo("https://github.com/org/move-pkg-repo", repo_id=rid)
        assert "1 unchanged (skipped)" in second["message"]

        dump2 = analyzer.get_repo_dump(rid)
        assert {e["callee"] for e in dump2["call_graph"]} == {
            "com.example.pkg2.OrderService#checkout"
        }
        ctrl_file = next(f for f in dump2["files"] if f["path"].endswith("OrderController.java"))
        run_sym = next(s for s in ctrl_file["symbols"] if s["name"] == "run")
        assert run_sym["calls"] == ["com.example.pkg2.OrderService#checkout"]

        # Delete OrderService completely: edge reverts to unqualified instead of keeping stale pkg2.
        (repo_dir / "pkg2" / "OrderService.java").unlink()
        analyzer.analyze_repo("https://github.com/org/move-pkg-repo", repo_id=rid)
        dump3 = analyzer.get_repo_dump(rid)
        assert {e["callee"] for e in dump3["call_graph"]} == {"OrderService#checkout"}
        ctrl_file3 = next(f for f in dump3["files"] if f["path"].endswith("OrderController.java"))
        run_sym3 = next(s for s in ctrl_file3["symbols"] if s["name"] == "run")
        assert run_sym3["calls"] == ["OrderService#checkout"]

    def test_overlapping_reindex_reruns_background_embeddings_for_new_symbols(self, isolated_db, tmp_path, monkeypatch):
        import threading

        repo_dir = tmp_path / "overlap_embed_repo"
        repo_dir.mkdir()
        (repo_dir / "a.py").write_text("def first():\n    return 1\n", encoding="utf-8")

        pass1_started = threading.Event()
        release_pass1 = threading.Event()
        calls = 0
        seen_symbol_names: list[set[str]] = []
        threads = []
        real_start = analyzer.start_background_embeddings

        def capture_start(rid):
            t = real_start(rid)
            if t is not None:
                threads.append(t)
            return t

        def tracking_embed(conn, repo_id, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                pass1_started.set()
                release_pass1.wait(timeout=5)
            rows = conn.execute(
                """SELECT s.name FROM symbols s
                   JOIN files f ON f.id = s.file_id
                   WHERE f.repo_id = ?""",
                (repo_id,),
            ).fetchall()
            seen_symbol_names.append({r["name"] for r in rows})
            return len(rows)

        monkeypatch.setattr(analyzer, "clone_repo", lambda url: repo_dir)
        monkeypatch.setattr(analyzer, "start_background_embeddings", capture_start)
        monkeypatch.setattr(analyzer.embedder, "embed_symbols", tracking_embed)

        first = analyzer.analyze_repo("https://github.com/org/overlap-embed-repo")
        rid = first["repo_id"]
        assert pass1_started.wait(timeout=5)

        # Reindex while pass 1 is still active, adding a new symbol.
        (repo_dir / "b.py").write_text("def second():\n    return 2\n", encoding="utf-8")
        analyzer.analyze_repo("https://github.com/org/overlap-embed-repo", repo_id=rid)
        assert len(threads) == 1  # No overlapping second thread spawned.

        release_pass1.set()
        threads[0].join(timeout=5)
        assert not threads[0].is_alive()
        assert calls == 2
        assert "second" in seen_symbol_names[1]
