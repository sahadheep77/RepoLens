import posixpath

import networkx as nx

_SOURCE_EXTS = (".py", ".js", ".java")


def build_graph(files_with_imports: list[tuple[str, list[str]]]) -> nx.DiGraph:
    graph = nx.DiGraph()
    all_paths = {path for path, _ in files_with_imports}
    for path in all_paths:
        graph.add_node(path)

    path_lookup = _build_path_lookup(all_paths)

    for from_path, imports in files_with_imports:
        for module in imports:
            resolved = _resolve_module(module, from_path, path_lookup)
            if resolved and resolved != from_path:
                graph.add_edge(from_path, resolved)

    return graph


def _normalize_path(path: str) -> str:
    norm = path.replace("\\", "/")
    if norm.endswith(_SOURCE_EXTS):
        norm = norm.rsplit(".", 1)[0]
    return norm


def _add_lookup_entry(lookup: dict[str, list[str]], key: str, path: str) -> None:
    entries = lookup.setdefault(key, [])
    if path not in entries:
        entries.append(path)


def _build_path_lookup(all_paths: set[str]) -> dict[str, list[str]]:
    lookup: dict[str, list[str]] = {}
    for path in sorted(all_paths):
        no_ext = _normalize_path(path)
        parts = no_ext.split("/")

        for i in range(len(parts)):
            suffix = "/".join(parts[i:])
            _add_lookup_entry(lookup, suffix, path)

        if "-" in parts[-1]:
            alt_parts = parts[:-1] + [parts[-1].replace("-", "_")]
            for i in range(len(alt_parts)):
                _add_lookup_entry(lookup, "/".join(alt_parts[i:]), path)

        # Allow package imports like "requests" to match "src/requests/__init__.py".
        if parts[-1] == "__init__" and len(parts) > 1:
            pkg_parts = parts[:-1]
            for i in range(len(pkg_parts)):
                _add_lookup_entry(lookup, "/".join(pkg_parts[i:]), path)

    return lookup


def _pick_candidate(candidates: list[str], target: str, from_path: str) -> str | None:
    if len(candidates) == 1:
        return candidates[0]

    exact = [c for c in candidates if _normalize_path(c) == target]
    if len(exact) == 1:
        return exact[0]

    from_dir = posixpath.dirname(from_path.replace("\\", "/"))
    same_dir = [c for c in candidates if posixpath.dirname(c.replace("\\", "/")) == from_dir]
    if len(same_dir) == 1:
        return same_dir[0]

    return None


def _resolve_module(module: str, from_path: str, lookup: dict[str, list[str]]) -> str | None:
    raw = module.strip().replace("\\", "/")
    if not raw:
        return None

    # Resolve explicit relative paths (./foo, ../bar) against the importing file's directory.
    if raw.startswith(("./", "../")):
        base_dir = posixpath.dirname(from_path.replace("\\", "/"))
        joined = posixpath.normpath(posixpath.join(base_dir, raw))
        target = _normalize_path(joined)
        candidates = lookup.get(target)
        return _pick_candidate(candidates, target, from_path) if candidates else None

    target = _normalize_path(raw).replace(".", "/")
    candidates = lookup.get(target)
    if candidates:
        return _pick_candidate(candidates, target, from_path)

    return None


def rank_files(graph: nx.DiGraph, top_n: int = 10) -> list[tuple[str, float]]:
    if len(graph.nodes) < 2:
        ranked = sorted(
            ((n, float(graph.in_degree(n))) for n in graph.nodes),
            key=lambda x: x[1],
            reverse=True,
        )
        return ranked[:top_n]

    try:
        scores = nx.pagerank(graph, alpha=0.85, max_iter=100)
    except nx.PowerIterationFailedConvergence:
        scores = {n: float(graph.in_degree(n)) for n in graph.nodes}

    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    return ranked[:top_n]


def get_graph_stats(graph: nx.DiGraph) -> dict:
    return {
        "nodes": graph.number_of_nodes(),
        "edges": graph.number_of_edges(),
        "is_dag": nx.is_directed_acyclic_graph(graph),
    }


def get_graph_data(graph: nx.DiGraph) -> dict:
    if len(graph.nodes) < 2:
        scores = {n: float(graph.in_degree(n)) for n in graph.nodes}
    else:
        try:
            scores = nx.pagerank(graph, alpha=0.85, max_iter=100)
        except Exception:
            scores = {n: float(graph.in_degree(n)) for n in graph.nodes}

    nodes = []
    for node in graph.nodes:
        clean_path = node.replace("\\", "/")
        label = clean_path.split("/")[-1]
        score = scores.get(node, 0.0)
        nodes.append({
            "id": clean_path,
            "label": label,
            "title": f"{clean_path} (PageRank: {score:.4f})",
            "score": round(score, 5),
            "value": max(5, int(score * 200)),
        })

    edges = [
        {
            "from": u.replace("\\", "/"),
            "to": v.replace("\\", "/"),
            "arrows": "to",
        }
        for u, v in graph.edges
    ]
    return {"nodes": nodes, "edges": edges}

