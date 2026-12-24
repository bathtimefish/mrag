# Retrieval strategies

This document covers the five retrieval strategies implemented in mrag.

A retrieval strategy is the setting that decides *how* searches are performed against the indexed chunks. Depending on the kind of document and the shape of queries (natural-language sentences vs. keyword lists, presence of orthographic variation, and so on), mrag lets you apply different retrieval strategies suited to the nature of each knowledge base.

In mrag, the strategy is selected via the `retrieval.strategy` field in `profiles/<profile-name>.yaml`.


## The five strategies

| Strategy | Description | Requires |
|----------|-------------|----------|
| `keyword` | Lexical full-text search via SQLite FTS5 BM25 | SQLite only |
| `vector` | Vector similarity search via Qdrant cosine similarity | Qdrant + Embedding Model |
| `hybrid` | Fuses the results of `keyword` and `vector` (default) | Qdrant + Embedding Model |
| `xhybrid` | `hybrid` whose keyword side reads a long question a second time when its words joined with AND find nothing | Qdrant + Embedding Model; the `vaporetto` tokenizer |
| `parent_child` | Small-to-Big approach — search at the child level and return parent chunks | Qdrant + Embedding Model; must be paired with `chunking.strategy: parent_child` |

Quick selection guide:

- **You want to surface specific terms or jargon that match the query exactly** → `keyword`
- **You want robustness against orthographic variation and paraphrasing, or want to use natural-language queries** → `vector`
- **You want both strengths — also the right place to start when unsure** → `hybrid`
- **Questions arrive as whole Japanese sentences, and `hybrid` often answers from vectors alone** → `xhybrid`
- **You want hits in long documents to come back with broad surrounding context** → `parent_child`

> When you choose `parent_child`, `chunking.strategy` must also be set to `parent_child` (configuring only one of them triggers a profile validation error).


## `keyword` — BM25 keyword search

Lexical full-text search using SQLite FTS5's BM25 scoring. It needs neither Qdrant nor an embedding model, so it runs lightly.

```yaml
retrieval:
  strategy: keyword
  top_k: 8                 # final number of results to return
```

How it works:

1. NFKC-normalize the query text (the same normalization applied at index time)
2. Execute a `MATCH` query through the FTS5 tokenizer (vaporetto or trigram)
3. Return up to `top_k` results in descending order of BM25 score

Strengths and weaknesses:

- **Strong at**: lookups against vocabulary with fixed spelling — proper nouns, part numbers, command names, and the like
- **Weak at**: paraphrases and synonyms (e.g. "memory" vs. "RAM"). If the literal token does not appear in the chunk, it cannot be hit.

> With the vaporetto tokenizer, the query is segmented by the same tokenizer that indexed the chunks, Japanese function words (particles such as `の` and `は`, auxiliaries such as `です`, interrogatives such as `何`) are dropped, and every remaining segment must appear in the chunk (AND). `温度センサの基本仕様は何ですか` therefore searches for `温度`, `センサ`, `基本`, `仕様` and needs no whitespace; a question made only of function words returns zero hits. Before 1.5.0 such a run of text was one phrase, and a natural-language question matched almost nothing. With the trigram and porter tokenizers each whitespace-delimited run is still one phrase.


## `vector` — semantic search via embedding vectors

Searches Qdrant by cosine similarity between embedding vectors computed by the embedding model.

```yaml
retrieval:
  strategy: vector
  top_k: 8
```

How it works:

1. Vectorize the query text (with the same model used at index time, behind `embedding.query_prefix` when the profile sets one)
2. Query Qdrant by cosine similarity and retrieve the top `top_k` matches
3. Look up each hit's chunk body from SQLite by `chunk_id` and return the results

Strengths and weaknesses:

- **Strong at**: orthographic variation, synonyms, and paraphrasing. Natural-language queries still pick up semantically close chunks.
- **Weak at**: searches where you want a literal string match — proper nouns, part numbers, and so on. Candidates that are semantically near but actually refer to a different entity tend to slip in.

> Vector search does **not** NFKC-normalize the query side. Multilingual models such as bge-m3 are largely insensitive to halfwidth/fullwidth differences and variant glyphs, but queries containing truly unusual characters can still drift slightly in the embedding space.

### Task prefixes

Some embedding models were trained to read each input behind a task prefix and lose accuracy without it. EmbeddingGemma 2, the model `mrag init` writes, expects `task: search result | query: ` before a search query; measured without it, it ranked below `bge-m3` on both corpora tried. Two profile settings carry such prefixes:

```yaml
embedding:
  model: embeddinggemma-2:740m-q8_0
  query_prefix: "task: search result | query: "   # written by mrag init
  # document_prefix: "title: {title} | text: "      # unset in new projects
```

- **`query_prefix`** is put before the query when it is embedded — by `vector`, by the vector half of `hybrid` and `parent_child`, and by `mrag eval`. The keyword half still searches the query as written. No stored vector depends on it, so it is not part of the index identity: changing it rebuilds nothing.
- **`document_prefix`** is put before every chunk when it is embedded, ahead of any contextual-augmentation context. `{title}` in it becomes the document's file name without its extension (`none` when there is none), the model card's `title: {title} | text: ` form. Once set, it is part of the index identity, so setting or changing it rebuilds the index; renaming a file with `mrag documents sync` rebuilds that document at the next `mrag index`, so its title follows. New projects leave it unset: in our measurements the titled form helped on one corpus and hurt on human-judged questions.

Both are optional. Unset, a text is embedded exactly as written — what every profile written before mrag 1.6.0 does, and what `bge-m3`, which takes no prefix, needs. Stored chunk variants, the FTS5 index and search results never contain either prefix. A prefix is 1 to 256 characters; `{title}` may appear at most once, and only in `document_prefix`.


## `hybrid` — fusion of keyword + vector (default)

Runs `keyword` and `vector` independently and **fuses** their results into a single ranking. For most knowledge bases, this is the strategy to start with.

```yaml
retrieval:
  strategy: hybrid
  fusion: rrf              # rrf | weighted
  top_k: 8                 # final result count after fusion
  dense_top_k: 20          # candidate count at the vector stage
  keyword_top_k: 20        # candidate count at the keyword stage
```

How it works:

1. Retrieve `dense_top_k` candidates with `vector_search()`
2. Retrieve `keyword_top_k` candidates with `keyword_search()`
3. Combine the results using the configured fusion method
4. Return the top `top_k` results after fusion

### Fusion method — `rrf` (default)

**Reciprocal Rank Fusion**. A simple, robust method that uses only rank (not raw score). It sums the reciprocals of each item's rank across the lists, which makes it well-suited to combining retrieval methods with different score scales.

- No weight tuning required (rank-based, so the absolute score values don't matter)
- Less prone to surprises than `weighted` in most cases — when in doubt, pick this

> RRF compresses scores into a structurally small range (the maximum is around 0.03). Small numbers under `Score stats` are by design and have no bearing on retrieval quality.

### Fusion method — `weighted`

Normalizes the `vector` and `keyword` scores into [0, 1] each, then sums them with weights. Use this when you want to express a bias such as "weight `vector` more" or "make `keyword` count more".

```yaml
retrieval:
  strategy: hybrid
  fusion: weighted
  weights: [0.3, 0.7]      # in order [vector, keyword]. Any positive sum is treated as a relative ratio
  top_k: 8
  dense_top_k: 20
  keyword_top_k: 20
```

- `weights` must have exactly two elements in the order `[vector, keyword]`
- A negative or non-finite weight (`.nan`, `.inf`), or a sum of zero, is a validation error
- `weights` is a retrieval-time parameter, so changing it does not require re-indexing

### Equal fused scores

Both methods produce exact ties as a matter of course: the `vector` list's top
hit and the `keyword` list's top hit, when neither appears in the other list,
score exactly the same. Since 1.7.0 such a tie goes first to the result whose
document **both lists returned** (any chunk of it), and only then to the result
the `vector` list, then the `keyword` list, ranked first. Before 1.7.0 only the
second rule applied, so every such tie went to the `vector` side. Ties never
depend on IDs, so the same files rank the same way in every project.


## `xhybrid` — `hybrid` for questions written as sentences

`hybrid`'s keyword side joins every content word of the question with AND. A short query finds its chunk that way. A question written as a sentence — `貸出期間の延長は何回まで認められていますか` — asks one chunk to hold every one of its words, and usually none does: the keyword side returns nothing, and the search runs on vectors alone.

`xhybrid` searches such a question a second time. Needs a project whose tokenizer is `vaporetto`; on `trigram` or `porter` it is refused (`needs the vaporetto tokenizer`).

```yaml
retrieval:
  strategy: xhybrid
```

How it works:

1. The keyword side searches as `hybrid` does. **If that finds anything, the search is `hybrid`'s, result for result.**
2. If it finds nothing, the question is read as its **compounds**: each run of kanji, katakana and Latin letters (`貸出期間`, `延長`), searched as a phrase, joined with OR. Particles, interrogatives, digits and symbols end a run, and so does a space the question was typed with.
3. In a search that does not rerank, that second reading is fetched 50 deep (or `keyword_top_k`, if larger) and reordered by how much of the question each chunk holds — every compound and every other content word, weighted by how rare it is in this knowledge base and profile, plus the share of the compounds the chunk's text holds letter for letter. A chunk is scored under its document's name (the filename without its extension), so a word of the question that stands in the name and not in the chunk still counts. The best `keyword_top_k` go on. A search that reranks skips this: the reranker orders the shortlist itself.
4. The vector side, the fusion and `top_k` are `hybrid`'s.

Switching between `hybrid` and `xhybrid` needs no re-indexing. The response says which reading answered:

```json
"keyword_arm": { "reading": "compound_phrases", "hits": 20 }
```

`reading` is `segments` (step 1 found something) or `compound_phrases` (step 2 ran), and `hits` is how many chunks the keyword side gave the fusion. `mrag search --json` and the MCP `search` tool carry `keyword_arm` only under `xhybrid`; `POST /api/v1/retrieve` carries it as `null` under the other strategies. `mrag search` without `--json` prints one line.

Measured against `hybrid`, without reranking:

| Questions | Answer first | Answer in the top results | Ranked higher / lower than under `hybrid` |
|---|---|---|---|
| 420 over three corpora, by the passage that answers, top 10 | 155 → 233 | 338 → 389 | 190 / 34 |
| 150 over a fourth corpus, by the document that answers, top 8 | 78 → 84 | 121 → 126 | 28 / 16 |

In all but 18 of the 570 the first reading found nothing and the second ran. In the fourth corpus the 50 questions that name a document and nothing else got worse (3 higher, 9 lower) and the 100 that ask about content got better (25 higher, 7 lower). The median search took 0.11 s where `hybrid` took 0.07 s (three corpora, one process). Measure on your own questions before changing a profile: `mrag eval "<question>" --strategy xhybrid` beside `--strategy hybrid`.

What it does not do:

- A compound matches only where the index cut the text into the same pieces. vaporetto cuts a word by its neighbours, so the same letters inside a longer word can be cut differently and missed.
- A word written in hiragana alone is not a compound, and an English question becomes one phrase per word, function words included — the second reading is made for Japanese.
- The two readings search the chunks' text. A document's filename is used only to reorder what the second reading found (since 1.9.1): a document whose chunks hold none of the question's words is not found by its name.


## `parent_child` — score on the child, return the parent

A Small-to-Big strategy that scores hits precisely against small child chunks while returning the larger parent chunk — which carries the surrounding context — for display. **Always pair it with `chunking.strategy: parent_child`**.

```yaml
chunking:
  strategy: parent_child
  parent:
    strategy: fixed_size
    max_chars: 3000
  child:
    strategy: recursive
    chunk_size: 600
    overlap: 100

retrieval:
  strategy: parent_child
  top_k: 8
  dense_top_k: 60          # leave headroom — multiple children collapse into one parent
  keyword_top_k: 60
```

How it works:

1. The retrieval phase internally runs `hybrid_search()`, scoring against the child chunks
2. For each hit child chunk, look up its `parent_chunk_id` and substitute the body of the parent chunk it belongs to
3. When multiple children under the same parent are hit, deduplicate down to a single entry (the highest-scoring child's hit is kept as the representative)
4. Return the top `top_k` parent chunks

Strengths and weaknesses:

- **Strong at**: long documents where you want "precise queries to land on the right spot, but the returned context to be wide"
- **Weak at**: short documents or setups with small parent chunks — the structural benefit of `parent_child` fades

> Important: `dense_top_k` / `keyword_top_k` are the candidate counts at the child-chunk stage. Because parents are deduplicated during aggregation, they need to be set comfortably larger than the final `top_k` (a rule of thumb is `top_k × 3` or more), or the result count will not reach `top_k`. Larger values stop adding parents past a point: the fused child list is cut to its top `top_k × 3` (`rerank.top_n × 3` when reranking runs) before parents are resolved. A `dense_top_k` or `keyword_top_k` below `top_k` is a profile validation error, for every strategy that uses that stage.

> Note: combining a `parent_child` profile with `rerank.enabled: true` truncates the ~3000-character parent chunk down to 512 tokens at the reranker, which degrades the reliability of rerank scores. Keep this in mind when using `parent_child`.

> For the chunking-side details of `parent_child`, see [chunking-strategies.md](./chunking-strategies.md#parent_child--precise-retrieval-with-rich-context).


## Defaults reference

Values used when a setting is omitted.

| Field | Default | Meaning |
|-------|---------|---------|
| `retrieval.top_k` | `8` | Final number of results to return |
| `retrieval.dense_top_k` | `20` | Candidate count at the vector stage for `hybrid` / `xhybrid` / `parent_child` |
| `retrieval.keyword_top_k` | `20` | Candidate count at the keyword stage for `hybrid` / `xhybrid` / `parent_child` |
| `retrieval.fusion` | `rrf` | Fusion method for `hybrid` and `xhybrid` |
| `retrieval.weights` | `null` (uniform) | Weights when `fusion: weighted` |


## Switching strategies from the CLI

Without editing the profile, you can switch the strategy and the result count via options on the search command.

```bash
# Switch strategy
mrag search "your query" --strategy keyword
mrag search "your query" --strategy vector
mrag search "your query" --strategy hybrid
mrag search "your query" --strategy xhybrid

# Limit the result count
mrag search "your query" --top-k 3

# Disable reranking
mrag search "your query" --no-rerank
```

This lets you experiment with a different strategy on the spot — no profile edit, no re-indexing required. Since 1.7.6 a strategy that is none of `hybrid`, `xhybrid`, `vector`, `keyword`, `parent_child` — in `--strategy`, in a request's `strategy` field or in the profile's `retrieval.strategy` — is an error: `mrag search` and `mrag eval` exit 1 with `unknown retrieval strategy`, and `POST /api/v1/retrieve` answers 400.

Omitting `--top-k` uses the profile's `retrieval.top_k`, so a profile change takes effect without repeating the option on every search.


## Document-level exclusions

Active `mrag exclusions` policies apply independently of retrieval strategy.
Keyword, vector, hybrid, and parent-child search all suppress the excluded
document across CLI, HTTP API, and MCP callers. Index and reindex also skip it,
so changing strategy cannot bypass or reverse the policy. See [document
retrieval exclusions](./document-exclusions.md) for cleanup and restoration.
