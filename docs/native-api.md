# mrag Native REST API — `native-api`

This document covers the **Native REST API** (`/api/v1/*`) exposed by `mrag serve`.

`mrag serve` starts a data-integration API server. The server supports two surfaces: a **Native API** and a **Dify external knowledge API**. This document covers the Native API. For the Dify API, see [the Dify API document](./dify-api.md).

The Native API is designed for programs that call mrag directly. It covers not only retrieval but also **listing documents and profiles**. Responses carry more detail than the Dify API — internal fields such as `chunk_id`, `document_id`, and the `reranked` flag are returned as-is.

> Note: the Native API is mrag-specific — it does not conform to any vendor API such as OpenAI or Pinecone. The intended usage is to generate a typed client from the OpenAPI spec (`/openapi.json`) that FastAPI auto-generates.

> Prerequisite: run `mrag serve` from inside a project directory (the one with `mrag.yaml`). Documents must already have been processed with `mrag add` → `mrag index`.


## Endpoint reference

| Method | Path | Role |
|---|---|---|
| `POST` | `/api/v1/retrieve` | Run a retrieval query and return matching chunks (`/api/v1/search` is an alias) |
| `GET` | `/api/v1/documents` | List registered documents and their source/index/retrieval states |
| `GET` | `/api/v1/documents/{document_id}` | Get a single document's details (including chunk count) |
| `GET` | `/api/v1/profiles` | List profiles |
| `GET` | `/api/v1/profiles/{profile_name}` | Get a single profile's details |

> Note: the auto-generated OpenAPI docs are available at `http://<host>:<port>/docs` (Swagger UI), `/redoc` (Redoc), and `/openapi.json` (raw JSON). Use them alongside this document.


## `mrag serve` setup

```bash
cd /path/to/my-kb

# (Optional) set the API key
export MRAG_API_KEY="any-long-secret-string"

mrag serve --host 0.0.0.0 --port 8000
```

`mrag serve`'s options (`--profile` / `--no-rerank`, etc.) and the authentication behavior are shared with the Dify API. See the "mrag-side setup" section of [dify-api.md](./dify-api.md) for the details.

> Note: `--profile` does not choose the profile `POST /api/v1/retrieve` searches. When a request omits `profile`, that endpoint uses `default_profile` from `mrag.yaml`, whatever `--profile` says. In the Native API, `--profile` is the default profile of `GET /api/v1/documents` only.


## `POST /api/v1/retrieve` — retrieval

The endpoint that calls mrag's retrieval logic directly. `/api/v1/search` is an alias for the same handler.

### Request

```http
POST /api/v1/retrieve HTTP/1.1
Host: your-mrag-host:8000
Authorization: Bearer <MRAG_API_KEY>
Content-Type: application/json
```

```json
{
  "query": "your query",
  "profile": "default",
  "strategy": "hybrid",
  "top_k": 5
}
```

Field semantics:

- **`query`** — The search query string (required). A missing field returns 422.
- **`profile`** — Profile name. Defaults to `default_profile` in `mrag.yaml`. Specifying a non-existent profile returns 404.
- **`strategy`** — Override the retrieval strategy (`hybrid` / `xhybrid` / `vector` / `keyword` / `parent_child`). Defaults to the profile's `retrieval.strategy`. `xhybrid` needs a `vaporetto` project. If you specify `parent_child`, the index on that profile must have been built with parent-child chunking (child chunks must exist, or the call will not behave as expected).
- **`top_k`** — Number of records to return (between `1` and `100`). Omit it to use the resolved profile's `retrieval.top_k`.

### Response

```json
{
  "query": "your query",
  "profile": "default",
  "strategy": "hybrid",
  "reranked": true,
  "keyword_arm": null,
  "results": [
    {
      "chunk_id": "...",
      "document_id": "...",
      "filename": "manual.md",
      "score": 0.823412,
      "content": "Body of the matched chunk",
      "metadata": {
        "chunk_index": 12,
        "retrieval_score": 0.42
      },
      "reference": {
        "display_name": "manuals/manual.md",
        "source_binding_status": "project_relative",
        "source_path": "manuals/manual.md",
        "original": "data/documents/<document_id>/original.md",
        "extracted_markdown": "data/documents/<document_id>/extracted.md",
        "resource": "mrag://documents/<document_id>/original",
        "revision_id": null,
        "location": { "source_format": "markdown", "source_start": null, "source_end": null }
      }
    }
  ]
}
```

Field semantics:

- **`query`** / **`profile`** / **`strategy`** — The values actually applied on the server (so omitted fields and profile defaults are resolved here).
- **`reranked`** — Whether CrossEncoder reranking was applied.
- **`keyword_arm`** — Under `xhybrid`, how the keyword side read the question: `{"reading": "segments" | "compound_phrases", "hits": <count>}` (→ [retrieval-strategies.md](./retrieval-strategies.md#xhybrid--hybrid-for-questions-written-as-sentences)). `null` under every other strategy. Added in 1.9.0.
- **`results[].chunk_id`** — The chunk's DB primary key. You can pass it directly to [mrag inspect chunk](./inspect.md) for further inspection.
- **`results[].score`** — The retrieval strategy's native score (when reranking is enabled, this is replaced by the CrossEncoder output. **No `[0, 1]` normalization is applied here, unlike the Dify API**).
- **`results[].metadata.retrieval_score`** — Present only when reranking is enabled. The score before reranking (→ [reranking.md](./reranking.md)).
- **`results[].reference`** — Where the result's text came from, in a form a citation can use. `mrag search --json` and the MCP `search` tool return the same object. Every field is always present; a value that does not apply is `null`, and every path is project-relative:
  - `display_name`, `source_binding_status` — the document's name and how its source is bound, exactly as `GET /api/v1/documents` reports them.
  - `source_path` — the source file when it lives in the project; `null` for an external root (the catalog does not record where one is on disk) and for a `legacy_unbound` row.
  - `original`, `extracted_markdown` — the stored original and the Markdown extraction.
  - `resource` — the MCP resource that serves the stored original.
  - `revision_id` — always `null`: a document keeps one extraction.
  - `location.source_format` — which extraction the chunk was cut from (`markdown` or `text`); `source_start` and `source_end` are `null`, because chunks do not record their character range.

The extraction a reference names is the document's current one. After a source
file is updated and before `mrag index` runs again, it may no longer contain the
result's text — `GET /api/v1/documents` reports that document as `stale`
meanwhile. Run `mrag index` before citing it.

Active document exclusions are enforced for every strategy before results are
returned. Because an exclusion retains the source document, the same document
continues to appear in `GET /api/v1/documents` even though retrieval suppresses
all of its chunks. See [document retrieval exclusions](./document-exclusions.md).


## `GET /api/v1/documents` — document list / detail

### List

```http
GET /api/v1/documents?profile=default&all=false&status=stale&status=ready&limit=100&offset=0 HTTP/1.1
Authorization: Bearer <MRAG_API_KEY>
```

Every parameter is optional, and **only these six are accepted** — any other
parameter is refused with `400` rather than ignored:

| Parameter | Meaning |
|---|---|
| `profile` | Profile whose index and exclusion state the rows report. Default: the server's `--profile`. An unknown profile is `404 profile_not_found`. |
| `all` | `true` also lists documents without a complete extraction (`pending`, `error`). Default `false`: only extracted documents. |
| `status` | Repeatable. Keeps rows whose `aggregate_status` is one of the values. |
| `name` | Repeatable. Keeps documents whose `display_name` holds any of the values, compared whatever the letter case or width (`guide` finds `Guide.md` and `ＧＵＩＤＥ.txt`). A row has to pass this and `status` both. An empty value is `400 document_name_filter_empty`. A `legacy_unbound` document (one added before 1.1.0) is listed under its identity, not a file name, so it is not found by name until `mrag documents rebind` gives it a path. This is how to answer "which documents are called …?": a search ranks passages by what they say, not documents by their names. |
| `limit` | Page size, 1–500. Default 100. |
| `offset` | Rows to skip. An offset past the end is an empty page, not an error. |

Response:

```json
{
  "schema_version": 1,
  "status": "ok",
  "profile": "default",
  "filter": {"all": false, "statuses": [], "names": []},
  "total": 1,
  "returned": 1,
  "page": {"limit": 100, "offset": 0, "count": 1, "next_offset": null},
  "documents": [
    {
      "document_id": "abcdef0123456789",
      "display_name": "docs/manual.md",
      "source_identity": "docs/manual.md",
      "source_binding_status": "project_relative",
      "content_hash": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "status": "extracted",
      "aggregate_status": "indexed",
      "source_status": "ready",
      "index_status": "indexed",
      "retrieval_status": "eligible",
      "profile": "default",
      "exclusion_id": null,
      "created_at": "2026-05-22T10:00:00",
      "updated_at": "2026-05-22T10:00:00",
      "ingest_ms": null,
      "id": "abcdef0123456789",
      "filename": "manual.md",
      "file_hash": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "source_type": "md"
    }
  ]
}
```

Envelope:

- **`total`** — documents the visibility rule admits (`all`), before the status filter.
- **`returned`** — documents left after the status filter, across every page. `total` and `returned` tell an empty project from a filter that matched nothing.
- **`page.count`** — rows in this response; **`page.next_offset`** — the offset to ask for next, or `null` on the last page.

Row fields (the row, its statuses and its order are shared with MCP `list_documents`):

- **`status`** — The stored extraction status `pending`, `extracted`, or `error`, as in earlier releases and in the detail response.
- **`aggregate_status`** — One status for the selected profile, the one `status=` filters on: `excluded`, `error`, `pending`, `indexing`, `stale`, `fallback`, `indexed`, or `ready`, the first that applies in that order. `ready` means extracted but not indexed by this profile.
- **`source_status`** — `building`, `ready`, or `error`.
- **`index_status`** — For the selected profile: `not_indexed`, `pending`, `indexing`, `indexed`, `fallback` (some chunks fell back to raw text or have no vector), `stale` (the document or the profile changed since it was indexed), or `error`.
- **`retrieval_status`** / **`exclusion_id`** — `excluded` when an exclusion covers this profile; a rule scoped to the profile is reported over an all-profile one.
- **`content_hash`** — SHA-256 of the extracted original (64 hexadecimal characters, no prefix), or `null` when the document has no complete extraction. **`file_hash`** always carries the stored hash.
- **`source_identity`** — Stable path-derived identity, exactly as stored. A path inside the project is itself; a source outside it is `identities/external/<root-key>/<path>` (`external_root`); a migrated row is `identities/legacy/v1/<document_id>` (`legacy_unbound`). `display_name` omits the external key. A catalog still on identity scheme 1 (created by 1.1.0) lists its stored `external/...` and `legacy/...` values, read as `mrag catalog migrate-identities` will convert them.
- **`ingest_ms`** — Always `null`: mrag does not record ingestion timing. The field is kept so the row's shape stays fixed.
- Rows are sorted by `(source_identity, document_id)`.

**Batch difference example.** A job that re-indexes only what changed can ask
for the documents this profile has not caught up with, page by page:

```bash
offset=0
while :; do
  page=$(curl -s -H "Authorization: Bearer $MRAG_API_KEY" \
    "http://127.0.0.1:8000/api/v1/documents?status=stale&status=ready&limit=500&offset=$offset")
  echo "$page" | jq -r '.documents[] | [.document_id, .aggregate_status, .display_name] | @tsv'
  offset=$(echo "$page" | jq '.page.next_offset')
  [ "$offset" = "null" ] && break
done
```

Earlier releases returned a bare array of every document. 1.2.0 returns this
envelope and lists only extracted documents unless `all=true`.

### Detail

```http
GET /api/v1/documents/{document_id} HTTP/1.1
```

The detail response retains the older extraction-oriented fields (`id`,
`filename`, `file_hash`, `status`, `created_at`) and adds
`extracted_text_path` and `chunk_count`. Its `status` is the stored extraction
status (`pending`, `extracted`, or `error`), the same value the list reports;
use the list endpoint for the derived states and source identity:

```json
{
  "id": "abcdef0123456789",
  "filename": "manual.md",
  "file_hash": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
  "status": "extracted",
  "created_at": "2026-05-22T10:00:00",
  "extracted_text_path": "data/documents/abcdef0123456789/extracted.txt",
  "chunk_count": 42
}
```

> Note: `chunk_count` is the total across all profiles for this document. For a per-profile breakdown, use [`mrag inspect document`](./inspect.md).

Specifying a non-existent `document_id` returns 404.


## `GET /api/v1/profiles` — profile list / detail

### List

```http
GET /api/v1/profiles HTTP/1.1
```

Response:

```json
[
  {
    "name": "default",
    "strategy": "hybrid",
    "embedding_model": "embeddinggemma-2:740m-q8_0",
    "chunking_strategy": "recursive"
  }
]
```

The list contains the profiles the project defines: every `profiles/*.yaml` file that loads, indexed or not — the same list as the MCP `list_profiles` tool. A file that does not load as a profile is left out. Before 1.7.6 the list held only profiles that had been indexed. The values of each entry are read from the profile's YAML file.

### Detail

```http
GET /api/v1/profiles/{profile_name} HTTP/1.1
```

The response is a list entry with the **main chunking and retrieval parameters** added:

```json
{
  "name": "default",
  "strategy": "hybrid",
  "embedding_model": "embeddinggemma-2:740m-q8_0",
  "chunking_strategy": "recursive",
  "chunk_size": 800,
  "overlap": 120,
  "dense_top_k": 20,
  "keyword_top_k": 20,
  "fusion": "rrf"
}
```

> Note: when you need the full profile YAML, use `mrag profiles show <name>`. This endpoint returns an excerpt suitable for agents and dashboards.

Specifying a non-existent `profile_name` returns 404.


## Authentication

The `MRAG_API_KEY` environment variable controls auth the same way as the [Dify API](./dify-api.md) — the mechanism is intentionally simple in the current version. Native API endpoints also require the `Authorization: Bearer <MRAG_API_KEY>` header when the key is set.

> Important: the error format for auth failures is **different from the Dify API**.
> - Dify API (`/retrieval`): `{"error_code": 1001, "error_msg": "..."}`
> - Native API (`/api/v1/*`): `{"detail": "Unauthorized"}`
>
> Both return HTTP `401`, but the response body shape differs — branch on it on the client side.

CORS is open and has no setting: the server allows every origin, method and header (`Access-Control-Allow-Origin: *`). When `MRAG_API_KEY` is set, a browser's preflight (an `OPTIONS` request with `Access-Control-Request-Method`, which carries no `Authorization` header) is answered without a key, and the request it clears still needs one. Before 1.7.6 the preflight was answered `401`.


## Error code reference

| HTTP | Trigger |
|---|---|
| 400 | `GET /api/v1/documents`: unknown query parameter or invalid parameter value (returned as the error envelope below). `POST /api/v1/retrieve`: the retrieval was refused, e.g. `strategy` is none of `hybrid`, `vector`, `keyword`, `parent_child`, or the profile's `keyword.tokenizer` does not match the project's tokenizer (returned as `{"detail": "<reason>"}`) |
| 401 | `Authorization` header missing or mismatched when auth is required (returned as `{"detail": "Unauthorized"}`) |
| 404 | Profile name or document ID does not exist. Returns `{"detail": "Not found"}`; `GET /api/v1/documents` with an unknown `profile` returns the error envelope below |
| 422 | `query` field missing, `top_k` out of range, JSON structure invalid |
| 500 | Unhandled internal error. Returns `{"detail": "Internal server error"}` |
| 503 | Qdrant or other internal resource is unreachable. Returns `{"detail": "<reason>"}` (retryable) |

Native API error responses follow FastAPI's default shape (`{"detail": ...}`), with one exception: the list endpoint `GET /api/v1/documents` returns its errors (400 and 404) in its own envelope:

```json
{
  "schema_version": 1,
  "status": "error",
  "error": {
    "code": "documents_query_unknown_parameter",
    "kind": "validation",
    "message": "this endpoint does not accept that query parameter",
    "retryable": false
  }
}
```

`error.code` is one of `documents_query_unknown_parameter`, `documents_query_invalid`, `document_status_unknown`, `documents_page_invalid` (all 400, `kind: "validation"`), or `profile_not_found` (404, `kind: "config"`). `retryable` is always `false`.


## OpenAPI documentation

While `mrag serve` is running, the following URLs are accessible from a browser:

| URL | Content |
|---|---|
| `http://<host>:<port>/docs` | Swagger UI |
| `http://<host>:<port>/redoc` | Redoc |
| `http://<host>:<port>/openapi.json` | Raw OpenAPI spec JSON |

These are **exempt from authentication** even when `MRAG_API_KEY` is set (the intent is local API inspection). Nothing else is: `/` has no route, and with a key set `GET /` answers `401` (before 1.7.6 it was exempt and answered `404`). To check that the server is up without a key, request one of the three URLs above. For production deployments, consider restricting access at a reverse proxy.


## Tips

- **Use the `reranked` flag for branching** — In CI, the simplest way to verify "the rerank-enabled profile is actually reranking" is to assert `reranked: true` on the retrieval response.
- **Do not compare raw `score` values across strategies** — The scales differ: `0.8` under `hybrid` does not mean the same thing as `0.8` under `keyword`. Use rank ordering for cross-query comparisons, or normalize on the client side if you need absolute values.
- **Request-time strategy override** — When you want to switch strategies without swapping profiles (e.g. compare `hybrid` and `vector` against the same index), the `strategy` field in the request is the easy lever.
- **If you only need agent-shaped JSON, the CLI works too** — `mrag search "your query" --json` returns equivalent output (including `retrieval_score`) without a running server. Consider it if you cannot justify keeping the server resident.
- **If you need Dify-style `[0, 1]` normalization**, use the Dify endpoint or implement it client-side (→ the "Score normalization" section of [dify-api.md](./dify-api.md)).
