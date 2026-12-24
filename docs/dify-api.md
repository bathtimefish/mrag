# Dify External Knowledge API endpoint — `dify-api`

This document covers the **Dify External Knowledge API compatible endpoint** exposed by mrag.

`mrag serve` starts a data-integration API server. The server supports two surfaces: a **Native API** and a **Dify external knowledge API**. This document covers the Dify API. For the Native API, see [the Native API document](./native-api.md).

Once you register the **endpoint URL and API key** in Dify's external-knowledge settings, your Dify chat flows and RAG nodes can search the mrag knowledge base directly.

> Prerequisite: run `mrag serve` from inside a project directory (the one with `mrag.yaml`). Documents must already have been processed with `mrag add` → `mrag index`.


## Endpoint

mrag exposes the following Dify-compatible endpoint:

| Method | Path | Role |
|---|---|---|
| `POST` | `/retrieval` | Receives a retrieval request from Dify and returns matching chunks |

> Note: `/retrieval` is mounted on the **root path**. The mrag Native REST API lives under `/api/v1/*`, but this single endpoint sits at the root to comply with the Dify spec.


## mrag-side setup

```bash
# 1. Move into the project directory
cd /path/to/my-kb

# 2. (Optional) set the API key via an environment variable
export MRAG_API_KEY="any-long-secret-string"

# 3. Start the server
mrag serve --host 0.0.0.0 --port 8000
```

- **`--host`** — Bind to an address reachable from Dify. For a local Dify instance, `127.0.0.1` is fine.
- **`--port`** — Defaults to `8000`.
- **`--profile`** — Profile `/retrieval` searches with (also the default profile of the Native API's `GET /api/v1/documents`). Defaults to `default_profile` in `mrag.yaml`. The Native API's `POST /api/v1/retrieve` does not use it: a request without `profile` uses `default_profile`.
- **`--no-rerank`** — Disables reranking for this server session even if the profile has `rerank.enabled: true` (useful when latency matters).

The startup banner prints `Knowledge ID: <id>`. If a Dify request comes in with a `knowledge_id` that doesn't match this value, the response is 404 (see below).


## Request format

```http
POST /retrieval HTTP/1.1
Host: your-mrag-host:8000
Authorization: Bearer <MRAG_API_KEY>
Content-Type: application/json
```

```json
{
  "knowledge_id": "kb_device",
  "query": "your query",
  "retrieval_setting": {
    "top_k": 5,
    "score_threshold": 0.3
  },
  "metadata_condition": null
}
```

Field semantics:

- **`knowledge_id`** — Must match `knowledge_base.id` in `mrag.yaml` (i.e. the project's knowledge ID). A mismatch returns 404 + `error_code: 2001`.
- **`query`** — The search query string. A missing field returns 422. An empty string is accepted at the schema layer, but tends to yield empty results in practice — filter it on the caller side.
- **`retrieval_setting.top_k`** — Maximum number of records to return (between `1` and `100`).
- **`retrieval_setting.score_threshold`** — Lower bound on the normalized score (between `0.0` and `1.0`). **Records below this value are filtered out**.
- **`metadata_condition`** — Optional `and`/`or` group of conditions. Filterable metadata fields are `document_id`, `source`, `chunk_id`, and `heading_path`. Supported string operators are `contains`, `not contains`, `start with`, `end with`, `is`, `is not`, `empty`, and `not empty`. A field name may be a string or a list of names. A list asks about a value that may be recorded under any of them: `contains`, `start with`, `end with`, `is`, and `not empty` hold when any listed field satisfies them, and their negations `not contains`, `is not`, and `empty` hold only when every listed field does, so `is not` over `document_id` and `source` excludes a record holding the value in either. Dify itself sends one name per condition. Unsupported conditions return HTTP 400 with `error_code: 4001`. With a filter, mrag fetches up to four times `top_k` before filtering, then returns at most `top_k` matches.


## Response format

```json
{
  "records": [
    {
      "content": "Body of the matched chunk",
      "score": 0.823412,
      "title": "manual.md",
      "metadata": {
        "chunk_id": "...",
        "document_id": "...",
        "source": "manual.md",
        "heading_path": "Chapter > Section"
      }
    }
  ]
}
```

Field semantics:

- **`content`** — Chunk body (for a `parent_child` profile, the **parent chunk's** body)
- **`score`** — Score normalized into the `[0.0, 1.0]` range (see below)
- **`title`** — Filename of the document the chunk belongs to. Falls back to the first 8 characters of `document_id` if the filename cannot be resolved
- **`metadata`** — The four stable, filterable fields above. `heading_path` is a ` > `-joined string.

Active document exclusions are enforced before this response is built, for
every retrieval strategy. See [document retrieval
exclusions](./document-exclusions.md).


## Score normalization

Different retrieval strategies produce scores with different characteristics, so the Dify endpoint maps them all into `[0.0, 1.0]`:

| Retrieval strategy | Raw score | Normalization |
|---|---|---|
| `keyword` | BM25 | Compressed into `(0, 1)` via `score / (1 + score)` |
| `vector` | Cosine similarity (`[0, 1]`) | Pass-through, clamped to `[0, 1]` |
| `hybrid` | RRF fusion score (`[0, 1]`) | Pass-through, clamped to `[0, 1]` |
| `xhybrid` | The same fusion score as `hybrid` | Pass-through, clamped to `[0, 1]` |
| `parent_child` | Hybrid + parent-resolution score | Pass-through, clamped to `[0, 1]` |

> Important: `retrieval_setting.score_threshold` is checked against this **normalized value**. For example, a BM25 score of `5.0` under the `keyword` strategy compresses to roughly `0.83`, so the raw and normalized scales are different. Tune the threshold against a live server.
>
> The comparison uses the score exactly as the record carries it — rounded to six decimal places — so a record whose `score` reads the same as the threshold is kept, and one that reads lower is dropped (since 1.5.3; before, a record showing `0.5` could be dropped by a threshold of `0.5`).

> Note: when a profile has `rerank.enabled: true`, `score` is replaced by the CrossEncoder output. For a reranker model with a single output, which is what rerankers are, sentence-transformers turns that output into a probability in `[0, 1]` with a sigmoid, so the Dify endpoint passes it through — clamped to `[0, 1]`, whatever the strategy — and the table above does not apply to it. Before 1.5.4 the `keyword` strategy compressed it again with `score/(1+score)`, which put every reranked record below `0.5` (→ [reranking.md](./reranking.md)). Since 1.8.0 the model also reads the document's name and heading path, which changed these scores: review a `score_threshold` tuned with reranking on, as [reranking](./reranking.md) describes.


## Authentication

Authentication is configured via the `MRAG_API_KEY` environment variable. The mechanism is intentionally simple in the current version.

| Setting | Behavior |
|---|---|
| Not set | All requests are accepted without auth (suitable for local development) |
| Set | An `Authorization: Bearer <MRAG_API_KEY>` header is required |

Auth failures return Dify-compatible error codes:

| Situation | HTTP | error_code | error_msg |
|---|---|---|---|
| `Authorization` header missing or malformed | 401 | `1001` | `Invalid Authorization header format.` |
| Bearer token mismatch | 401 | `1002` | `Authorization failed. Please check your API key.` |

> Note: the three paths `/docs`, `/openapi.json`, and `/redoc` (the OpenAPI docs) are exempt from auth. `/` has no route and, since 1.7.6, is not exempt: with a key set `GET /` answers `401`.

> Note: CORS is open and has no setting: the server allows every origin, method and header (`Access-Control-Allow-Origin: *`). When `MRAG_API_KEY` is set, a browser's preflight (an `OPTIONS` request with `Access-Control-Request-Method`, which carries no `Authorization` header) is answered without a key, and the request it clears still needs one. Before 1.7.6 the preflight was answered `401`.


## Error code reference

| HTTP | error_code | Trigger |
|---|---|---|
| 401 | 1001 | `Authorization` header missing or malformed |
| 401 | 1002 | Bearer token mismatch |
| 404 | 2001 | `knowledge_id` does not match the value in `mrag.yaml` |
| 400 | 4001 | Unsupported `metadata_condition` field, operator, or structure |
| 422 | — | `knowledge_id`, `query`, `retrieval_setting` or `retrieval_setting.top_k` missing; `top_k` or `score_threshold` out of range; JSON structure invalid |
| 500 | — | Internal server exceptions, e.g. Qdrant unreachable |

Errors with `error_code: 1001 / 1002 / 2001 / 4001` are returned in the `{"error_code": ..., "error_msg": ...}` shape. `422` / `500` use FastAPI's default shape (`{"detail": ...}`).


## Setting up the Dify side

These are the key steps for registering mrag as an **External Knowledge** source in Dify (see the official Dify documentation for the UI details):

1. From the "Knowledge" section in Dify Studio, choose "Add External Knowledge"
2. Enter `http(s)://<mrag-host>:<port>/retrieval` as the **endpoint URL**
3. Enter the same value as `MRAG_API_KEY` for the **API key** (leave empty if `MRAG_API_KEY` is not set on the mrag side)
4. Enter `knowledge_base.id` from `mrag.yaml` as the **Knowledge ID** (this value is printed as `Knowledge ID: <id>` in the `mrag serve` startup banner)

Once the connection test passes, you can reference this knowledge from Dify's chat flow via a Knowledge Retrieval node.


## Tips

- **Picking `score_threshold`** — Start at `0.0` and walk it up in 0.05 increments while watching the Dify-side retrieval results. Raw BM25 varies widely under the `keyword` strategy, so the reasonable threshold range is dataset-dependent.
- **Common words under `keyword` score near zero** — SQLite's BM25 gives a word that appears in half of the indexed chunks or more the smallest weight it allows, so a search for such a word returns records scored about `0.000001`, and any threshold above `0` drops all of them. The order of the records is still meaningful (it follows how often the word appears in each chunk); only the scale is lost. This happens in small knowledge bases, or ones about a single subject, where an ordinary content word can be in half of the chunks; keep the threshold at `0.0` there, or use `hybrid`, whose scores do not depend on BM25's scale.
- **Debug with curl** — Hitting the endpoint directly with `curl -X POST http://localhost:8000/retrieval -H 'Authorization: Bearer ...' -H 'Content-Type: application/json' -d '{...}'` helps separate Dify Studio misconfiguration from mrag-side issues.
- **Latency in production** — With reranking enabled, CrossEncoder inference adds noticeable cost. Consider lowering `rerank.top_n`, or starting the server with `--no-rerank`, while keeping Dify's request timeout in mind.
