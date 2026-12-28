import pytest
import networkx as nx

from app.graph import build_graph, rank_files, _build_path_lookup, _resolve_module


class TestBuildGraph:

    def test_simple_edge(self):
        data = [
            ("app/main.py",  ["app.utils"]),
            ("app/utils.py", []),
        ]
        graph = build_graph(data)
        assert "app/main.py"  in graph.nodes
        assert "app/utils.py" in graph.nodes
        assert graph.has_edge("app/main.py", "app/utils.py")

    def test_no_self_loops(self):
        data = [("utils.py", ["utils"])]
        graph = build_graph(data)
        assert not graph.has_edge("utils.py", "utils.py")

    def test_isolated_nodes(self):
        data = [
            ("a.py", []),
            ("b.py", []),
        ]
        graph = build_graph(data)
        assert "a.py" in graph.nodes
        assert "b.py" in graph.nodes
        assert graph.number_of_edges() == 0

    def test_multiple_imports(self):
        data = [
            ("main.py",   ["utils", "models", "config"]),
            ("utils.py",  []),
            ("models.py", []),
            ("config.py", []),
        ]
        graph = build_graph(data)
        assert graph.out_degree("main.py") == 3


class TestRankFiles:

    def test_most_imported_ranks_first(self):
        data = [
            ("main.py",    ["utils"]),
            ("server.py",  ["utils"]),
            ("helpers.py", ["utils"]),
            ("utils.py",   []),
        ]
        graph = build_graph(data)
        ranked = rank_files(graph, top_n=4)
        top_file = ranked[0][0]
        assert top_file == "utils.py"

    def test_returns_top_n(self):
        data = [(f"file{i}.py", []) for i in range(20)]
        graph = build_graph(data)
        ranked = rank_files(graph, top_n=5)
        assert len(ranked) <= 5

    def test_single_node_graph(self):
        graph = build_graph([("only.py", [])])
        ranked = rank_files(graph, top_n=10)
        assert len(ranked) == 1
        assert ranked[0][0] == "only.py"

    def test_scores_are_floats(self):
        data = [("a.py", ["b"]), ("b.py", [])]
        graph = build_graph(data)
        ranked = rank_files(graph)
        for _, score in ranked:
            assert isinstance(score, float)


class TestPathLookup:

    def test_basename_lookup(self):
        paths = {"app/utils.py"}
        lookup = _build_path_lookup(paths)
        resolved = _resolve_module("utils", "app/main.py", lookup)
        assert resolved == "app/utils.py"

    def test_dotted_lookup(self):
        paths = {"app/utils.py"}
        lookup = _build_path_lookup(paths)
        resolved = _resolve_module("app.utils", "other.py", lookup)
        assert resolved == "app/utils.py"

    def test_external_module_returns_none(self):
        paths = {"main.py"}
        lookup = _build_path_lookup(paths)
        resolved = _resolve_module("numpy", "main.py", lookup)
        assert resolved is None

    def test_java_import_resolves_edge(self):
        data = [
            ("src/main/java/com/example/OrderController.java", ["com.example.OrderService"]),
            ("src/main/java/com/example/OrderService.java", []),
        ]
        graph = build_graph(data)
        assert graph.has_edge(
            "src/main/java/com/example/OrderController.java",
            "src/main/java/com/example/OrderService.java",
        )

    def test_external_dotted_import_does_not_match_same_basename(self):
        paths = {"src/requests/exceptions.py", "tests/testserver/server.py"}
        lookup = _build_path_lookup(paths)
        assert _resolve_module("urllib3.exceptions", "src/requests/adapters.py", lookup) is None
        assert _resolve_module("http.server", "tests/conftest.py", lookup) is None

    def test_qualified_import_beats_basename_collision(self):
        paths = {"src/requests/compat.py", "tests/compat.py"}
        lookup = _build_path_lookup(paths)
        assert _resolve_module("requests.compat", "tests/test_requests.py", lookup) == "src/requests/compat.py"

    def test_relative_import_uses_from_path_directory(self):
        paths = {"src/auth/utils.js", "src/payments/utils.js", "src/shared/format.js"}
        lookup = _build_path_lookup(paths)
        assert _resolve_module("./utils", "src/auth/service.js", lookup) == "src/auth/utils.js"
        assert _resolve_module("./utils", "src/payments/charge.js", lookup) == "src/payments/utils.js"
        assert _resolve_module("../shared/format", "src/auth/service.js", lookup) == "src/shared/format.js"

    def test_ambiguous_bare_import_prefers_same_dir_else_none(self):
        paths = {"auth/utils.py", "payments/utils.py"}
        lookup = _build_path_lookup(paths)
        assert _resolve_module("utils", "auth/service.py", lookup) == "auth/utils.py"
        assert _resolve_module("utils", "other/main.py", lookup) is None
