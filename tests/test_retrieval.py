"""Tests for Phase 6: vector, keyword, fusion, hybrid retrieval, mrag search command."""
import sqlite3
import uuid
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from mrag.cli import app
from mrag.core.retrieval.base import RetrievalResult, fetch_chunks
from mrag.core.retrieval.fusion import rrf_fusion, weighted_fusion
from mrag.core.retrieval.hybrid import hybrid_search
from mrag.core.retrieval.keyword import keyword_search
from mrag.core.retrieval.parent_child import resolve_to_parent
from mrag.core.retrieval.vector import vector_search
from mrag.db.connection import find_db, open_connection
from tests.test_indexing import FakeEmbeddingProvider, _fake_qdrant_client

runner = CliRunner()


# ---------------------------------------------------------------------------
# Fixture: fully-indexed project
# ---------------------------------------------------------------------------

@pytest.fixture
def indexed_project(tmp_path: Path, sample_txt: Path, monkeypatch):
    """Init, add sample_txt, run index pipeline. Returns project info namespace."""
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "test-kb", "--non-interactive"], catch_exceptions=False)
    project_dir = tmp_path / "test-kb"
    monkeypatch.chdir(project_dir)
    runner.invoke(app, ["add", str(sample_txt)], catch_exceptions=False)

    from mrag.config.project import load_project_config
    from mrag.core.indexing.pipeline import run_index

    config = load_project_config(project_dir)
    provider = FakeEmbeddingProvider()
    qdrant = _fake_qdrant_client()

    run_index(
        project_dir=project_dir,
        config=config,
        profile_name="default",
        embedding_provider=provider,
        qdrant_client=qdrant,
    )

    db_path = find_db(project_dir)
    return SimpleNamespace(
        tmp_path=project_dir,
        db_path=db_path,
        config=config,
        provider=provider,
        qdrant=qdrant,
    )


# ---------------------------------------------------------------------------
# fetch_chunks helper
# ---------------------------------------------------------------------------

def test_fetch_chunks_empty(indexed_project):
    assert fetch_chunks(indexed_project.db_path, []) == {}


def test_fetch_chunks_returns_rows(indexed_project):
    conn = open_connection(indexed_project.db_path)
    row = conn.execute("SELECT id FROM chunks LIMIT 1").fetchone()
    conn.close()
    chunk_id = row["id"]

    result = fetch_chunks(indexed_project.db_path, [chunk_id])
    assert chunk_id in result
    assert "content" in result[chunk_id]


def test_fetch_chunks_unknown_id(indexed_project):
    result = fetch_chunks(indexed_project.db_path, ["nonexistent-id"])
    assert result == {}


# ---------------------------------------------------------------------------
# 6-2: Keyword Retrieval
# ---------------------------------------------------------------------------

def test_keyword_search_returns_results(indexed_project):
    results = keyword_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        top_k=5,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert len(results) >= 1
    assert all(isinstance(r, RetrievalResult) for r in results)
    assert all(r.score > 0 for r in results)


def test_keyword_search_content_contains_query(indexed_project):
    results = keyword_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert any("Hello" in r.content for r in results)


def test_keyword_search_no_match(indexed_project):
    results = keyword_search(
        query_text="xyznonexistentterm",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert results == []


def test_keyword_search_wrong_profile(indexed_project):
    """Searching with a non-existent profile must return empty."""
    results = keyword_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="nonexistent-profile",
        db_path=indexed_project.db_path,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert results == []


def test_keyword_search_result_has_document_id(indexed_project):
    results = keyword_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert results[0].document_id != ""


# ---------------------------------------------------------------------------
# 6-2b: _prepare_query — FTS5 operator sanitization (BUGREPORT_fts5_special_chars)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_percent_is_safe(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    assert _prepare_query("test 50%", tokenizer) == '"test" "50%"'


@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_operators_are_neutralized(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    out = _prepare_query("a*b(c)d:e^f~g!h-i/j\\k%l", tokenizer)
    assert out == '"a*b(c)d:e^f~g!h-i/j\\k%l"'


@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_space_separated_is_and(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    assert _prepare_query("error handling retry", tokenizer) == '"error" "handling" "retry"'


@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_continuous_japanese_is_single_token(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    assert _prepare_query("熱電対の基本仕様", tokenizer) == '"熱電対の基本仕様"'


@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_strips_ascii_double_quotes(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    assert _prepare_query('"exact phrase"', tokenizer) == '"exact" "phrase"'


@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_unbalanced_quote_does_not_raise(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    assert _prepare_query('test "phrase', tokenizer) == '"test" "phrase"'


@pytest.mark.parametrize("tokenizer", ["vaporetto", "trigram"])
def test_prepare_query_empty_returns_input(tokenizer):
    from mrag.core.retrieval.keyword import _prepare_query
    assert _prepare_query("", tokenizer) == ""
    assert _prepare_query("   ", tokenizer) == "   "


def test_keyword_search_with_percent_does_not_crash(indexed_project):
    """Regression: queries with '%' must not raise FTS5 syntax errors."""
    results = keyword_search(
        query_text="Hello 50%",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert isinstance(results, list)


def test_keyword_search_with_operators_does_not_crash(indexed_project):
    """Regression: queries with FTS5 operator characters must not crash."""
    results = keyword_search(
        query_text="a*b(c):d^e~f!g/h\\i%j",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert isinstance(results, list)


# ---------------------------------------------------------------------------
# 6-1: Vector Retrieval (mocked Qdrant)
# ---------------------------------------------------------------------------

def _qdrant_hit(chunk_id: str, document_id: str, score: float = 0.95) -> MagicMock:
    hit = MagicMock()
    hit.id = str(uuid.uuid4())
    hit.score = score
    hit.payload = {
        "chunk_id": chunk_id,
        "document_id": document_id,
        "profile_name": "default",
    }
    return hit


def test_vector_search_returns_results(indexed_project):
    conn = open_connection(indexed_project.db_path)
    row = conn.execute("SELECT id, document_id FROM chunks LIMIT 1").fetchone()
    conn.close()

    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = [
        _qdrant_hit(row["id"], row["document_id"], score=0.92)
    ]

    results = vector_search(
        query_text="test query",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        embedding_provider=indexed_project.provider,
        qdrant_client=mock_qdrant,
        col_name="mrag_test_col",
        top_k=5,
    )

    assert len(results) == 1
    assert results[0].chunk_id == row["id"]
    assert results[0].score == pytest.approx(0.92)
    assert results[0].content != ""


def test_vector_search_empty_when_qdrant_returns_nothing(indexed_project):
    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = []

    results = vector_search(
        query_text="test",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        embedding_provider=indexed_project.provider,
        qdrant_client=mock_qdrant,
        col_name="mrag_test_col",
        top_k=5,
    )
    assert results == []


def test_vector_search_unknown_chunk_id_filtered(indexed_project):
    """If Qdrant returns a chunk_id not in DB, it must be excluded from results."""
    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = [
        _qdrant_hit("unknown-chunk-id", "doc1", score=0.99)
    ]

    results = vector_search(
        query_text="test",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        embedding_provider=indexed_project.provider,
        qdrant_client=mock_qdrant,
        col_name="mrag_test_col",
    )
    assert results == []


# ---------------------------------------------------------------------------
# top_k resolution
#
# The profile's retrieval.top_k is the final result count. Entry points pass
# None when the caller did not ask for a specific count — a fixed default in a
# CLI parser or request model would always win over the profile, pinning every
# search to that number no matter what the profile says.
# ---------------------------------------------------------------------------

def _set_profile_top_k(project_dir: Path, top_k: int) -> None:
    import yaml

    path = project_dir / "profiles" / "default.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["retrieval"]["top_k"] = top_k
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_run_retrieval_unset_top_k_uses_profile(indexed_project):
    from mrag.core.retrieval.runner import run_retrieval

    _set_profile_top_k(indexed_project.tmp_path, 11)
    run = run_retrieval(
        query="hello",
        project_dir=indexed_project.tmp_path,
        config=indexed_project.config,
        strategy="keyword",
    )
    assert run.requested_top_k == 11
    assert run.retrieval_top_k == 11


def test_run_retrieval_explicit_top_k_overrides_profile(indexed_project):
    from mrag.core.retrieval.runner import run_retrieval

    _set_profile_top_k(indexed_project.tmp_path, 11)
    run = run_retrieval(
        query="hello",
        project_dir=indexed_project.tmp_path,
        config=indexed_project.config,
        strategy="keyword",
        top_k=3,
    )
    assert run.requested_top_k == 3
    assert run.retrieval_top_k == 3


def test_search_cli_without_top_k_defers_to_profile(indexed_project, monkeypatch):
    """`mrag search` must not substitute a parser default for the profile value."""
    # `mrag.cli` re-exports the `search` function, shadowing the submodule name.
    search_module = import_module("mrag.cli.search")

    captured = {}

    def fake_run_retrieval(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(strategy="keyword", results=[], reranked=False, keyword_arm=None)

    monkeypatch.setattr(search_module, "run_retrieval", fake_run_retrieval)
    result = runner.invoke(app, ["search", "hello"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert captured["top_k"] is None


def test_search_cli_explicit_top_k_is_passed_through(indexed_project, monkeypatch):
    # `mrag.cli` re-exports the `search` function, shadowing the submodule name.
    search_module = import_module("mrag.cli.search")

    captured = {}

    def fake_run_retrieval(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(strategy="keyword", results=[], reranked=False, keyword_arm=None)

    monkeypatch.setattr(search_module, "run_retrieval", fake_run_retrieval)
    result = runner.invoke(app, ["search", "hello", "--top-k", "3"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert captured["top_k"] == 3


def test_search_cli_returns_profile_top_k_results(indexed_project):
    """End to end: the profile count reaches the result set, not a fixed 5."""
    import json as json_module

    _set_profile_top_k(indexed_project.tmp_path, 2)
    result = runner.invoke(
        app, ["search", "hello", "--strategy", "keyword", "--json"], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    payload = json_module.loads(result.stdout)
    assert payload["result_count"] <= 2


# ---------------------------------------------------------------------------
# 6-3: Fusion
# ---------------------------------------------------------------------------

def _r(chunk_id: str, score: float, content: str = "c", document_id: str = "d") -> RetrievalResult:
    return RetrievalResult(chunk_id=chunk_id, document_id=document_id, content=content, score=score)


def _single_list_tops() -> list[list[RetrievalResult]]:
    """Each list's top hit appears in that list only, so the two tie exactly.

    The keyword-side top hit is from a document the vector-side list also
    returned (its second hit); the vector-side top hit's document appears in
    no other list. Arrival order, and the chunk IDs, would both put the
    vector-side hit first.
    """
    vector = [_r("aa-vector-only", 0.9, document_id="doc-vector"),
              _r("bb-vector-second", 0.8, document_id="doc-both")]
    keyword = [_r("zz-keyword-best", 7.0, document_id="doc-both")]
    return [vector, keyword]


class TestRrfFusion:
    def test_empty_lists(self):
        assert rrf_fusion([]) == []
        assert rrf_fusion([[]]) == []

    def test_single_list(self):
        results = rrf_fusion([[_r("c1", 0.9), _r("c2", 0.5)]])
        # c1 is rank-0 → higher RRF score
        assert results[0].chunk_id == "c1"
        assert results[1].chunk_id == "c2"

    def test_higher_ranked_wins(self):
        list_a = [_r("c1", 0.9), _r("c2", 0.5)]
        list_b = [_r("c2", 0.8), _r("c3", 0.7)]
        fused = rrf_fusion([list_a, list_b])
        chunk_ids = [r.chunk_id for r in fused]
        # c2 appears in both lists → should score well
        assert "c2" in chunk_ids

    def test_chunk_in_both_lists_outranks_chunk_in_one(self):
        # c_both appears rank-0 in both lists; c_solo only in list_a at rank-0
        list_a = [_r("c_both", 0.9), _r("c_solo", 0.8)]
        list_b = [_r("c_both", 0.7), _r("c_other", 0.6)]
        fused = rrf_fusion([list_a, list_b])
        assert fused[0].chunk_id == "c_both"

    def test_rrf_scores_are_positive(self):
        fused = rrf_fusion([[_r("c1", 0.9)], [_r("c2", 0.5)]])
        assert all(r.score > 0 for r in fused)

    def test_rrf_preserves_content(self):
        fused = rrf_fusion([[_r("c1", 0.9, content="hello")]])
        assert fused[0].content == "hello"

    def test_rrf_deduplicates_chunk_ids(self):
        list_a = [_r("c1", 0.9)]
        list_b = [_r("c1", 0.8)]
        fused = rrf_fusion([list_a, list_b])
        ids = [r.chunk_id for r in fused]
        assert ids.count("c1") == 1

    def test_a_tie_goes_to_the_document_both_lists_returned(self):
        fused = rrf_fusion(_single_list_tops())
        assert fused[0].score == fused[1].score
        assert [r.chunk_id for r in fused] == ["zz-keyword-best", "aa-vector-only", "bb-vector-second"]

    def test_a_tie_the_lists_agree_on_equally_keeps_arrival_order(self):
        # Swapped places: both chunks are in both lists, so both documents were
        # returned by both, and the chunk seen first walking the lists leads.
        # The IDs are chosen to sort the other way round.
        list_a = [_r("zeta", 0.9, document_id="d1"), _r("alpha", 0.8, document_id="d2")]
        list_b = [_r("alpha", 7.0, document_id="d2"), _r("zeta", 6.0, document_id="d1")]
        fused = rrf_fusion([list_a, list_b])
        assert fused[0].score == fused[1].score
        assert [r.chunk_id for r in fused] == ["zeta", "alpha"]


class TestWeightedFusion:
    def test_empty_lists(self):
        assert weighted_fusion([]) == []

    def test_single_list(self):
        results = weighted_fusion([[_r("c1", 0.9), _r("c2", 0.1)]])
        assert results[0].chunk_id == "c1"

    def test_equal_weights(self):
        list_a = [_r("c1", 1.0), _r("c2", 0.0)]
        list_b = [_r("c2", 1.0), _r("c1", 0.0)]
        fused = weighted_fusion([list_a, list_b], weights=[0.5, 0.5])
        # Both c1 and c2 share equal normalized total
        scores = {r.chunk_id: r.score for r in fused}
        assert abs(scores["c1"] - scores["c2"]) < 1e-9

    def test_a_tie_goes_to_the_document_both_lists_returned(self):
        # Each list's best normalizes to 1.0, so with even weights both tops
        # score 0.5: the same structural tie as under RRF.
        fused = weighted_fusion(_single_list_tops())
        assert fused[0].score == fused[1].score
        assert [r.chunk_id for r in fused][:2] == ["zz-keyword-best", "aa-vector-only"]

    def test_weighted_respects_weights(self):
        # list_a heavily weighted; c1 is top in list_a
        list_a = [_r("c1", 1.0), _r("c2", 0.0)]
        list_b = [_r("c2", 1.0), _r("c1", 0.0)]
        fused = weighted_fusion([list_a, list_b], weights=[0.9, 0.1])
        assert fused[0].chunk_id == "c1"


# ---------------------------------------------------------------------------
# 6-4: Hybrid Retrieval
# ---------------------------------------------------------------------------

def test_hybrid_search_combines_results(indexed_project):
    conn = open_connection(indexed_project.db_path)
    row = conn.execute("SELECT id, document_id FROM chunks LIMIT 1").fetchone()
    conn.close()

    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = [
        _qdrant_hit(row["id"], row["document_id"], score=0.9)
    ]

    results = hybrid_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        embedding_provider=indexed_project.provider,
        qdrant_client=mock_qdrant,
        col_name="mrag_test_col",
        dense_top_k=10,
        keyword_top_k=10,
        top_k=5,
        fusion="rrf",
        tokenizer=indexed_project.config.fts_tokenizer,
    )

    assert len(results) >= 1
    assert all(r.score > 0 for r in results)


def test_hybrid_search_top_k_respected(indexed_project):
    conn = open_connection(indexed_project.db_path)
    rows = conn.execute("SELECT id, document_id FROM chunks").fetchall()
    conn.close()

    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = [
        _qdrant_hit(r["id"], r["document_id"], score=0.9 - i * 0.01)
        for i, r in enumerate(rows)
    ]

    results = hybrid_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        embedding_provider=indexed_project.provider,
        qdrant_client=mock_qdrant,
        col_name="mrag_test_col",
        top_k=1,
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert len(results) <= 1


def test_hybrid_weighted_fusion(indexed_project):
    conn = open_connection(indexed_project.db_path)
    row = conn.execute("SELECT id, document_id FROM chunks LIMIT 1").fetchone()
    conn.close()

    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = [
        _qdrant_hit(row["id"], row["document_id"], score=0.9)
    ]

    results = hybrid_search(
        query_text="Hello",
        knowledge_id=indexed_project.config.knowledge_id,
        profile_name="default",
        db_path=indexed_project.db_path,
        embedding_provider=indexed_project.provider,
        qdrant_client=mock_qdrant,
        col_name="mrag_test_col",
        fusion="weighted",
        tokenizer=indexed_project.config.fts_tokenizer,
    )
    assert len(results) >= 1


# ---------------------------------------------------------------------------
# 6-5: Parent-Child resolution
# ---------------------------------------------------------------------------

def test_resolve_to_parent_no_op_for_regular_chunks(indexed_project):
    """MVP: all chunks have parent_chunk_id=NULL → resolve_to_parent is a no-op."""
    conn = open_connection(indexed_project.db_path)
    rows = conn.execute("SELECT id, document_id, content FROM chunks").fetchall()
    conn.close()

    results = [
        RetrievalResult(chunk_id=r["id"], document_id=r["document_id"],
                        content=r["content"], score=0.9)
        for r in rows
    ]
    resolved = resolve_to_parent(results, indexed_project.db_path)
    assert len(resolved) == len(results)
    for orig, res in zip(results, resolved):
        assert res.chunk_id == orig.chunk_id
        assert res.content == orig.content


def test_resolve_to_parent_replaces_content(indexed_project):
    """Manually create a parent-child pair and verify resolution."""
    db_path = indexed_project.db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")

    # Get an existing document_id
    doc_id = conn.execute("SELECT id FROM documents LIMIT 1").fetchone()[0]
    now = "2026-01-01T00:00:00+00:00"
    kb = indexed_project.config.knowledge_id

    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())

    conn.execute(
        "INSERT INTO chunks (id, knowledge_id, document_id, profile_name, chunk_type, "
        "chunk_index, content, source_format, char_count, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (parent_id, kb, doc_id, "default", "parent", 0, "parent content", "text", 14, now, now),
    )
    conn.execute(
        "INSERT INTO chunks (id, knowledge_id, document_id, profile_name, parent_chunk_id, "
        "chunk_type, chunk_index, content, source_format, char_count, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (child_id, kb, doc_id, "default", parent_id, "child", 0, "child content", "text", 13, now, now),
    )
    conn.commit()
    conn.close()

    child_result = RetrievalResult(chunk_id=child_id, document_id=doc_id,
                                   content="child content", score=0.9)
    resolved = resolve_to_parent([child_result], db_path)

    assert len(resolved) == 1
    assert resolved[0].chunk_id == parent_id
    assert resolved[0].content == "parent content"


def test_resolve_to_parent_deduplicates(indexed_project):
    """Two children of the same parent should collapse into one result."""
    db_path = indexed_project.db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")

    doc_id = conn.execute("SELECT id FROM documents LIMIT 1").fetchone()[0]
    now = "2026-01-01T00:00:00+00:00"
    kb = indexed_project.config.knowledge_id

    parent_id = str(uuid.uuid4())
    child1_id = str(uuid.uuid4())
    child2_id = str(uuid.uuid4())

    conn.execute(
        "INSERT INTO chunks (id, knowledge_id, document_id, profile_name, chunk_type, "
        "chunk_index, content, source_format, char_count, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (parent_id, kb, doc_id, "default", "parent", 0, "parent body", "text", 11, now, now),
    )
    for i, cid in enumerate([child1_id, child2_id]):
        conn.execute(
            "INSERT INTO chunks (id, knowledge_id, document_id, profile_name, parent_chunk_id, "
            "chunk_type, chunk_index, content, source_format, char_count, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, kb, doc_id, "default", parent_id, "child", i, f"child {i}", "text", 7, now, now),
        )
    conn.commit()
    conn.close()

    results = [
        RetrievalResult(chunk_id=child1_id, document_id=doc_id, content="child 0", score=0.95),
        RetrievalResult(chunk_id=child2_id, document_id=doc_id, content="child 1", score=0.90),
    ]
    resolved = resolve_to_parent(results, db_path)
    assert len(resolved) == 1
    assert resolved[0].chunk_id == parent_id


def test_resolve_to_parent_sets_retrieved_child_id(indexed_project):
    """resolved result must carry retrieved_child_id in metadata."""
    db_path = indexed_project.db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")

    doc_id = conn.execute("SELECT id FROM documents LIMIT 1").fetchone()[0]
    now = "2026-01-01T00:00:00+00:00"
    kb = indexed_project.config.knowledge_id

    parent_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())

    conn.execute(
        "INSERT INTO chunks (id, knowledge_id, document_id, profile_name, chunk_type, "
        "chunk_index, content, source_format, char_count, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (parent_id, kb, doc_id, "default", "parent", 0, "parent body", "text", 11, now, now),
    )
    conn.execute(
        "INSERT INTO chunks (id, knowledge_id, document_id, profile_name, parent_chunk_id, "
        "chunk_type, chunk_index, content, source_format, char_count, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (child_id, kb, doc_id, "default", parent_id, "child", 1, "child body", "text", 10, now, now),
    )
    conn.commit()
    conn.close()

    results = [RetrievalResult(chunk_id=child_id, document_id=doc_id, content="child body", score=0.9)]
    resolved = resolve_to_parent(results, db_path)

    assert resolved[0].metadata.get("retrieved_child_id") == child_id
    assert resolved[0].metadata.get("retrieval_mode") == "parent_child"


def test_resolve_to_parent_empty_input(indexed_project):
    resolved = resolve_to_parent([], indexed_project.db_path)
    assert resolved == []


# ---------------------------------------------------------------------------
# 6-6: mrag search CLI
# ---------------------------------------------------------------------------

def test_search_command_keyword(indexed_project):
    result = runner.invoke(
        app, ["search", "Hello", "--strategy", "keyword", "--top-k", "5"],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    # Should find something from sample_txt ("Hello, world!")
    assert result.output.strip() != ""
    assert "No results found" not in result.output


def test_search_command_keyword_no_results(indexed_project):
    result = runner.invoke(
        app, ["search", "xyznonexistentterm", "--strategy", "keyword"],
        catch_exceptions=False,
    )
    assert result.exit_code == 0
    assert "No results found" in result.output


def test_search_command_hybrid_with_mock(indexed_project, monkeypatch):
    """Hybrid search with mocked Ollama and Qdrant."""
    from unittest.mock import patch

    conn = open_connection(indexed_project.db_path)
    row = conn.execute("SELECT id, document_id FROM chunks LIMIT 1").fetchone()
    conn.close()

    mock_qdrant = MagicMock()
    mock_qdrant.query_points.return_value.points = [
        _qdrant_hit(row["id"], row["document_id"], score=0.88)
    ]

    fake_provider = FakeEmbeddingProvider()

    with patch(
        "mrag.core.retrieval.runner.OllamaEmbeddingProvider",
        return_value=fake_provider,
    ), patch("mrag.core.retrieval.runner.make_client", return_value=mock_qdrant):
        result = runner.invoke(
            app, ["search", "Hello", "--strategy", "hybrid", "--top-k", "3"],
            catch_exceptions=False,
        )

    assert result.exit_code == 0, result.output
    assert "No results found" not in result.output


def test_search_command_without_init_exits_nonzero(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["search", "query"])
    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# 1.5.0: vaporetto queries are segmented, function words dropped, segments ANDed
# ---------------------------------------------------------------------------

def _fake_segmenter(text: str) -> list[str]:
    """Stands in for vaporetto_split: cuts on spaces and on a fixed set of
    Japanese boundaries so the shape of the expression can be asserted."""
    segmented = (
        text.replace("熱電対", "熱電 対 ").replace("モジュール", "モジュール ")
        .replace("の", " の ").replace("測定範囲", "測定 範囲").replace("は何ですか", " は 何 です か")
    )
    return segmented.split()


def test_segmented_query_ands_content_segments_of_an_unspaced_question():
    from mrag.core.retrieval.keyword import _prepare_segmented_query

    assert (
        _prepare_segmented_query("熱電対モジュールの測定範囲は何ですか", _fake_segmenter)
        == '"熱電" AND "対" AND "モジュール" AND "測定" AND "範囲"'
    )


def test_segmented_query_of_only_function_words_builds_nothing():
    from mrag.core.retrieval.keyword import _prepare_segmented_query

    assert _prepare_segmented_query("のは何ですか", _fake_segmenter) is None
    assert _prepare_segmented_query("", _fake_segmenter) is None


def test_segmented_query_keeps_operators_inert_and_strips_quotes():
    from mrag.core.retrieval.keyword import _prepare_segmented_query

    assert _prepare_segmented_query('"a*b" c:d', lambda t: t.split()) == '"a*b" AND "c:d"'


def test_vaporetto_keyword_search_binds_the_segmented_expression(tmp_path, monkeypatch):
    # The real table is built with trigram so this runs without the extension;
    # the segmenter is faked, and the search must bind "Hello" AND "test" —
    # the row carrying only one of them must not come back.
    import mrag.core.retrieval.keyword as keyword
    from mrag.db.migrate import apply_schema

    db_path = tmp_path / "mrag.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    apply_schema(conn, tokenizer="trigram")
    conn.execute(
        "INSERT INTO fts_chunks (content, knowledge_id, profile_name, chunk_id, document_id) "
        "VALUES ('Hello world, a test document', 'kb', 'default', 'chunk-both', 'doc-1'), "
        "('Hello world only', 'kb', 'default', 'chunk-one', 'doc-1')"
    )
    conn.commit()
    def open_trigram(_path, _tokenizer):
        opened = sqlite3.connect(str(db_path))
        opened.row_factory = sqlite3.Row
        return opened

    monkeypatch.setattr(keyword, "open_fts_connection", open_trigram)
    monkeypatch.setattr(keyword, "_vaporetto_segments", lambda _conn, text: ["Hello", "test"])
    monkeypatch.setattr(keyword, "fetch_chunks", lambda _db, ids: {i: {"content": i} for i in ids})
    monkeypatch.setattr(keyword, "fetch_chunk_metadata", lambda _db, ids: {})

    results = keyword.keyword_search("Hello test", "kb", "default", db_path, top_k=10, tokenizer="vaporetto")

    assert [r.chunk_id for r in results] == ["chunk-both"]


def test_vaporetto_keyword_search_answers_a_function_word_question_with_nothing(tmp_path, monkeypatch):
    import mrag.core.retrieval.keyword as keyword

    opened = []
    monkeypatch.setattr(keyword, "open_fts_connection", lambda _path, _tokenizer: opened.append(1) or MagicMock())
    monkeypatch.setattr(keyword, "_vaporetto_segments", lambda _conn, text: ["の", "は", "何", "です", "か"])

    assert keyword.keyword_search("のは何ですか", "kb", "default", tmp_path / "x.db", tokenizer="vaporetto") == []
    assert opened == [1], "the connection is opened once and closed; no MATCH is run"


def test_vaporetto_keyword_searches_share_one_connection_and_one_thread(tmp_path, monkeypatch):
    # The extension builds its segmentation model per connection (the FTS5
    # tokenizer) and per thread (`vaporetto_split`), about 2.6 s each, so a
    # search that opened a connection on the calling thread paid both on every
    # API request (1.6.2). Whichever thread asks, the search runs on one
    # thread, over one connection opened once.
    import threading
    import mrag.core.retrieval.keyword as keyword

    opened = []
    segmented_on = []

    def open_once(_path, _tokenizer):
        opened.append(threading.get_ident())
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = None
        connection.execute.return_value.fetchall.return_value = []
        return connection

    monkeypatch.setattr(keyword, "open_fts_connection", open_once)
    # Searching another catalog first: the held connection follows the catalog
    # last searched, so this one is closed and the one under test opened.
    keyword._HELD.run(tmp_path / "other.db", "vaporetto", lambda _conn: None)
    opened.clear()

    monkeypatch.setattr(
        keyword, "_vaporetto_segments",
        lambda _conn, text: segmented_on.append(threading.get_ident()) or ["Hello"],
    )
    db_path = tmp_path / "held.db"

    asked_from = []

    def search():
        asked_from.append(threading.get_ident())
        return keyword.keyword_search("Hello", "kb", "default", db_path, tokenizer="vaporetto")

    assert search() == []
    worker = threading.Thread(target=lambda: asked_from.append(("result", search())))
    worker.start()
    worker.join()

    assert len(opened) == 1, "the connection is opened once for the process"
    assert len(segmented_on) == 2 and len(set(segmented_on)) == 1, "every search ran on one thread"
    assert segmented_on[0] == opened[0], "the connection was opened on that thread"
    callers = [item for item in asked_from if not isinstance(item, tuple)]
    assert len(callers) == 2 and segmented_on[0] not in callers, "and it is neither caller's thread"

    # A trigram search still opens a connection per call, on the caller's thread.
    monkeypatch.setattr(keyword, "_prepare_query", lambda text, tokenizer: '"Hello"')
    keyword.keyword_search("Hello", "kb", "default", db_path, tokenizer="trigram")
    keyword.keyword_search("Hello", "kb", "default", db_path, tokenizer="trigram")
    assert opened[1:] == [threading.get_ident(), threading.get_ident()]


def test_an_apsw_keyword_connection_is_closed_after_every_search(tmp_path, monkeypatch):
    # An apsw connection is a second SQLite beside the process's sqlite3
    # connections; held, it stops seeing commits on POSIX (1.6.2). It is opened
    # per search, still on the one keyword thread.
    import threading
    import mrag.core.retrieval.keyword as keyword
    from mrag.db.apsw_compat import ApswConnection

    events = []

    class FakeApsw(ApswConnection):
        def __init__(self):
            events.append(("open", threading.get_ident()))

        def execute(self, sql, params=()):
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)

        def close(self):
            events.append(("close", threading.get_ident()))

    monkeypatch.setattr(keyword, "open_fts_connection", lambda _path, _tokenizer: FakeApsw())
    monkeypatch.setattr(keyword, "_vaporetto_segments", lambda _conn, text: ["Hello"])
    db_path = tmp_path / "apsw.db"

    assert keyword.keyword_search("Hello", "kb", "default", db_path, tokenizer="vaporetto") == []
    assert keyword.keyword_search("Hello", "kb", "default", db_path, tokenizer="vaporetto") == []

    assert [kind for kind, _ in events] == ["open", "close", "open", "close"]
    assert len({thread for _, thread in events}) == 1
    assert events[0][1] != threading.get_ident()


def test_a_keyword_connection_that_failed_to_open_is_opened_again(tmp_path, monkeypatch):
    import mrag.core.retrieval.keyword as keyword
    from mrag.db.connection import VaporettoDependencyError

    attempts = []

    def open_second_time(_path, _tokenizer):
        attempts.append(1)
        if len(attempts) == 1:
            raise VaporettoDependencyError("simulated")
        connection = MagicMock()
        connection.execute.return_value.fetchall.return_value = []
        return connection

    # Hold one catalog, then fail to open another: the held connection is
    # closed by the switch, so a search of the first must open it again
    # rather than run on the connection it no longer has.
    first = tmp_path / "first.db"
    monkeypatch.setattr(keyword, "open_fts_connection", lambda _path, _tokenizer: MagicMock())
    keyword._HELD.run(first, "vaporetto", lambda _conn: None)
    monkeypatch.setattr(keyword, "open_fts_connection", open_second_time)
    monkeypatch.setattr(keyword, "_vaporetto_segments", lambda _conn, text: ["Hello"])

    with pytest.raises(VaporettoDependencyError):
        keyword.keyword_search("Hello", "kb", "default", tmp_path / "second.db", tokenizer="vaporetto")
    assert keyword.keyword_search("Hello", "kb", "default", first, tokenizer="vaporetto") == []
    assert len(attempts) == 2


def _vaporetto_library():
    from mrag.db.tokenizer import VaporettoLibraryAmbiguityError, find_vaporetto_lib

    try:
        lib = find_vaporetto_lib()
    except VaporettoLibraryAmbiguityError:
        lib = None
    if lib is None:
        pytest.skip("the sqlite-vaporetto library is not installed")
    return lib


_COMMIT_FROM_ANOTHER_PROCESS = """
import sys
from mrag.db.connection import open_fts_connection
conn = open_fts_connection(sys.argv[1], "vaporetto")
with conn:
    conn.execute("INSERT INTO t VALUES (?)", (sys.argv[2],))
conn.close()
"""


@pytest.mark.parametrize("runtime", ["sqlite3", "apsw"])
def test_a_vaporetto_search_sees_what_is_committed_after_it(tmp_path, monkeypatch, runtime):
    # 1.6.2: a held apsw connection stopped seeing commits once a sqlite3
    # connection of the same process closed — that SQLite took itself for the
    # last connection and deleted the WAL files. Whichever SQLite runs the
    # extension, a later search sees an index's commits from this process
    # (written as an index writes: the FTS rows, then the catalog through
    # plain sqlite3) and from another one.
    import subprocess
    import sys
    import mrag.core.retrieval.keyword as keyword
    import mrag.db.connection as connection

    lib = _vaporetto_library()
    if runtime == "apsw":
        pytest.importorskip("apsw")
    elif not connection._sqlite3_loads(lib):
        pytest.skip("this interpreter's sqlite3 cannot load the extension")
    monkeypatch.setattr(connection, "_vaporetto_runtimes", {str(lib): runtime})
    db_path = tmp_path / "mrag.db"

    conn = connection.open_fts_connection(db_path, "vaporetto")
    with conn:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(body, tokenize='vaporetto')")
        conn.execute("CREATE TABLE catalog(x)")
        conn.execute("INSERT INTO t VALUES ('りんごの収穫')")
    conn.close()

    def matches():
        return keyword._HELD.run(
            db_path, "vaporetto",
            lambda held: held.execute("SELECT count(*) FROM t WHERE t MATCH 'りんご'").fetchone()[0],
        )

    assert matches() == 1

    conn = connection.open_fts_connection(db_path, "vaporetto")
    with conn:
        conn.execute("INSERT INTO t VALUES ('りんご農家')")
    conn.close()
    catalog = open_connection(db_path)
    catalog.execute("INSERT INTO catalog VALUES (1)")
    catalog.commit()
    catalog.close()
    assert matches() == 2

    subprocess.run(
        [sys.executable, "-c", _COMMIT_FROM_ANOTHER_PROCESS, str(db_path), "秋のりんご"],
        check=True, cwd=Path(__file__).resolve().parent.parent,
    )
    assert matches() == 3
