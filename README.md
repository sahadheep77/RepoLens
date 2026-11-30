# RepoLens

RepoLens is an automated static analysis and codebase intelligence engine for GitHub repositories. Given a public repository URL, it clones the source code, parses Abstract Syntax Trees across Java, Python, and JavaScript, builds file dependency and method call graphs, ranks architectural hub files using Google PageRank, and indexes code symbols for 100% offline natural-language search.

It is built with Python, FastAPI, Tree-sitter, NetworkX, Sentence-Transformers, NumPy, and SQLite, exposing a REST API and a structured JSON call-graph exporter for downstream code analysis or LLM pipelines.

---

## Why I Built This (Problem and Motivation)

Understanding an unfamiliar codebase—or supplying accurate architectural context to downstream LLM workflows—quickly runs into two bottlenecks: naive text search cannot distinguish a symbol definition from a string literal or trace cross-module dependencies, and pasting an entire repository into a language model blows past context windows while missing structural relationships.

RepoLens solves this deterministically before any LLM gets involved. Instead of fragile regular expressions or external API calls, it combines compiler-grade AST parsing, graph centrality algorithms, and local neural embeddings to produce a clean structural and semantic index of any repository.

---

## Core Capabilities

- Polyglot Tree-sitter AST Parsing: Parses Java, Python, and JavaScript files into syntax trees without regex heuristics. For Java, it resolves package names, imports, classes, fields, constructors, method signatures, formal parameter types, and method invocation targets (package.Class#method(Params) and call edges). For Python and JavaScript, it extracts classes, functions, arrow functions, ES module imports, and CommonJS require() calls.
- Architectural Centrality (NetworkX + PageRank): Constructs a directed dependency graph from internal repository imports and computes Google PageRank scores (alpha = 0.85) to highlight core architectural hubs and shared utilities rather than peripheral leaf scripts.
- 100% Offline Semantic Vector Search: Uses a locally run Sentence-Transformer neural model (all-MiniLM-L6-v2) to encode symbols and code bodies into 384-dimensional normalized float32 vectors, paired with NumPy matrix dot-product cosine similarity—requiring zero cloud API keys or recurring costs.
- Incremental SHA-256 File Caching: Computes a SHA-256 fingerprint for every supported source file. When re-analyzing a repository, unchanged files are skipped and existing parsed data is reused.
- Asynchronous Background Pipeline and Live Tracking: Long-running repository ingestion runs inside FastAPI background tasks. POST /analyze returns HTTP 202 Accepted immediately while clients poll live progress across stages (PENDING -> CLONING -> PARSING -> INDEXING -> READY).
- Structured Call-Graph Export: Exposes a complete structural snapshot endpoint (GET /repos/{repo_id}/dump) outputting file metadata, class fields, method signatures, line spans, and method-to-method call edges for downstream microservices such as bounded context builders.

---

## Engineering Decisions and Trade-offs

- Tree-sitter AST over Regex: Regular expressions break easily on nested braces, multi-line Java method signatures, comments, and overloaded methods. Tree-sitter builds true concrete syntax trees using compiled language grammars, ensuring deterministic line ranges and parameter-level symbol IDs.
- PageRank over Raw Import Counts: Counting raw incoming imports treats every caller equally. PageRank weights dependencies recursively, so a utility file imported by central controller or service classes ranks higher than a file imported only by test helpers.
- Local MiniLM Embeddings over External Cloud APIs: Encoding code symbols via paid third-party embedding APIs introduces latency, rate limits, and data privacy concerns when scanning repositories. Running all-MiniLM-L6-v2 locally keeps vector generation free, private, and repeatable offline after the initial ~80 MB model download is cached.
- SQLite WAL Mode with Cascade Cleanup: Enabling Write-Ahead Logging (WAL) allows status polling and read queries from the UI or downstream services to run concurrently while background workers write parsed AST records and embeddings. Foreign key constraints with ON DELETE CASCADE keep incremental updates atomic per file.

---

## System Pipeline and Storage Schema

1. Request Ingestion: POST /analyze validates the public GitHub URL, registers a PENDING record in SQLite, and schedules the background worker (or runs synchronously when sync is true).
2. Repository Cloning and Traversal: GitPython performs a shallow clone (depth 1) or pulls updates into repos/, walking source files while skipping dependency and build directories (node_modules, venv, target, dist, build, .git, __pycache__).
3. Hash Cache Check: Each .py, .js, and .java file is hashed in 64 KB chunks using SHA-256. Unchanged files retain their cached symbols and imports; modified or new files are passed to the parser.
4. AST Extraction: Tree-sitter extracts symbols, imports, class fields, method signatures, and Java call edges.
5. Embedding Indexing: Symbols without stored vectors are batch-encoded into 384-dimensional float32 arrays and saved as binary blobs.
6. Persistence: All metadata is stored across six relational SQLite tables (repos, files, symbols, imports, call_edges, embeddings) in repolens.db.
7. Querying and Export: Clients and downstream services consume the indexed data and call graph through JSON REST endpoints.

---

## Getting Started

Prerequisites:
- Python 3.11 or newer
- Git installed and available on your system path
- Optional: Docker and Docker Compose

### Option 1: Local Setup

Clone this repository:

    git clone https://github.com/sahadheep/RepoLens.git
    cd RepoLens

Create and activate a virtual environment (Windows PowerShell):

    python -m venv venv
    .\venv\Scripts\activate

Create and activate a virtual environment (Linux / macOS):

    python -m venv venv
    source venv/bin/activate

Install dependencies:

    pip install -r requirements.txt

Start the API server:

    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

On Windows, you can also run the provided startup script (which configures UTF-8 console encoding for git output):

    .\start.bat

Once started, access:
- API Base URL: http://localhost:8000
- OpenAPI / Swagger Docs: http://localhost:8000/docs

### Option 2: Docker Setup

    docker compose up --build

Docker Compose mounts ./repos and ./repolens.db so cloned repositories and indexed SQLite state persist across container restarts.

---

## REST API Reference

Core endpoints exposed by FastAPI (interactive schemas available at /docs):

- GET /health — Service health check.
- POST /analyze — Queues background repository analysis (returns HTTP 202 Accepted; supports optional "sync": true).
- GET /repos — Lists analyzed repositories with status, progress, file counts, and symbol counts.
- GET /repos/{repo_id}/status — Returns live stage progress (PENDING, CLONING, PARSING, INDEXING, READY, or FAILED).
- GET /repos/{repo_id}/structure — Returns all parsed files, extracted AST symbols, signatures, and imports.
- GET /repos/{repo_id}/important — Returns the top architectural files ranked by PageRank centrality.
- GET /repos/{repo_id}/graph — Returns node and directed edge payloads for the file dependency graph.
- POST /repos/{repo_id}/search — Performs cosine-similarity semantic search over code symbols.
- GET /repos/{repo_id}/dump — Exports the full structural model and method-level call_graph edge list.

### Example 1: Trigger Analysis

Endpoint: POST /analyze

Request body:

    {
      "url": "https://github.com/pallets/flask"
    }

Response (HTTP 202 Accepted):

    {
      "repo_id": 1,
      "url": "https://github.com/pallets/flask",
      "status": "PENDING",
      "files_processed": 0,
      "message": "Analysis started in background. Monitor GET /repos/{repo_id}/status for live progress."
    }

### Example 2: Poll Progress

Endpoint: GET /repos/1/status

Response (HTTP 200 OK):

    {
      "repo_id": 1,
      "url": "https://github.com/pallets/flask",
      "status": "PARSING",
      "progress": 65,
      "files_processed": 42,
      "error_message": null,
      "message": "Current status: PARSING (65%)"
    }

### Example 3: Top Architectural Modules

Endpoint: GET /repos/1/important

Response (HTTP 200 OK):

    {
      "repo_id": 1,
      "files": [
        { "path": "src/flask/app.py", "score": 0.042189, "rank": 1 },
        { "path": "src/flask/helpers.py", "score": 0.038412, "rank": 2 }
      ]
    }

### Example 4: Semantic Search

Endpoint: POST /repos/1/search

Request body:

    {
      "query": "where are route endpoints and URL rules registered?",
      "top_k": 3
    }

Response (HTTP 200 OK):

    {
      "repo_id": 1,
      "query": "where are route endpoints and URL rules registered?",
      "results": [
        {
          "file_path": "src/flask/app.py",
          "symbol_name": "add_url_rule",
          "kind": "function",
          "start_line": 402,
          "end_line": 460,
          "score": 0.8124,
          "snippet": "def add_url_rule(self, rule, endpoint=None, view_func=None..."
        }
      ]
    }

### Example 5: Export Call Graph JSON

Endpoint: GET /repos/1/dump

Response (HTTP 200 OK):

    {
      "repo_id": 1,
      "repo_root": "repos/my-org__order-service",
      "files": [
        {
          "path": "src/main/java/com/example/OrderService.java",
          "language": "java",
          "symbols": [
            {
              "id": "com.example.OrderService#processOrder(Long)",
              "kind": "method",
              "name": "processOrder",
              "enclosing_class": "com.example.OrderService",
              "signature": "public Order processOrder(Long orderId)",
              "start_line": 40,
              "end_line": 62,
              "fields": ["private final OrderRepository orderRepo;"],
              "calls": ["com.example.OrderRepository#findById"]
            }
          ],
          "imports": ["com.example.OrderRepository"]
        }
      ],
      "call_graph": [
        {
          "caller": "com.example.OrderController#checkout",
          "callee": "com.example.OrderService#processOrder"
        }
      ]
    }

---

## Project Structure

    RepoLens/
    ├── app/
    │   ├── main.py          FastAPI routes, REST endpoints, error handling
    │   ├── analyzer.py      Background task coordinator and incremental hash pipeline
    │   ├── parser.py        Polyglot Tree-sitter AST visitors (Java, Python, JavaScript)
    │   ├── graph.py         NetworkX dependency graph builder and PageRank scoring
    │   ├── embedder.py      Local Sentence-Transformers encoder and NumPy similarity search
    │   ├── database.py      SQLite WAL schema, column migrations, connection factory
    │   ├── models.py        Pydantic request and response schemas
    │   └── utils.py         Git shallow clone/pull, source walking, SHA-256 hashing
    ├── tests/
    │   ├── test_parser.py   Java, Python, and JavaScript AST extraction tests
    │   ├── test_graph.py    Graph edge resolution, cycle safety, and PageRank tests
    │   ├── test_embedder.py Vector serialization, cosine math, and model inference tests
    │   ├── test_rerun.py    SHA-256 determinism, skip directories, and incremental logic
    │   ├── test_errors.py   URL validation, empty directories, and binary hash edge cases
    │   └── test_status.py   Status lookup, progress polling, and active-job guard tests
    ├── Dockerfile
    ├── docker-compose.yml
    ├── pytest.ini
    ├── requirements.txt
    ├── start.bat
    └── README.md

---

## Running Tests

Run the automated test suite covering AST parsing, PageRank graph ranking, vector embeddings, SHA-256 caching, and input validation:

    pytest tests/ -v

Note: The semantic model integration tests in tests/test_embedder.py load all-MiniLM-L6-v2 (~80 MB download on first run, cached locally afterward).
