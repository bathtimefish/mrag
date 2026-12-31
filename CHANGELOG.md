English / [日本語](CHANGELOG-ja.md)

# Changelog

All notable changes to mrag are documented here. Entries before 0.24.0 were not
kept; the repository history is the record for those releases.

---

## 1.11.1 — 2026-12-31

These concern `qdrant.mode: server`. The default local mode keeps no graph and
sends no requests, so nothing changes there.

### Fixed

- **A vector search on a Qdrant server reaches chunks no search could return.**
  Collections were created with Qdrant's default HNSW graph (`m` 16,
  `ef_construct` 100). A point keeps a bounded list of links, so in a larger
  collection some points ended with no link leading to them; a wider search
  beam did not help, only an exact search found them. `mrag reindex` made it
  worse: in our measurements up to 5 % of a collection's points were out of
  reach after one, and as many queries lost their best match. Collections now
  use `m` 32 and `ef_construct` 400, with which at most a few points were. A
  search took about 1 ms longer.

  **An existing collection is updated by the next `mrag index`,** also when
  there is nothing to index; run it once per profile. Qdrant rebuilds the graph
  in the background from the vectors it holds, and nothing is embedded again.
  A denser setting someone chose is kept. If the server cannot be reached, an
  index run with nothing to index says so and still succeeds.
- **A document with many chunks can be indexed on a Qdrant server.** All of a
  document's vectors went out in one request, and the server refuses one over
  32 MB: at 768 dimensions a document failed from about 2,000 chunks, at more
  dimensions sooner. They are now sent 256 at a time. The move of a collection
  created before 0.24.0 to its new name is split the same way. A document that
  failed for this reason is picked up by the next `mrag index`.

## 1.11.0 — 2026-12-25

### Added

- **An MCP result names the arguments its tool does not have.** A tool called
  with an argument it does not have dropped it without a word, so
  `list_documents` with `names` written for `name` returned every document with
  nothing to tell that no filter was applied. The call is still answered
  without such arguments, so a client that adds keys of its own keeps working,
  and the result now lists their names in `ignored_arguments`. The field is
  there only when something was ignored, on every tool, and holds names, never
  values. The server's instructions say what it means.

### Fixed

- **The `mcp` extra asks for a version `mrag mcp` can start with.** It accepted
  any 1.x of the MCP Python SDK, and the server cannot be built with 1.7.0 to
  1.13.1 (`TypeError: issubclass() arg 1 must be a class`), with a version
  before 1.2.0, which has no `FastMCP`, or with one before 1.21.1 beside a
  current pydantic (2.14.4). It now asks for 1.21.1 or later. A new
  installation already took a later version; an environment that held an older
  one is brought up to date when the extra is installed again.

## 1.10.0 — 2026-12-25

### Added

- **The document list keeps documents by name.** `GET /api/v1/documents` takes
  a repeatable `name`, and the MCP `list_documents` tool takes `name` as a
  list. A document is kept when its `display_name` holds any of the texts,
  compared after NFKC and lower-casing, so letter case and width do not matter
  and neither does a name a file system stored decomposed. A row has to pass
  `name` and `status` both; `total` still counts the view before either. An
  empty `name` is refused with `400 document_name_filter_empty`. A
  `legacy_unbound` document (one added before 1.1.0) is listed under its
  identity, not a file name, so it is not found by name until
  `mrag documents rebind` gives it a path. The applied
  names are reported in a new field, `filter.names` (an empty list when none
  was given). "Which documents are called …?" is a question about the catalog
  that a search over passages does not reach; the MCP `search` tool's
  description now points to `list_documents` for it.

## 1.9.1 — 2026-12-24

### Changed

- **`xhybrid` reorders its second reading with the document's name in view.**
  A question that names a document has words that stand in the name and nowhere
  in the chunk, and the reordering scored a chunk by its own text alone, so
  those words counted for nothing. A chunk is now scored under its document's
  name: the filename without its extension, NFKC normalized. The name is
  segmented on its own, is matched without regard to case, and counts when a
  word's rarity is worked out, so a word of many filenames is not taken for a
  rare one. Against 1.9.0, without reranking: of 100 questions over a corpus
  that name a document, the document that answers ranked higher for 19 and
  lower for 2, and was first for 61 instead of 50; of the 50 over the same
  corpus that ask by content alone it ranked lower for 2 and higher for none;
  of 420 over three other corpora the passage that answers ranked higher for 9
  and lower for 8. A search took about 0.01 seconds longer at the median. The
  filename is used only to reorder what the second reading found. Results
  still carry the chunk's own text; `hybrid`, searches that rerank and the
  index do not change.

## 1.9.0 — 2026-12-24

### Added

- **`xhybrid`: `hybrid` for questions written as sentences.** `hybrid`'s keyword
  side joins every content word of a question with AND, so a question written
  as a Japanese sentence usually matches no chunk and the search runs on vectors
  alone. Under `retrieval.strategy: xhybrid` (or `--strategy xhybrid`), a
  question the first reading finds nothing for is searched again as its
  compounds — each run of kanji, katakana and Latin letters, as a phrase, joined
  with OR — and, in a search that does not rerank, what that finds is fetched 50
  deep and reordered by how much of the question each chunk holds. A question
  the first reading answers is searched exactly as `hybrid` searches it.
  Against `hybrid`, without reranking, on 420 questions over three corpora the
  passage that answers ranked higher for 190 and lower for 34, and was first for
  233 instead of 155; on 150 questions over a fourth, the document that answers
  ranked higher for 28 and lower for 16, the questions that name only a document
  getting worse (3 and 9). The median search took 0.11 s instead of 0.07 s.
  It needs a `vaporetto` project and is refused on another tokenizer; switching
  needs no re-indexing. The search result says how the keyword side read the
  question in `keyword_arm` (`mrag search --json`, `POST /api/v1/retrieve`, the
  MCP `search` tool). `hybrid` stays the default, in `mrag init` and where a
  profile names no strategy.
  [Retrieval strategies](docs/retrieval-strategies.md) has the rules and the
  limits.

## 1.8.1 — 2026-12-24

### Fixed

- **A file named with an extension only, such as `.md`, gives the reranker no
  document name.** 1.8.0 passed the whole filename as the name. The name is now
  the part before the last dot everywhere: `a.b.md` is `a.b`,
  `README` is `README`, and `.md` has none.

### Documentation

- The 1.8.0 entry said the time per search does not change. What was measured is
  narrower, and the entry now says so: on one Windows machine the median was
  0.85 s both ways, with the old behaviour run in the same process by swapping
  the call rather than from a 1.7.9 install.
- [Reranking](docs/reranking.md) and the [Dify API](docs/dify-api.md) say what to
  check after 1.8.0 when a `score_threshold` was tuned with reranking on: the
  threshold drops records, so the number of records returned and how often
  nothing is returned can change, not only the order.
- 1.8.0 and 1.8.1 ran the full suite on Windows. On Linux 1.8.1 ran it in a
  container (see the release's pull request); macOS was not run.

## 1.8.0 — 2026-12-23

### Changed

- **The reranker reads the document's name and heading path, not the chunk
  body alone.** With `rerank.enabled: true`, the CrossEncoder scored each
  candidate by its body, which rarely says which document or section it belongs
  to, so a query that names one could lose the right result to the same words
  in another document. Each candidate is now scored as its filename without the
  extension, its heading path when it has one, and its body. On 150 questions
  over a corpus (`hybrid`, `top_n` 30), 37 questions ranked an
  answer document higher than before and 4 lower; first places went from 82 to
  114. Among the 50 that name a document only, reranking used to lower first
  places from 22 to 10 and now raises them to 33; the 50 that ask by content
  alone hardly move (1 up, 3 down). The median time per search was 0.85 s both
  ways on the machine that measured it. This
  applies to `search`, `eval`, `serve` and `mcp`. Scores and the order of
  reranked results change, so review a `score_threshold` tuned with reranking
  on. The `content` of a result, searches without reranking and the index do
  not change, and no re-indexing is needed.

## 1.7.9 — 2026-12-08

### Fixed

- **On Linux and macOS a file named with a backslash no longer replaces
  another document.** Those systems allow `\` in a file or directory name, and
  mrag reads `\` as a path separator on every platform, so `docs/a\b.md` took
  the identity of `docs/a/b.md`: whichever was added second became a new
  revision of the first, and a recursive add reported two files added where
  one document was left. Such a name is now refused with
  `source_identity_not_portable` — a single `mrag add` exits 1, a recursive add
  reports the file as failed and adds the rest, and `mrag documents sync` lists
  it in `scan_issues`. Rename the file to add it. A project that already added
  such a file holds one document for the two paths; nothing in the catalog
  tells which file it came from, so re-add the file under its new name. Windows
  is unaffected: no name there can hold a backslash.

## 1.7.8 — 2026-12-08

### Fixed

- **A negated Dify condition over several fields excludes what it names.**
  A `metadata_condition` whose `name` lists several fields held whenever any
  one of them satisfied the comparison, the negations included, so
  `{"name": ["document_id", "source"], "comparison_operator": "is not",
  "value": "doc-1"}` let through the record whose `document_id` is `doc-1`,
  because its `source` is not. `not contains`, `is not` and `empty` now hold
  only when every listed field satisfies them — the exact complement of
  `contains`, `is` and `not empty`, which still hold when any field does — so
  a condition and its negation split the records between them. A condition
  naming one field, which is what Dify itself sends, reads as before.

## 1.7.7 — 2026-11-28

### Fixed

- **A message is no longer broken by a newline the CLI put in.** Off a
  terminal (a pipe, CI, an agent's subprocess) the console assumed 80 columns
  and wrapped long lines with real newlines, so an error holding a long path,
  such as `Error: <path> does not exist or is not a directory`, reached stdout
  or stderr split in two, and a reader matching the text missed it. Where the
  break fell depended on how long the path was, so one test passed or failed
  with the length of the temporary directory. Every console of the CLI now
  leaves line breaking to the display; tables still lay out to the width.

## 1.7.6 — 2026-11-26

### Fixed

- **`mrag kb-info show` prints the file as it is.** It printed through the
  console's markup, so a flow list such as `tags: [iot, mqtt]` or
  `preferred_profiles: [default]` came out empty and long lines were wrapped;
  the output was no longer the YAML, and piping it to `yq` read the wrong
  values. It now writes the file's text unchanged.
- **`mrag exclusions list` says who wrote each rule.** A rule that
  `mrag documents sync` wrote was listed with `origin: user`, in `--json` and
  in the table: the listing did not read the column. The sync itself read it
  through another query, so what it lifted and what it left alone were right.
  Every read of a rule now carries its origin.
- **A misspelt retrieval strategy is an error.** `--strategy keywrod`, a
  request's `strategy` field or a profile's `retrieval.strategy` that names
  none of `hybrid`, `vector`, `keyword`, `parent_child` ran as a hybrid search
  and was reported under the misspelt name. `mrag search` and `mrag eval` now
  exit 1 with `unknown retrieval strategy`, and `POST /api/v1/retrieve`
  answers 400.
- **`GET /api/v1/profiles` lists the project's profiles.** It listed only the
  profiles the catalog had recorded, so a profile never indexed was missing
  there while the MCP `list_profiles` tool showed it. Both now list every
  `profiles/*.yaml` that loads.
- **A browser can call the API when `MRAG_API_KEY` is set.** The auth check
  answered the CORS preflight `401`, since a preflight carries no
  `Authorization` header, so no cross-origin request could be sent. The
  preflight is now answered without a key; the request it clears still needs
  one.
- `/` is no longer exempt from auth. It has no route, so the exemption only
  produced an unauthenticated `404`; with a key set it now answers `401`. The
  OpenAPI pages (`/docs`, `/openapi.json`, `/redoc`) stay exempt.
- `packaging\build.bat` reads every option. It read only the first, so
  `--with-reranker --onedir` built a lean onefile without a word, and an
  unknown option after the first was never refused.
- `mrag extract` would have raised `TypeError` on an extractor's warning
  instead of printing it. No extractor in a release returns one; warnings now
  go to stderr, and stdout stays the extracted text.
- The `--strategy` help of `mrag search` and `mrag eval` names `parent_child`.

### Documentation

- The README, SETUP, AGENTS and the pages under `docs/` were checked against
  the code and corrected where they had fallen behind: what `mrag init`
  writes, how tables and code blocks larger than `chunk_size` are split, the
  Native API's error shapes and its profile list, the Windows build script,
  what `mrag documents sync` and `rebind` report, and the tutorial's example
  output, among others. Both languages say the same.

## 1.7.5 — 2026-11-12

### Fixed

- **`mrag documents rebind --apply` says what it did, not what it planned.**
  When the new content was the only step — an `update`, which moves no path and
  lifts no exclusion — and that content could not be ingested, the command
  printed "Updated <id> → <file>", reported `status: "partial"`,
  `applied: true` and `new_revision: true`, exited 3 and wrote an audit log,
  although the catalog and the stored original were unchanged. It now reports
  `status: "failed"`, `applied: false` and `new_revision: false`, exits 1 and
  writes no audit log. A run whose first transaction fails does the same, with
  `revoke_exclusions: 0`.
- When the path moved, or the sync's exclusion was lifted, before the content
  failed, the run is still `partial` with exit 3 and an audit log, and
  `new_revision` is now `false`.
- The human output of a failed or partial run is its error alone: no
  "Updated"/"Rebound" headline, and no "Run again with --apply". A partial run
  adds that the steps before the failure were kept.

### Upgrade notes

- A script that read exit 3 after a failed content-only rebind sees exit 1, and
  `new_revision` in an applied report is the step that happened.

## 1.7.4 — 2026-11-11

### Fixed

- **A profile the project does not store gets one answer from every command
  that reads or builds an index.** `--profile` with a name that has no file
  under `profiles/` was answered four ways: `mrag inspect document` printed
  "No profiles have indexed this document." and exited 0, `mrag inspect chunks`
  listed 0 chunks and exited 0, `mrag inspect sections` said the profile had no
  section structure because `preserve_heading_path` was disabled and exited 1,
  and `mrag search`, `mrag index` and `mrag reindex` exited 1 naming the file
  that was not there (`index` after printing "Indexing profile …"). All six now
  refuse it before reading or building anything, with exit 2 and
  `profile_not_found: no profile named '<name>' is stored in the project
  (available: <the stored profiles>)` — the code `mrag documents sync --profile`
  already used.
- `mrag inspect` asks the catalog first: a profile that indexed the document is
  still read after its file is removed, and a stored profile that has indexed
  nothing is answered as before.

### Upgrade notes

- A script that checked for exit 1 after `mrag search`, `mrag index` or
  `mrag reindex` with an unknown `--profile` sees exit 2. The same holds when
  `default_profile` in `mrag.yaml` names a profile with no file.
- `mrag eval`, `mrag serve` and `mrag exclusions` are unchanged.

## 1.7.3 — 2026-11-11

### Fixed

- **`mrag add . --recursive` and `mrag documents sync .` at the project root no
  longer pick up the project's own files.** The walk skipped `data/` and
  `identities/` and nothing else. In a freshly initialized project,
  `mrag add . --recursive` counted `mrag.yaml`, `kb_information.yaml`, `mrag.db`
  and `profiles/default.yaml` as failed sources (`unsupported_source`) and
  exited 3, and ingested `profiles/context_prompt.txt` as a document; after
  indexing, the files under `qdrant/`, `logs/` and `cache/` joined them. The
  walk now passes by, silently, everything the project keeps for itself at its
  root: `mrag.yaml`, `kb_information.yaml`, `mrag.db` (and the `mrag.db-*`
  files beside it) and the directories `data/`, `identities/`, `profiles/`,
  `qdrant/`, `logs/` and `cache/`. The names are the project's own only at its
  root — `docs/profiles/` is an ordinary directory.
- Naming one of those directories as the root is refused: `mrag add profiles
  --recursive` fails, and `mrag documents sync profiles` exits 2 with the new
  code `sync_directory_is_project_internal` (`data/` and `identities/` keep
  `sync_directory_is_project_data` and `sync_directory_is_reserved`).

### Upgrade notes

- A document that an earlier version ingested from one of these paths stays in
  the catalog. A sync of the project root reports it as `out_of_scope` — its
  file is still there — and does not remove it; remove it with
  `mrag remove` if it was never meant to be a document.
- Adding a single file by name (`mrag add profiles/context_prompt.txt`) is
  unchanged.

## 1.7.2 — 2026-11-11

### Fixed

- **A Qdrant server named `localhost` no longer costs seconds per command on
  Windows.** With `qdrant.mode: server` and `host: localhost` (also the value
  when `host` is left out), every command that reaches Qdrant connected to
  `::1` first. A Qdrant listening on `127.0.0.1` alone — a container published
  with `-p 127.0.0.1:6333:6333`, for one — does not answer there, and Windows
  takes about 2 seconds to refuse each such connection. A command opens several:
  on Windows 11 with Qdrant 1.18.3, `mrag search --strategy vector` took 7.30 s
  instead of 1.23 s. A `localhost` host is now tried at `127.0.0.1` first, and
  at `localhost` as written when that address refuses; whichever answered is
  tried first for the rest of the process, so a Qdrant listening on `::1` alone
  pays for one refused attempt per command. A container published on every
  interface (`docker run -p 6333:6333`, as the error message suggests) answers
  on both addresses and was not affected. The host is not part of a
  collection's name, so writing `host: 127.0.0.1` has the same effect and
  re-indexes nothing. When no Qdrant is running, the error now takes about 2
  seconds longer to appear on Windows. macOS and Linux refuse such a connection
  at once; this was measured on Windows only.

## 1.7.1 — 2026-11-09

### Fixed

- **An Ollama endpoint named `localhost` no longer waits about 2 seconds per
  call on Windows.** Windows resolves `localhost` to `::1` before `127.0.0.1`,
  Ollama on Windows listens on `127.0.0.1`, and Windows takes about 2 seconds
  to refuse each connection to `::1`; mrag opens a connection per call, so
  every embedding, generation and probe waited. On Windows 11 with Ollama
  0.40.15, `mrag index` of 1,638 chunks took 142.5 s instead of 30.8 s, and
  `mrag search` 3.1 s instead of 1.1 s. A `localhost` endpoint is now asked at
  `127.0.0.1` first, and at `localhost` as written when that address refuses;
  whichever answered is asked first for the rest of the process, so an Ollama
  listening on `::1` alone pays for one refused attempt. `mrag doctor` probes
  the same way. Profiles are not changed and nothing is re-indexed. Do not edit
  `endpoint` to `127.0.0.1` to get this: the endpoint is part of the index
  identity, so the edit would re-index every document. macOS and Linux refuse
  such a connection at once, so the wait is not expected there; it was measured
  on Windows only.
- **`mrag serve` stops using its startup providers once the profile they were
  built from is edited.** The server builds the startup profile's embedding
  provider and reranker once and reads the profile on every request, so an edit
  made while serving took effect for the strategy and `top_k` but not for the
  providers: with `embedding.endpoint` pointed at a closed port, the native and
  Dify routes still answered from the old endpoint, and turning
  `rerank.enabled` off kept reranking. A startup provider is now used only while
  the settings it was built from (embedding model, endpoint, retry and
  `max_input_tokens`; rerank `enabled`, provider, model and `max_length`) are
  the ones the request read; otherwise the request builds its own, as a request
  for any other profile always has. The Dify route also follows `--no-rerank`
  and a reranker enabled after startup, as the native route does.

## 1.7.0 — 2026-11-02

### Changed

- **An exact tie in a hybrid search goes to the result whose document both
  lists returned.** Fused scores tie as a matter of course: when the vector
  list's top hit and the keyword list's top hit each appear in their own list
  only, both score `1/61` under `rrf` and the same under even `weighted`
  weights, and the same holds at every rank. Such a tie was ordered by arrival
  — the vector list, then the keyword list — so it always went to the vector
  side. It now goes first to the result for which more lists returned any
  chunk of its document, and only then by arrival, under both fusion methods.
  Measured on three labelled sets (a synthetic one, PDFs, mostly spreadsheets) with
  two embedding models, this was the only rule of four never below arrival
  order, and it was above it on the last. Results whose documents
  the lists agree on equally keep their order. Only the order of tied results
  changes: no score, setting, or index does, and nothing is re-indexed.

## 1.6.2 — 2026-10-27

### Changed

- **sqlite-vaporetto runs on Python's own `sqlite3` when it can load
  extensions, and on apsw only where it cannot.** One process now uses one
  SQLite for a Vaporetto project, the index writes as well as the searches.
  Two SQLite copies must not share a database in one process: on macOS and
  Linux the locks belong to the process, so when a connection of one copy
  closes, that copy takes itself for the last, checkpoints, and deletes the
  `-wal` and `-shm` files under a connection the other copy still has open,
  which then no longer sees commits. uv's Python builds load extensions;
  `mrag doctor` names the SQLite that runs the extension. `mrag init` still
  chooses Vaporetto only with apsw installed (the `vaporetto` extra), and a
  Vaporetto project now opens without apsw wherever `sqlite3` can load the
  extension. Nothing is re-indexed.

### Fixed

- **A Vaporetto keyword search on `mrag serve` no longer rebuilds the
  segmentation model on every request**, where `sqlite3` runs the extension.
  The extension deserializes its model — 2 to 2.6 s on the machines measured
  — in caches that never meet: the FTS5 tokenizer keeps one per connection,
  and `vaporetto_split` keeps one per thread. `keyword_search` opened a
  connection per call on whichever thread asked, so the server paid at least
  the first on every keyword request (2.1 s per request on one machine, 5.2 s
  on another whose requests changed threads). Vaporetto searches now run
  through one connection and one thread held for the life of the process:
  measured on a one-document project, the first keyword request took 4.2 s
  and every one after it 4 ms (hybrid 40 to 50 ms), and a document a separate
  `mrag index` added while the server ran was found by the next search.
  Where only apsw can load the extension, a search still opens its own
  connection — held, an apsw connection is the second SQLite described above
  — but on the same one thread, so it no longer pays the thread's model when
  requests change threads. Trigram projects are unchanged, and so is
  `mrag search` from the command line, which pays once per process either
  way; only the extension could lower that.
- **`mrag doctor` prints the apsw install command whole.** Rich took
  `[vaporetto]` for markup, so the advice read `uv pip install -e '.'`,
  which installs no apsw. Every check's message is now printed as written.

---

## 1.6.1 — 2026-10-25

### Fixed

- **A vector search on a Qdrant server reaches the nearest points it used to
  miss.** Searches went out with Qdrant's default HNSW beam, the graph's
  `ef_construct` (100). Measured on a 30,000-point corpus in one graph, that
  beam returned 8 % of an exact search's top 10 differently; from a beam of
  1600 it returned the exact top 10 in full, for a few milliseconds at
  100,000 points. Every vector search now asks for a beam of 1600. The default
  local mode scans every vector and ignores the beam, so its results are
  unchanged, as is a server segment small enough to be scanned. Nothing is
  re-indexed.

---

## 1.6.0 — 2026-10-24

### Added

- **Task prefixes for the embedding model.** Two optional profile settings,
  `embedding.query_prefix` and `embedding.document_prefix`, put a fixed text
  before what the model embeds. The query prefix goes before a search query —
  in `vector`, in the vector half of `hybrid` and `parent_child`, and in
  `mrag eval`; the keyword half still searches the query as written, and since
  no stored vector depends on it, changing it rebuilds nothing. The document
  prefix goes before every chunk an index run embeds, after any contextual
  context; `{title}` in it becomes the document's file name without its
  extension (`none` when there is none). Once set it is part of the index
  identity. Each is 1 to 256 characters, `{title}` may appear once and only in
  the document prefix, and stored variants, the FTS5 index and results never
  contain either. Unset — as in every existing profile — a text is embedded as
  written and the index identity is unchanged. See
  [task prefixes](docs/retrieval-strategies.md#task-prefixes).
- **`mrag doctor` reports the Ollama version** and warns when it is older than
  0.40.4, the first release that runs EmbeddingGemma 2.

### Changed

- **New projects embed with EmbeddingGemma 2.** `mrag init` writes
  `embedding.model: embeddinggemma-2:740m-q8_0` with
  `query_prefix: "task: search result | query: "`, the prefix the model was
  trained with; without it, the model ranked below `bge-m3` on both corpora
  measured. The tag is the GGUF `Q8_0` build on every OS — `latest` resolves to
  an MLX build with different vectors on Apple Silicon. Measured on Japanese
  documents with the prefix, it was level with `bge-m3` on one corpus, better on
  another, and below it on human-judged questions; embedding took a quarter to
  a third less time on an Apple Silicon Mac and 7% more on an NVIDIA RTX 4090.
  It needs Ollama 0.40.4 or later and `ollama pull embeddinggemma-2:740m-q8_0`.
  A profile that names no model still means `bge-m3`.

### Fixed

- **A renamed document is rebuilt by the next index.** After `mrag documents
  sync` moved a document to a new path (or `mrag documents rebind` pointed it at
  one), the document list reported it `stale` — but `mrag index` and
  `documents sync --index` judged it up to date and skipped it, so it stayed
  `stale` until `mrag reindex`. The index plan now applies the list's rule and
  rebuilds a document indexed under another name. A row indexed before names
  were recorded is not judged, as in the list.
- **An embedding model Ollama does not have is reported, not a traceback.**
  `mrag index` and `mrag reindex` ended with a traceback when Ollama answered
  HTTP 404 for the profile's model, and `mrag search` printed the bare 404. The
  error now names the endpoint and the model, says
  `Pull it with: ollama pull <model>` (and, for EmbeddingGemma 2, that it needs
  Ollama 0.40.4 or later), and the commands exit 1.
- **The API server and `mrag eval` embed a query as `mrag search` does.** Both
  built their own embedding client and left out `embedding.max_input_tokens`,
  so for the server's default profile and for `mrag eval` the request carried no
  `num_ctx`/`num_batch` while `mrag search`, MCP and the index did. A query
  longer than Ollama's default batch could then be treated differently on the
  two paths, and Ollama reloaded the model whenever the two kinds of request
  alternated. Every path now sends the profile's setting.

### Compatibility

- Existing projects are unaffected: their profiles name their model, set no
  prefix, and keep their index identity. Moving a project to EmbeddingGemma 2
  means setting both lines above, which rebuilds its index; keeping `bge-m3` in
  a new project means `model: bge-m3` and no `query_prefix` — it takes none.
- A project whose documents were renamed under 1.3.0–1.5.6 rebuilds those
  documents at its next `mrag index`.

---

## 1.5.6 — 2026-10-21

### Fixed

- **A provider mrag does not implement is refused when the profile is read.**
  `embedding.provider`, `augmentation.provider` and `keyword.provider` were free
  strings that nothing consulted: a profile saying `provider: lm_studio` loaded,
  and mrag called Ollama at that endpoint under the other name — while the index
  identity still changed with the string. Each now accepts only the
  implementation mrag has (`ollama`, `ollama`, `sqlite_fts5`), and any other
  value stops the command with an `Error:` that names the field and what it
  accepts (`embedding.provider` / `Input should be 'ollama'`). Profiles that name the implemented provider, or leave
  it out, load as before and keep their index identity. `rerank.provider` was
  already refused when used.
- **`mrag search` and `mrag profiles show` report a profile that fails
  validation as an error.** They caught only a missing profile, so an invalid
  one — any value outside what a field accepts, such as `retrieval.fusion:
  harmonic_mean` — ended them with a traceback. They now print `Error:` with the
  reason and exit 1, as `mrag index` and `mrag serve` already did.

---

## 1.5.5 — 2026-10-21

### Fixed

- **A prompt refused as longer than the context window is recognised on
  Ollama 0.40.6.** With `augmentation.context_window_tokens` set, Ollama 0.34.4
  answered such a prompt with HTTP 400 carrying `exceed_context_size_error` and
  the token counts; 0.40.6 passes on only the message, `request (N tokens)
  exceeds the available context size (W tokens), try increasing it`. That
  refusal was reported as a plain HTTP 400, so a chunk under `raw_fallback`
  fell back with the server's body as its reason instead of
  `N-token prompt exceeds augmentation.context_window_tokens (W)`, and
  `fail_document` failed with the same generic message. The message is now
  recognised as well, and the counts are read from it when the fields are
  absent. The chunk is kept without a context as before; only the reason
  changes.

---

## 1.5.4 — 2026-10-20

### Fixed

- **A reranked record's score on the Dify endpoint is the reranker's, under
  every strategy.** With reranking on, a result's score is the CrossEncoder's
  output, which sentence-transformers already maps into `[0, 1]` for a
  single-output reranker. The `keyword` strategy still compressed it with
  `score / (1 + score)` as if it were BM25, so every reranked record scored
  below `0.5` — a record the reranker rated `0.74` showed `0.42` — and any
  threshold of `0.5` or more dropped all of them. A reranked score is now
  passed through, clamped to `[0, 1]`, whatever the strategy; `vector`,
  `hybrid` and `parent_child`, which only clamped, read the same as before.
  `docs/dify-api.md` drops its advice to lower the threshold when reranking.

---

## 1.5.3 — 2026-10-20

### Fixed

- **The Dify endpoint compares `score_threshold` with the score a record
  shows.** The threshold was compared with the normalized score before it was
  rounded to six places for the record, so a record whose `score` read the
  same as the threshold could be dropped — `0.4999996` showed as `0.5` and fell
  below a threshold of `0.5`. The comparison now uses the rounded score, so a
  record that reads the same as the threshold is kept and one that reads lower
  is dropped. Scores themselves do not change.

### Documentation

- **`docs/dify-api.md` explains why common words score near zero under
  `keyword`.** SQLite's BM25 gives a word found in half of the indexed chunks
  or more its smallest weight, so such a search returns records scored about
  `0.000001` and any threshold above `0` drops them, though their order still
  holds.

---

## 1.5.2 — 2026-10-19

### Fixed

- **A blocked `mrag catalog migrate-identities` reports an `error` like every
  other error output.** When a document cannot be converted, the report said
  `status: "error"` and listed the blockers, but carried no `error` object, so
  a caller that reads `error.code` whenever `status` is `"error"` found
  nothing. The report — of the dry run and of the real run alike — now also
  carries `error: {code: "identity_migration_blocked", message}`. Nothing else
  in it changes: `action` is still `refused`, the blockers are listed as before,
  nothing is written, and the exit code is still 1.
- **The error output of `mrag catalog migrate-identities` names the command.**
  It said `command: "catalog"` — when run outside a project, for example — while
  every report of the same command says `"catalog migrate-identities"`. It now
  says the same.

---

## 1.5.1 — 2026-10-11

### Fixed

- **A context prompt longer than `augmentation.context_window_tokens` is no
  longer cut without a word.** Ollama kept the end of such a prompt and answered
  HTTP 200, so the document excerpt — the prompt's opening — was dropped and the
  context was written from the chunk alone, while the run counted it a success.
  Profiles that set the window now send `truncate: false` to `/api/generate`;
  the server refuses the prompt (Ollama 0.34.4: HTTP 400
  `exceed_context_size_error`, after tokenizing alone), and the chunk follows
  `augmentation.failure_policy` — by default it is kept without a context and
  counted as an augmentation fallback whose reason gives the prompt's length
  in tokens. The excerpt is not shortened for this refusal. At the new-project
  defaults (`chunk_size` 800, window 16,384) the longest prompt measured over
  9,688 chunks of a Japanese corpus was 6,957 tokens, so default
  projects are unaffected; a lowered window, a larger `chunk_size`, or a table
  row longer than `chunk_size` (a table is never cut inside a row) can pass it.
  Profiles without the window send the same request as before; the index
  identity does not change.

- **On Windows, a document's extracted text is stored as the bytes its
  `extracted_hash` names.** `extracted.md` and `extracted.txt` were written with
  the platform's line endings, so on Windows every line ended in CRLF while
  `extracted_hash` was taken over the LF text. mrag read the files back as the
  same text and indexed them correctly, but the stored artifacts disagreed with
  their own record, so anything that checks an artifact against its hash found
  every such document corrupt. They are now written with LF on every platform.
  Projects already written on Windows keep their CRLF files and need nothing:
  mrag reads them as before, and their text matches the record once CRLF is
  read as LF.

- **On Windows, `mrag add --recursive` and `mrag documents sync` walk the whole
  directory tree.** Windows reports no inode for a directory entry, so every
  directory looked like the same one: each directory after the first was passed
  over as already visited, without a word, and a nested one was reported as a
  symbolic-link cycle (`directory_symlink_cycle`, as on `cache/embeddings` when
  a project root was added). On a tree of seven files in sibling and nested
  directories, 1.5.0 added two and exited 0. Directories are now told apart by
  their full metadata on every platform. **If you ran a recursive add or a sync
  on Windows with 1.5.0 or earlier, run it again**: what was passed over is added
  now, and what is already registered is skipped.
- **Artifact paths are stored with `/` on every platform.** On Windows the
  catalog stored `data\documents\<id>\…`, which search results, `show-extracted`
  and the API reported as is, and which no other platform could open. Catalogs
  already written that way need nothing: their paths are read with either
  separator and reported with `/`.
- The test suite passes on Windows: the two tests that stop a run with SIGTERM
  raise it through the signal handler instead of `os.kill` (which ends the
  process on Windows), and the identity fixture's root key, a POSIX path, is
  checked on POSIX only.

## 1.5.0 — 2026-10-09

### Changed

- **Keyword search understands a Japanese question written without spaces.**
  With the vaporetto tokenizer, the query is now segmented by the tokenizer that
  indexed the chunks, function words (particles, auxiliaries, interrogatives)
  are dropped, and the remaining segments are ANDed. Until now each
  whitespace-delimited run of the query was one FTS5 phrase, so
  `熱電対モジュールの測定範囲` matched only a chunk containing those six
  morphemes in that order — over twelve real specifications, every such
  question returned nothing, and only the vector arm of `hybrid` answered. A
  question made only of function words returns zero keyword hits rather than
  searching for its grammar. Whitespace in the query still separates terms, and
  FTS5 operators stay inert. The trigram and porter tokenizers are unchanged.

## 1.4.3 — 2026-10-09

### Fixed

- **`mrag catalog migrate-identities` prints its report again.** Without
  `--json`, every run — dry or real — stopped with
  `TypeError: echo() got an unexpected keyword argument 'markup'` after the
  conversion itself had already been applied, so the summary and the closing
  advice were never shown (since 1.2.0). The `--json` form was unaffected.

## 1.4.2 — 2026-10-09

### Fixed

- **A project initialized with vaporetto installed can be indexed again.** Since
  1.3.0, `mrag init` on a machine with `sqlite-vaporetto` created the catalog
  without its `document_indexes` table, and the first `mrag index` stopped with
  `no such table: document_indexes`. The vaporetto path applied the schema by
  splitting it on every semicolon — including two inside comments — and
  discarded the errors that caused, so `embedding_cache` was missing too (since
  the first release). The schema is now run as SQLite parses it, and an error
  stops `mrag init` instead of passing unnoticed.
- **A project created that way repairs itself.** Opening the catalog — any
  command that reads it, `mrag index` included — creates each table the schema
  defines and the catalog lacks, with its indexes. Nothing that exists is
  changed, and no document needs to be added again.

## 1.4.1 — 2026-10-04

### Fixed

- **An empty token file no longer turns HTTP authentication off.** When
  `MRAG_MCP_API_KEY_FILE` named an empty file, the token resolved to an empty
  string and resolution stopped there, so a `MRAG_MCP_API_KEY` set beside it was
  ignored and `mrag mcp` served over streamable HTTP without authentication. An
  empty file now supplies no token and the variables decide, as an exported but
  empty variable does.
- **A token file that holds only whitespace is refused.** It was meant to carry a
  token, so the HTTP server and `mrag mcp validate` now stop with an error that
  names the variable, instead of serving without one. Over stdio, where nothing
  authenticates, it is ignored.

## 1.4.0 — 2026-10-03

### Added

- **Search results carry a `reference`.** Every result of `mrag search --json`,
  `POST /api/v1/retrieve` (and `/api/v1/search`) and the MCP `search` tool has
  the same object saying where its text came from: the document's
  `display_name` and `source_binding_status` (read exactly as the document list
  reads them), `source_path` when the source lives in the project, the stored
  `original` and `extracted_markdown` (project-relative), the MCP `resource`
  serving the original, and `location.source_format`. `revision_id`,
  `location.source_start` and `location.source_end` are `null`: a document
  keeps one extraction, and chunks do not record their character range. Every
  field is always present. The human `mrag search` output adds a
  `source: … original: …` line to each result. See
  [docs/native-api.md](docs/native-api.md#post-apiv1retrieve--retrieval).
- **MCP resource `mrag://documents/{document_id}/original`** serves the stored
  original in the type recorded when it was added — Markdown and text as text, a
  PDF added before 1.0.0 as a blob — and refuses one larger than the new
  `limits.artifact_max_bytes` (1 MiB by default) rather than cutting it.

### Changed

- **The sync planner knows the reason `converter_differs`:** a file whose bytes
  are the stored revision's but that the run would read with another converter,
  or with other options, is an `update` or a `blocked` item for that reason
  rather than for `content_changed` / `conversion_not_requested`. mrag stores
  its sources as given, so its own syncs never report it; the decision table
  the planner is checked against describes converted sources too.

### Compatibility

Additive: existing fields are unchanged, and the Dify `/retrieval` endpoint is
not affected. The extraction a reference names is the document's current one;
between updating a source file and the next `mrag index`, it may not contain the
result's text, and the document list reports the document as `stale` meanwhile.

---

## 1.3.0 — 2026-10-02

### Added

- **`mrag documents sync <DIR> [--apply] [--index [--profile NAME]...] [--json]`**
  compares what the catalog says lives under a directory with what the
  directory holds now and shows the difference as a plan: `add`, `update`,
  `move`, `exclude`, `restore`, `noop`, `duplicate`, `adopt_candidate`. With
  `--apply` it carries the plan out, one item per transaction, keeps an audit
  log in `logs/`, and with `--index` rebuilds the indexed profiles afterwards.
  A renamed file keeps its document ID; a file that disappeared is excluded
  from every profile until it returns; two files that could be the same move
  are never paired by guessing. Files mrag does not ingest are counted as
  `unsupported`, not failed. The selection options are those of
  `mrag add --recursive`. See [docs/document-sync.md](docs/document-sync.md).
- **`mrag documents rebind <DOCUMENT_ID> <FILE> [--apply] [--json]`** binds one
  document to one file by hand, keeping its ID, for the cases the sync leaves
  alone: a file that moved and changed, a candidate for a migrated document, an
  ambiguous move you can resolve yourself. It refuses a path or content another
  document holds.
- **Exclusions record their origin.** `document_exclusions.origin` is `user`
  for rules written with `mrag exclusions add` and `sync` for the ones the sync
  writes; `mrag exclusions list --json` shows it. A sync lifts only its own
  rules.
- **Registered source roots record their ancestors.** `source_root_ancestors`
  holds the keys of every directory above a root registered by `mrag add`, so a
  sync of a parent directory can place the root's documents. Roots registered
  before this release gain their ancestors the first time an `add`, a sync or
  a rebind finds them.
- **Batch commands stop at a boundary.** `mrag add --recursive` and an applied
  `mrag documents sync` stop at the next file or item when they receive
  `SIGINT` or `SIGTERM`, report what they did not reach as `cancelled`
  (`status: "cancelled"`, `summary.cancelled`), write their log and exit 130;
  a second signal ends the process at once. Previously a `SIGTERM` from
  `timeout`, cron or a service wrapper ended them with no report.

### Changed

- **`name_changed` in the document list is now decided from the recorded
  name.** `document_indexes.indexed_display_name` records the display name a
  document had when its profile indexed it; a document whose name differs now
  is `stale` with `reason: name_changed`. Before, the catalog had no record of
  the indexed name and never reported this freshness state.
- The catalog gains the `source_root_ancestors` table and the
  `document_exclusions.origin` and `document_indexes.indexed_display_name`
  columns the first time this release opens it. Document IDs, identities and
  indexes do not change.

## 1.2.0 — 2026-09-27

**Breaking:** the Native API document list and MCP `list_documents` return a
new envelope and, by default, only extracted documents. See *Changed*.

### Fixed

- **A project directory named `external/` or `legacy/` broke the document
  list.** 1.1.0 named a source outside the project `external/<key>/<path>` and a
  migrated row `legacy/v1/<id>`, beside project files named by their bare path,
  so the two could not be told apart. `external/notes.md` inside a project made
  the Native API and MCP document list fail outright, `external/sub/notes.md`
  was listed as an external file called `notes.md`, and a project file at
  `legacy/v1/<an existing ID>` was taken for that migrated document and added to
  it as a new version. Identities that are not project paths now live under a
  reserved namespace (identity scheme 2): `identities/external/<key>/<path>` and
  `identities/legacy/v1/<id>`.

### Added

- **`mrag catalog migrate-identities [--dry-run] [--json]`** converts a
  catalog's stored identities to scheme 2. It shows the plan first, lists every
  document it cannot convert and changes nothing while any remains, rewrites in
  one transaction, and keeps an audit log in `logs/`. Document IDs do not change
  and nothing is reindexed.
- **`identities/`** is reserved. `mrag init` writes `identities/README.md`
  saying so. `mrag add` refuses a file inside it
  (`source_identity_reserved_path`, also through a symlink); recursive add skips
  it and refuses it as the root. A missing directory is recreated by the next
  `add` that writes.

### Changed

- **The document list has one contract** (Native API
  `GET /api/v1/documents` and MCP `list_documents`, which return the same thing).
  The response is an envelope — `schema_version`, `status`, `profile`,
  `filter`, `total` (visible before the status filter), `returned` (after it),
  `page {limit, offset, count, next_offset}` and `documents` — instead of a bare
  array. Only extracted documents are listed unless `all=true`. Parameters:
  `profile` (default: the server's or MCP config's profile; unknown is `404
  profile_not_found`), `all`, repeatable `status`, `limit` (1–500, default 100)
  and `offset`; **any other parameter is refused with `400`** instead of being
  ignored. Every status is now derived for the selected profile:
  `index_status` is `stale` when the document or the profile's index identity
  changed since it was indexed (1.1.0 compared only the file hash, across all
  profiles), `fallback` comes from the chunk variants' fallback markers rather
  than a text match, and a profile-scoped exclusion is reported for that profile
  (1.1.0 dropped it for documents indexed by more than one profile). Rows gain
  `aggregate_status` — the one status `status=` filters on, by the priority
  `excluded > error > pending > indexing > stale > fallback > indexed > ready` —
  and `ingest_ms` (always `null`); `profile` is always the resolved profile, and
  `content_hash` is `null` for a document without a complete extraction
  (`file_hash` keeps the stored value). The row's `status` stays the stored
  extraction value. A batch job can now ask for exactly what a profile has not
  caught up with: `?status=stale&status=ready`.

### Compatibility

**Clients of `GET /api/v1/documents` and MCP `list_documents` must read
`documents` from the envelope, pass `all=true` to see pending or failed
documents, and page with `limit`/`offset`.**

**A project created by 1.1.0 keeps listing, searching and indexing, but refuses
`mrag add` until `mrag catalog migrate-identities` has run** (exit 2, with the
command named in the error). Its list reads the stored `external/...` and
`legacy/...` values as the migration will convert them and reports them as
stored. A project from before 1.1.0 needs no command: its rows are given
`identities/legacy/v1/<id>` the first time the catalog is written, and a catalog
with no documents is brought to scheme 2 when opened. A project file under
`identities/` stops the migration; remove that document, move the file, and add
it again. The identity rules are pinned by a fixture of paths and the identities
they must produce, and a second fixture — a decision table of document facts and
the statuses, filter results, order and pages they must produce — pins the
document list, so a rule changed in the code alone fails the tests.

---

## 1.1.0 — 2026-09-22

### Added

- **Limits on what Ollama is asked to generate and embed.** New profiles set
  `augmentation.max_context_tokens: 512`, `augmentation.context_window_tokens:
  16384` and `embedding.max_input_tokens: 8192`. Contextual augmentation sends
  the first two as `options.num_predict` and `options.num_ctx` to
  `/api/generate`; embedding sends the third as both `options.num_ctx` and
  `options.num_batch` to `/api/embed`, at index and at query time. Without them
  a runaway context note runs to the server's limit, an over-long prompt is cut
  by Ollama without an error — dropping the document excerpt — and, on Ollama
  0.34.0, a long chunk is embedded from its first 2,048 tokens behind an
  HTTP 200. mrag
  does not check the values against the model's own maximum; set them within
  what the model supports.
- **Source identity.** Every document records where it came from:
  a project-relative path, or an opaque root key plus a root-relative path for
  a source outside the project, derived the same way by single-file and
  recursive `mrag add`. Changed content at a registered source now replaces
  that document's extraction under the same document ID.
- **Document list rows** shared by Native API `GET /api/v1/documents` and MCP
  `list_documents`: `source_identity`, `display_name`,
  `source_binding_status`, `content_hash`, `source_status`, `index_status`,
  `retrieval_status`, `profile`, `exclusion_id` and `updated_at`, next to the
  existing fields.

### Fixed

- **Dify `metadata_condition` was accepted and ignored**, so a filtered request
  returned unfiltered records as if they were the answer. It is now applied over
  `document_id`, `source`, `chunk_id` and `heading_path` with `contains`,
  `not contains`, `start with`, `end with`, `is`, `is not`, `empty` and
  `not empty`, joined by `and` / `or`; four times `top_k` candidates are
  retrieved before filtering. A field, operator or structure outside that set is
  refused with HTTP 400 and `error_code: 4001` rather than ignored.
- **`mrag init --force` overwrote a project without saying what it would
  strand.** It rewrote the configuration and kept `mrag.db`, so reinitializing
  without the vaporetto library wrote `trigram` over an FTS table built with
  vaporetto. It now refuses a project that has documents, a different KB ID, or
  a tokenizer that disagrees with `mrag.yaml` or the FTS table, before writing
  anything, and names the files it overwrites in an empty project. Without
  `--kb-id` it keeps the project's existing ID. `mrag init` also refuses a
  directory holding `mrag.db` without `mrag.yaml`.

### Changed

- The document list is ordered by `(source_identity, document_id)` instead of
  newest first, in the Native API and in MCP `list_documents` pagination.
  `status` keeps its stored value (`pending`, `extracted`, `error`).
- Dify record `metadata` holds exactly `document_id`, `source`, `chunk_id` and
  `heading_path` (the heading path joined with ` > `), the fields a
  `metadata_condition` can name. Other chunk metadata is no longer returned.
- Content identity is unchanged: a file whose SHA-256 matches any registered
  document is `skipped_duplicate`, whichever path it comes from. `--force`
  re-extracts the matched document under its ID and keeps its own identity.

### Compatibility

**Existing knowledge bases keep working and need no reindex.** The first
command that writes the catalog adds `source_identity` and records the identity
scheme; reading never changes it. Documents added before this release cannot
say where they came from and are listed as `legacy/v1/<document_id>` with
`source_binding_status: legacy_unbound` — mrag does not guess their path.
Re-adding their unchanged files reports them as `skipped_duplicate`. Profiles without the
new limit settings send exactly the requests 1.0.2 sent and keep their index
identity; setting any of them changes the identity of the profiles it applies
to, so the next `mrag index` rebuilds those documents. Ollama reloads a model
whose runner was started with another `num_ctx`, so keep one value per model
across the clients that share a server.

---

## 1.0.2 — 2026-09-14

### Fixed

- **A contextual prompt the server refused as too large was never shortened, so
  the chunk fell back to raw.** The document excerpt in the prompt is capped at
  8,000 characters, but a server refuses prompts by tokens, and how many it
  accepts depends on its batch size: a llama.cpp server behind Ollama answered
  `input (2123 tokens) is too large to process. increase the physical batch size
  (current batch size: 2048)` for Japanese documents well inside the
  cap. llama.cpp reports that as a server error, and an HTTP 500 is what
  `ollama_post` treats as transient, so the identical prompt could be sent three
  times with backoff before the chunk fell back. The refusal is now recognised by
  its message whatever the status and is never retried, and contextual augmentation retries the
  chunk with the excerpt halved — 4,000, 2,000, then 1,000 characters — each
  step shown as a `↻ retry` line. `failure_policy` applies only if the
  1,000-character prompt is refused as well. **A server that accepts the first
  prompt receives exactly the request 1.0.1 sent**, the index identity is
  unchanged, and no re-indexing is needed; chunks that fell back before gain
  context the next time their document is indexed. Whether a prompt is refused
  depends on the server: Ollama 0.34.0 on Apple Silicon accepted 14,621 tokens
  in one prompt.

## 1.0.1 — 2026-09-03

### Fixed

- **Index time grew with the size of the index.** `_cleanup_document` cleared a
  document's FTS rows before re-indexing it, and ran for every document on every
  index run — including a first build, where there is nothing to clear. Every
  column `fts_chunks` can be filtered on is `UNINDEXED`, so that delete has no
  index to use and scans the whole table: measured against this schema, 0.65 ms
  per document at 2,000 rows against 4.61 ms at 20,000, so total cost grew
  roughly with the square of the corpus. The delete is now skipped when the
  document has no chunk rows, which is an indexed lookup and is exactly the case
  a first build is in. Re-indexing still clears the rows it replaces.
- **A knowledge base indexed before 0.24.0 could not be searched in `local`
  mode.** 0.24.0 renamed Qdrant collections and said only `qdrant.mode: server`
  was affected. It was not: the name is derived the same way in `local` mode, so
  every vector or hybrid search on a project indexed before 0.24.0 failed with
  `Collection mrag_…_<fingerprint> not found`, and a `mrag index` run after
  upgrading created the new collection for newly added documents only, leaving
  everything indexed earlier unreachable. The vectors are now migrated on first
  use: `mrag search`, `mrag eval`, `mrag serve`, `mrag mcp`, `mrag index` and
  `mrag reindex` move the points that `chunk_variants` still attributes to the
  old collection into the new one, repoint those rows, and drop the old
  collection once nothing references it. No re-embedding; one notice on stderr
  (`Migrated N vector point(s) from pre-0.24.0 Qdrant collection …`); about
  20 seconds per 30,000 points in local mode. Only points the database names
  are moved, so on a shared Qdrant server a collection that also holds another
  knowledge base's points keeps them and is left in place, and a legacy
  collection that `mrag reindex` already rebuilt under the new name is treated
  as an orphan — removed in local mode, left alone on a server — rather than
  merged back. The 0.24.0 entry below carries a correction.
- **`mrag eval` missed near-duplicate results.** Its duplicate check compared
  chunk text byte for byte after stripping outer whitespace, so the copies that
  actually flood results — the same paragraph re-published in every edition of
  an annual survey, differing only in chunk boundary, heading level or spacing —
  were never flagged. On one such corpus six of the eight results for a query
  were copies of one paragraph and none was marked. Results are now compared on
  normalized character shingles (Unicode NFKC, case, whitespace and punctuation
  removed) with an overlap threshold of 0.85, and the flag names the earlier
  result: `⚠ duplicate of [1]`, `⚠ near-duplicate (0.93) of [1]`, and
  `⚠ duplicated by [3], [4]` on the first occurrence. Texts shorter than 40
  normalized characters are still flagged only on an exact match.

### Changed

- **`mrag doctor` reports apsw on its own line.** A project whose
  `fts_tokenizer` is `vaporetto` fails at search time with `APSW is not
  installed` when the `vaporetto` extra is missing, but doctor only implied that
  through a failed library load — and skipped even that when it found more than
  one sqlite-vaporetto library. It now prints the apsw version, or `not
  installed` with the install command, and when the library is found but apsw
  is absent says so instead of "failed to load".

---

## 1.0.0 — 2026-07-31

First major release. **Breaking:** PDF ingestion removed, project relicensed to MIT.

### Removed

- **In-process PDF extraction.** `mrag add` accepts `.md`, `.markdown` and `.txt`
  only. `.pdf`, `.html`, `.htm`, `.docx`, `.pptx` and `.xlsx` are rejected with
  `Unsupported file type: <ext> (requires external conversion to Markdown)`.
  Document conversion is now the job of a dedicated engine — use
  [docling](https://github.com/docling-project/docling) for PDF and
  [MarkItDown](https://github.com/microsoft/markitdown) for Office formats, then
  add the Markdown they produce.
- `--extractor` / `-e` on `mrag add` and `mrag extract`.
- `--converter-jobs` and the bounded converter pool behind it, which existed
  only to parallelise PDF extraction.
- `default_extraction` in `mrag.yaml` and `extraction` in profiles. Leaving
  these keys in an existing config is harmless — they are ignored, not rejected.
- The PyMuPDF dependency, and its collection in the PyInstaller build scripts.

### Changed

- **License: AGPL-3.0 → MIT.** PyMuPDF (AGPL-3.0 / Artifex commercial dual
  license) was the project's only copyleft dependency, and the PyInstaller build
  bundled it into the distributed binary, which placed the whole distribution
  under AGPL. With it gone, every remaining dependency is MIT, BSD, Apache-2.0,
  ISC or MPL-2.0. Releases up to and including 0.27.0 remain AGPL-3.0.
- Single-file binaries built from this release are distributable under MIT.
- `extraction_provider` is recorded as `plain` for newly added documents.

### Compatibility

**Existing knowledge bases are unaffected.** `mrag index`, `mrag reindex` and
every search path read the extracted text already stored under
`data/documents/`, never the original file, so documents ingested from PDF by an
earlier version stay searchable and re-indexable. Catalog rows keep their
`source_type='pdf'` and `extraction_provider='pymupdf'` values. This change does
not alter the profile hash, so it forces no reindex of its own — though
upgrading across 0.24.0–0.27.0 may still require one for the reasons below.

Only ingesting a *new* PDF is affected.

---

## 0.27.0 — 2026-07-30

### Fixed

- **`mrag reindex` no longer empties the profile before rebuilding it.** Two
  defects are fixed. **(1)** It deleted a profile's chunk rows without ever
  deleting the matching Qdrant points, so every reindex left a full generation
  of vectors behind. Because vector search silently discards hits whose chunk
  row is gone, those orphans consumed `top_k` slots and returned fewer results
  than requested — worsening once per reindex, with no warning. **(2)** The
  deletion ran to completion *before* the rebuild, so any failure (an
  unreachable Ollama, for example) left the profile with no index at all.

  Reindex now forces a per-document rebuild: each document's old chunks, FTS
  rows and vector points are replaced only after its new ones have been embedded
  successfully, so a failed run leaves the previous index searchable and exits 1.
  It also reconciles the collection against the database afterwards and reports
  `Reclaimed N orphaned vector point(s)` — **one `mrag reindex` per profile
  reclaims the orphans an earlier version accumulated**, with no manual Qdrant
  cleanup needed.

  Points left in a collection built under a *different embedding model* cannot
  be attributed to a profile and are not touched; remove those collections
  manually if you have switched models.

### Changed

- `cleanup_profile_index()` remains available for callers that genuinely want to
  empty a profile, and now builds its own Qdrant client rather than skipping the
  vector deletion when none is passed.

---

## 0.26.0 — 2026-07-26

### Added

- `augmentation.think`, defaulting to `false`.

### Changed

- **Contextual augmentation no longer sends thinking tokens by default.**
  Reasoning models such as the default `gemma4:e2b` were spending most of their
  generation budget on tokens Ollama strips from the response — one measured
  call produced 390 tokens to return a 54-character note. Disabling thinking cut
  that call from 6.5 s to 3.4 s and returned a *longer*, more specific note.
  mrag probes `/api/show` once per model and only sends the parameter to models
  that report the `thinking` capability, so models without it are unaffected.

  **`think` participates in the profile hash**, so a profile using
  `augmentation.strategy: contextual` fully rebuilds its index on the next
  `mrag index` — the generated context genuinely changes, and leaving the old
  index in place would leave it inconsistent with the configuration. Set
  `augmentation.think: true` to keep the previous behaviour.

---

## 0.25.0 — 2026-07-26

### Fixed

- **`mrag search` and `POST /api/v1/retrieve` now honour the profile's
  `retrieval.top_k`.** Previously both substituted a fixed default of 5 whenever
  the caller did not pass `--top-k` / `top_k`, so a profile setting such as
  `top_k: 20` was silently ignored.

  After upgrading, searches that do not specify a count return the profile's
  value instead of 5 — that is 8 results for a profile generated by `mrag init`.
  Pass `--top-k 5` (or `"top_k": 5` in the request body) to keep the old count,
  or set `retrieval.top_k` in the profile.

  The MCP server already resolved the profile value and is unchanged, as is the
  Dify endpoint, whose protocol always supplies `top_k` explicitly.

---

## 0.24.0 — 2026-07-24

### Changed

- **Breaking (Qdrant Server backend only): the Qdrant collection naming scheme
  changed** to prevent different knowledge bases/profiles from silently
  colliding into the same collection. The old scheme could normalize distinct
  IDs — e.g. `"kb-1"` and `"kb 1"` — to an identical collection name.

  This only affects `qdrant.mode: server`; the default `local` mode is
  unaffected. If you use `qdrant.mode: server`, previously created collections
  are no longer found after upgrading — run `mrag reindex` (or `mrag index`) for
  each profile once to rebuild them under the new name. Until you do, searches
  on that profile return empty results rather than mixed or wrong ones. No data
  is deleted; the old collection is simply orphaned in Qdrant and can be removed
  manually once you have confirmed the new one is populated.

  **Correction:** the claim that `local` mode was unaffected was wrong. The
  rename applied to both modes, and local-mode projects indexed before 0.24.0
  failed with `Collection … not found` until the automatic migration described
  under 1.0.1 was added.
