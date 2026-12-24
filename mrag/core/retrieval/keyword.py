import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mrag.core.retrieval.base import RetrievalResult, fetch_chunk_metadata, fetch_chunks
from mrag.core.retrieval.compound import (
    REORDER_DEPTH,
    compound_phrase_expression,
    compound_runs,
    query_terms,
    document_name,
    holds_term,
    reorder_order,
    segmentable_text,
    term_phrase,
    term_weight,
)
from mrag.db.apsw_compat import ApswConnection
from mrag.db.connection import open_fts_connection
from mrag.db.exclusions import exclusions_schema_exists
from mrag.db.tokenizer import TOKENIZER_TRIGRAM, TOKENIZER_VAPORETTO

# Function words removed from a segmented Japanese query before its AND.
#
# Vaporetto segments a question into every morpheme it contains, and joining
# them all with AND demands that the answer contain the question's particles:
# `熱電対モジュールの型番は` requires `の` and `は`, which a specification table
# row does not carry, so the row that holds the answer cannot match. The rule
# for this list: a word appears in questions without being expected in the
# passage that answers them. Particles, auxiliary fragments and interrogatives
# qualify; anything that could name content does not. A closed list, because
# Vaporetto reports segments and nothing else.
JAPANESE_STOP_SEGMENTS = frozenset(
    [
        # Particles.
        "の", "は", "が", "を", "に", "で", "と", "へ", "も", "や", "か",
        "から", "まで", "より", "など", "ね", "よ",
        # Auxiliary and copula fragments, as Vaporetto cuts them.
        "さ", "れ", "て", "た", "だ", "な", "し", "いる", "ある", "する",
        "です", "ます", "でし", "まし", "だっ", "であ", "ください",
        # Interrogatives: they shape the question, never the answer.
        "何", "どの", "どれ", "どう", "なぜ", "いつ", "どこ", "いくつ",
    ]
)


class _HeldFtsConnection:
    """One thread for every Vaporetto keyword search, and one FTS connection
    kept on it for the life of the process when that is safe.

    The sqlite-vaporetto extension deserializes its segmentation model — about
    2.6 s on a 2026 workstation — in two caches that never meet: the FTS5
    tokenizer builds one per connection, the first time the connection touches
    the table, and `vaporetto_split` builds one per thread, the first time the
    thread calls it. A search that opened a connection per call paid both every
    time (5.2 s per request on the API server, which runs handlers on a pool of
    threads). Running every search on this one thread pays the second once;
    holding the connection pays the first once. Each statement is its own read,
    so the held connection still sees what a later `mrag index` commits.

    Only a connection of Python's own sqlite3 is held. An apsw connection runs
    a second SQLite in the process, beside the sqlite3 connections the rest of
    mrag opens on the same catalog, and on POSIX the close of one of those
    deletes the WAL files a held apsw connection still maps, after which it no
    longer sees commits (see `vaporetto_runtime`). So where sqlite3 cannot load
    the extension, each search opens and closes its connection as before, on
    this thread, and pays the first model only.

    The connection follows the catalog last searched: a search of another
    catalog closes it and opens that one, so a process that touches many
    catalogs — a test run — holds one model, not one per catalog. A server and
    a command search one catalog, and never pay for the switch.
    """

    def __init__(self) -> None:
        self._key: tuple[str, str] | None = None
        self._conn = None
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mrag-keyword")

    def run(self, db_path: Path, tokenizer: str, work):
        """Runs `work(conn)` on the connection to `db_path`, on the one thread."""
        key = (str(Path(db_path).resolve()), tokenizer)
        return self._thread.submit(self._on_thread, key, db_path, tokenizer, work).result()

    def _on_thread(self, key, db_path, tokenizer, work):
        if self._key != key:
            if self._conn is not None:
                self._conn.close()
            self._conn = None
            self._key = None
            conn = open_fts_connection(db_path, tokenizer)
            if isinstance(conn, ApswConnection):
                try:
                    return work(conn)
                finally:
                    conn.close()
            self._conn = conn
            self._key = key
        return work(self._conn)


_HELD = _HeldFtsConnection()


def _match_rows(
    conn,
    normalized: str,
    knowledge_id: str,
    profile_name: str,
    top_k: int,
    tokenizer: str,
) -> list:
    """The FTS5 MATCH on an open connection: the query prepared for the
    tokenizer, exclusions honoured, rows in BM25 order."""
    try:
        if tokenizer == TOKENIZER_VAPORETTO:
            fts_query = _prepare_segmented_query(normalized, lambda text: _vaporetto_segments(conn, text))
            if fts_query is None:
                # Nothing but function words: no content to match, so zero
                # hits rather than a search for the question's grammar.
                return []
        else:
            fts_query = _prepare_query(normalized, tokenizer)
        return _match_expression(conn, fts_query, knowledge_id, profile_name, top_k)
    except Exception as exc:
        # sqlite3.OperationalError (stdlib) and apsw.SQLError (apsw) both
        # signal FTS5 syntax errors — degrade to empty result; re-raise others.
        if type(exc).__name__ not in ("OperationalError", "SQLError"):
            raise
        return []


def _match_expression(conn, fts_query: str, knowledge_id: str, profile_name: str, top_k: int) -> list:
    """Rows matching an FTS5 expression, exclusions honoured, in BM25 order."""
    try:
        exclusion_clause = ""
        if exclusions_schema_exists(conn):
            exclusion_clause = (
                "AND NOT EXISTS ("
                "SELECT 1 FROM document_exclusions e "
                "WHERE e.document_id=fts_chunks.document_id "
                "AND e.revoked_at IS NULL "
                "AND (e.profile_name IS NULL OR e.profile_name=fts_chunks.profile_name)"
                ") "
            )
        return conn.execute(
            "SELECT chunk_id, document_id, bm25(fts_chunks) AS bm25_score "
            "FROM fts_chunks "
            "WHERE fts_chunks MATCH ? AND knowledge_id=? AND profile_name=? "
            f"{exclusion_clause}"
            "ORDER BY bm25_score "
            "LIMIT ?",
            (fts_query, knowledge_id, profile_name, top_k),
        ).fetchall()
    except Exception as exc:
        # sqlite3.OperationalError (stdlib) and apsw.SQLError (apsw) both
        # signal FTS5 syntax errors — degrade to empty result; re-raise others.
        if type(exc).__name__ not in ("OperationalError", "SQLError"):
            raise
        return []


def keyword_search(
    query_text: str,
    knowledge_id: str,
    profile_name: str,
    db_path: Path,
    top_k: int = 20,
    tokenizer: str = TOKENIZER_TRIGRAM,
) -> list[RetrievalResult]:
    """FTS5 MATCH search. BM25 is negated so higher = better. tokenizer selects
    the FTS5 tokenizer (vaporetto loads its extension, and searches on one
    thread kept for the process; see `_HeldFtsConnection`).
    """
    normalized = unicodedata.normalize("NFKC", query_text)
    if tokenizer == TOKENIZER_VAPORETTO:
        rows = _HELD.run(
            db_path, tokenizer,
            lambda conn: _match_rows(conn, normalized, knowledge_id, profile_name, top_k, tokenizer),
        )
    else:
        conn = open_fts_connection(db_path, tokenizer)
        try:
            rows = _match_rows(conn, normalized, knowledge_id, profile_name, top_k, tokenizer)
        finally:
            conn.close()

    return _results_of(db_path, rows)


def _results_of(db_path: Path, rows: list) -> list[RetrievalResult]:
    """The results for FTS rows, in the rows' order; BM25 negated so higher is
    better."""
    if not rows:
        return []

    chunk_ids = [r["chunk_id"] for r in rows]
    chunks = fetch_chunks(db_path, chunk_ids)
    chunk_meta = fetch_chunk_metadata(db_path, chunk_ids)

    results: list[RetrievalResult] = []
    for row in rows:
        chunk_id = row["chunk_id"]
        if chunk_id in chunks:
            results.append(
                RetrievalResult(
                    chunk_id=chunk_id,
                    document_id=row["document_id"],
                    content=chunks[chunk_id]["content"],
                    score=-row["bm25_score"],
                    metadata=chunk_meta.get(chunk_id, {}),
                )
            )
    return results


def _reordered_rows(
    conn,
    cleaned: str,
    pieces: list[list[str]],
    rows: list,
    contents: dict[str, str],
    names: dict[str, str],
    knowledge_id: str,
    profile_name: str,
    keep: int,
) -> list:
    """The second reading's rows, reordered by how much of the question each
    chunk holds (`compound.reorder_order`), the best `keep` of them.

    A chunk is scored under its document's name (`compound.document_name`): a
    question that names a document has words that stand in the name and
    nowhere in the chunk. `contents` and `names` are each row's chunk text and
    its document's name, by chunk ID. The name is segmented on its own and
    its segments put before the chunk's: segmented as one text, the name's
    last word was cut by whatever letters the chunk happened to begin with.
    The name's line is lowercased where the compounds are looked for letter
    for letter, because the tokenizer lowercases the question's segments; the
    chunk's own text is compared as stored.

    A term's rarity is counted over this knowledge base and profile only: the
    FTS table is one for the whole project, and another profile's rows say
    nothing about how rare a word is in the chunks being searched. The table
    holds the chunks' text and not the names, so a chunk also counts as
    holding a term when its document's name does; a word of many filenames
    would otherwise pass for the rarest word of the question.
    """
    whole = segmentable_text(cleaned)
    segments = _vaporetto_segments(conn, whole) if whole else []
    runs, others = query_terms(
        compound_runs(pieces, JAPANESE_STOP_SEGMENTS), segments, JAPANESE_STOP_SEGMENTS
    )
    terms = runs + [[segment] for segment in others]
    scope = (knowledge_id, profile_name)
    total = conn.execute(
        "SELECT count(*) FROM fts_chunks WHERE knowledge_id=? AND profile_name=?", scope
    ).fetchone()[0]

    name_tokens: dict[str, list[str]] = {}

    def tokens_of_name(name: str) -> list[str]:
        if name not in name_tokens:
            text = segmentable_text(name)
            name_tokens[name] = _vaporetto_segments(conn, text) if text else []
        return name_tokens[name]

    # Each named document with its name folded for a first look: a name can
    # hold a term only if it holds the term's letters, so the tokenizer is
    # asked about those names alone and not about every name on every search.
    named: list[tuple[str, str, str]] = []
    counts = dict(
        (row[0], row[1])
        for row in conn.execute(
            "SELECT document_id, count(*) FROM fts_chunks "
            "WHERE knowledge_id=? AND profile_name=? GROUP BY document_id",
            scope,
        ).fetchall()
    )
    for document_id, filename in _filenames(conn, set(counts)).items():
        name = document_name(filename)
        if name:
            named.append((document_id, name, "".join(name.lower().split())))

    weights = []
    for term in terms:
        # Every chunk of a document whose name holds the term, and the chunks
        # of the other documents whose own text does.
        letters = "".join(term)
        by_name = {
            document_id
            for document_id, name, folded in named
            if letters in folded and holds_term(tokens_of_name(name), term)
        }
        held = sum(counts[document_id] for document_id in by_name)
        if by_name:
            held += sum(
                count
                for document_id, count in conn.execute(
                    "SELECT document_id, count(*) FROM fts_chunks "
                    "WHERE fts_chunks MATCH ? AND knowledge_id=? AND profile_name=? "
                    "GROUP BY document_id",
                    (term_phrase(term), *scope),
                ).fetchall()
                if document_id not in by_name
            )
        else:
            held += conn.execute(
                "SELECT count(*) FROM fts_chunks "
                "WHERE fts_chunks MATCH ? AND knowledge_id=? AND profile_name=?",
                (term_phrase(term), *scope),
            ).fetchone()[0]
        weights.append(term_weight(total, held))

    raws, tokens = [], []
    for row in rows:
        content = contents[row["chunk_id"]]
        name = names.get(row["chunk_id"], "")
        text = segmentable_text(content)
        body = _vaporetto_segments(conn, text) if text else []
        if name:
            raws.append(name.lower() + "\n" + content)
            tokens.append(tokens_of_name(name) + body)
        else:
            raws.append(content)
            tokens.append(body)
    return [rows[index] for index in reorder_order(runs, others, weights, tokens, raws, keep)]


def _filenames(conn, document_ids: set[str]) -> dict[str, str]:
    """The filename of each document, by ID."""
    if not document_ids:
        return {}
    found: dict[str, str] = {}
    ids = sorted(document_ids)
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        rows = conn.execute(
            "SELECT id, filename FROM documents WHERE id IN (%s)" % ",".join("?" * len(batch)),
            batch,
        ).fetchall()
        found.update((row[0], row[1]) for row in rows)
    return found


def _xhybrid_rows(
    conn,
    normalized: str,
    knowledge_id: str,
    profile_name: str,
    db_path: Path,
    top_k: int,
    reorder: bool,
) -> tuple[list, str]:
    """The keyword arm of `xhybrid`: the rows, and which reading found them.

    The first reading is `hybrid`'s own, so a question the segments answer is
    searched exactly as `hybrid` searches it. Only when it finds nothing is the
    question read as its compounds.
    """
    rows = _match_rows(conn, normalized, knowledge_id, profile_name, top_k, TOKENIZER_VAPORETTO)
    if rows:
        return rows, "segments"
    cleaned = normalized.replace('"', " ")
    # Each whitespace-delimited piece is segmented on its own: the tokenizer's
    # spaced output cannot say where the question had a space, and a compound
    # must not cross one.
    pieces = [_vaporetto_segments(conn, piece) for piece in cleaned.split()]
    expression = compound_phrase_expression(pieces, JAPANESE_STOP_SEGMENTS)
    if expression is None:
        return [], "compound_phrases"
    limit = max(REORDER_DEPTH, top_k) if reorder else top_k
    rows = _match_expression(conn, expression, knowledge_id, profile_name, limit)
    if not reorder or len(rows) <= 1:
        return rows[:top_k], "compound_phrases"
    chunks = fetch_chunks(db_path, [row["chunk_id"] for row in rows])
    rows = [row for row in rows if row["chunk_id"] in chunks]
    filenames = _filenames(conn, {row["document_id"] for row in rows})
    contents = {chunk_id: chunk["content"] for chunk_id, chunk in chunks.items()}
    names = {
        chunk_id: document_name(filenames.get(chunk["document_id"]))
        for chunk_id, chunk in chunks.items()
    }
    return (
        _reordered_rows(
            conn, cleaned, pieces, rows, contents, names, knowledge_id, profile_name, top_k
        ),
        "compound_phrases",
    )


def xhybrid_keyword_search(
    query_text: str,
    knowledge_id: str,
    profile_name: str,
    db_path: Path,
    top_k: int = 20,
    reorder: bool = True,
) -> tuple[list[RetrievalResult], dict]:
    """The keyword arm of the `xhybrid` strategy, on a vaporetto project.

    Returns the results and how the arm read the question:
    `{"reading": "segments" | "compound_phrases", "hits": <count>}`.
    `reorder` is on for a search that does not rerank: a reranker orders its
    shortlist by its own score, and reordering under it changes nothing.
    """
    normalized = unicodedata.normalize("NFKC", query_text)
    rows, reading = _HELD.run(
        db_path,
        TOKENIZER_VAPORETTO,
        lambda conn: _xhybrid_rows(
            conn, normalized, knowledge_id, profile_name, db_path, top_k, reorder
        ),
    )
    results = _results_of(db_path, rows)
    return results, {"reading": reading, "hits": len(results)}


def _prepare_query(text: str, tokenizer: str) -> str:
    """Wrap each whitespace-delimited token as an FTS5 string literal so that
    operators (*, %, :, ^, ~, !, -, /, \\, (, )) are neutralized regardless of
    tokenizer. ASCII " is stripped, so user-level phrase syntax is unsupported.

    Used as is for trigram and porter, whose phrases match runs of characters
    or whitespace-delimited words. The vaporetto path segments first; see
    `_prepare_segmented_query`."""
    del tokenizer
    tokens = [t for t in text.replace('"', " ").split() if t]
    if not tokens:
        return text
    return " ".join(f'"{t}"' for t in tokens)


def _vaporetto_segments(conn, text: str) -> list[str]:
    """Segment `text` with the vaporetto extension loaded on `conn` — the same
    tokenizer that segmented every indexed row."""
    row = conn.execute("SELECT vaporetto_split(?)", (text,)).fetchone()
    return (row[0] or "").split() if row else []


def _prepare_segmented_query(text: str, segment) -> str | None:
    """Build the MATCH expression for a vaporetto table.

    Japanese carries no whitespace, so quoting each whitespace-delimited run as
    a phrase (`_prepare_query`) made a whole question one phrase that only an
    identically worded passage matches — nothing at all, over labelled queries
    (before 1.5.0). Instead the question is segmented by the tokenizer that
    indexed the rows, its function words are removed, and the remaining
    segments are each quoted and joined with AND. Returns None when nothing
    remains: a question of only function words has no content to match.

    Quoting each segment keeps FTS5 operators inert, as before; ASCII " is
    still stripped."""
    cleaned = text.replace('"', " ")
    segments = [s for s in segment(cleaned) if s and s not in JAPANESE_STOP_SEGMENTS]
    if not segments:
        return None
    return " AND ".join(f'"{s}"' for s in segments)
