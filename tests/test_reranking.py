"""Tests for reranking: BaseReranker, SentenceTransformersReranker, get_reranker, CLI, API."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mrag.cli import app as cli_app
from mrag.config.project import load_project_config
from mrag.core.indexing.pipeline import run_index
from mrag.core.retrieval.base import RetrievalResult
from mrag.db.connection import find_db
from tests.test_indexing import FakeEmbeddingProvider, _fake_qdrant_client

runner = CliRunner()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _r(chunk_id: str, score: float, content: str = "sample content") -> RetrievalResult:
    return RetrievalResult(chunk_id=chunk_id, document_id="doc1", content=content, score=score)


def _fake_cross_encoder(scores: list[float]):
    """Return a mock CrossEncoder whose predict() returns the given scores."""
    mock = MagicMock()
    mock.predict.return_value = scores
    return mock


# ---------------------------------------------------------------------------
# SentenceTransformersReranker unit tests (CrossEncoder mocked)
# ---------------------------------------------------------------------------

class TestSentenceTransformersReranker:
    def _make_reranker(self, scores: list[float]):
        import mrag.core.reranking.sentence_transformers as mod
        with patch.object(mod, "CrossEncoder", return_value=_fake_cross_encoder(scores)):
            from mrag.core.reranking.sentence_transformers import SentenceTransformersReranker
            return SentenceTransformersReranker(model="dummy-model")

    def test_rerank_sorts_by_score_descending(self):
        reranker = self._make_reranker([0.2, 0.9, 0.5])
        results = [_r("c1", 0.8), _r("c2", 0.6), _r("c3", 0.7)]
        reranked = reranker.rerank("query", results)
        scores = [r.score for r in reranked]
        assert scores == sorted(scores, reverse=True)
        assert reranked[0].chunk_id == "c2"  # highest reranker score 0.9

    def test_rerank_preserves_content(self):
        reranker = self._make_reranker([0.7, 0.3])
        results = [_r("c1", 0.8, content="hello"), _r("c2", 0.6, content="world")]
        reranked = reranker.rerank("query", results)
        contents = {r.chunk_id: r.content for r in reranked}
        assert contents["c1"] == "hello"
        assert contents["c2"] == "world"

    def test_rerank_stores_retrieval_score_in_metadata(self):
        reranker = self._make_reranker([0.9])
        results = [_r("c1", 0.75)]
        reranked = reranker.rerank("query", results)
        assert reranked[0].metadata["retrieval_score"] == pytest.approx(0.75)

    def test_rerank_empty_returns_empty(self):
        reranker = self._make_reranker([])
        assert reranker.rerank("query", []) == []

    def test_rerank_score_is_cross_encoder_score(self):
        reranker = self._make_reranker([1.23])
        results = [_r("c1", 0.5)]
        reranked = reranker.rerank("query", results)
        assert reranked[0].score == pytest.approx(1.23)

    def test_import_error_on_missing_sentence_transformers(self):
        with patch.dict("sys.modules", {"sentence_transformers": None}):
            import importlib
            import mrag.core.reranking.sentence_transformers as mod
            importlib.reload(mod)
            with pytest.raises(ImportError, match="sentence-transformers"):
                mod.SentenceTransformersReranker(model="dummy")


# ---------------------------------------------------------------------------
# get_reranker factory
# ---------------------------------------------------------------------------

class TestGetReranker:
    def test_returns_sentence_transformers_reranker(self):
        import mrag.core.reranking.sentence_transformers as mod
        from mrag.config.profile import RerankConfig
        from mrag.core.reranking.base import BaseReranker
        from mrag.core.reranking import get_reranker

        config = RerankConfig(enabled=True, provider="sentence-transformers", model="dummy")
        with patch.object(mod, "CrossEncoder", return_value=_fake_cross_encoder([0.5])):
            reranker = get_reranker(config)
        assert isinstance(reranker, BaseReranker)

    def test_raises_on_unknown_provider(self):
        from mrag.config.profile import RerankConfig
        from mrag.core.reranking import get_reranker

        config = RerankConfig(enabled=True, provider="unknown-provider", model="m")
        with pytest.raises(ValueError, match="Unsupported reranker provider"):
            get_reranker(config)


# ---------------------------------------------------------------------------
# Fixture: indexed project
# ---------------------------------------------------------------------------

@pytest.fixture
def indexed_project(tmp_path: Path, sample_txt: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner.invoke(cli_app, ["init", "--name", "test-kb", "--non-interactive"], catch_exceptions=False)
    project_dir = tmp_path / "test-kb"
    monkeypatch.chdir(project_dir)
    runner.invoke(cli_app, ["add", str(sample_txt)], catch_exceptions=False)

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
        project_dir=project_dir,
        db_path=db_path,
        config=config,
        provider=provider,
        qdrant=qdrant,
    )


# ---------------------------------------------------------------------------
# CLI: --no-rerank
# ---------------------------------------------------------------------------

class TestSearchNoRerank:
    def test_no_rerank_flag_accepted(self, indexed_project):
        result = runner.invoke(
            cli_app,
            ["search", "Hello", "--strategy", "keyword", "--no-rerank"],
            catch_exceptions=False,
        )
        assert result.exit_code == 0

    def test_rerank_skipped_when_no_rerank_flag(self, indexed_project, monkeypatch):
        """With --no-rerank, get_reranker should never be called."""
        monkeypatch.chdir(indexed_project.project_dir)

        with patch("mrag.core.reranking.get_reranker") as mock_get_reranker:
            runner.invoke(
                cli_app,
                ["search", "Hello", "--strategy", "keyword", "--no-rerank"],
                catch_exceptions=False,
            )
        mock_get_reranker.assert_not_called()


# ---------------------------------------------------------------------------
# What the reranker reads: document name, heading path, content
# ---------------------------------------------------------------------------

class _RecordingReranker:
    """Keeps the passages it was given and returns them in reverse order."""

    def __init__(self):
        self.passages: list[str] = []

    def rerank(self, query, results):
        self.passages = [r.content for r in results]
        return list(reversed(results))


class TestRerankerPassage:
    @pytest.mark.parametrize(
        ("filename", "heading", "expected"),
        [
            ("Library rules.v2.md", "Loans > Renewal", "Library rules.v2\nLoans > Renewal\nbody"),
            ("Library rules.md", "", "Library rules\nbody"),
            ("README", None, "README\nbody"),
            ("貸出規則 2026.12.v2.md", "図書館 > 貸出", "貸出規則 2026.12.v2\n図書館 > 貸出\nbody"),
            ("none.md", None, "none\nbody"),
            (".md", "Loans", "Loans\nbody"),
            (".md", None, "body"),
            (" .txt", "  ", "body"),
            (None, "Loans", "Loans\nbody"),
            (None, None, "body"),
        ],
    )
    def test_passage(self, filename, heading, expected):
        from mrag.core.retrieval.runner import _reranker_passage

        result = _r("c1", 0.5, content="body")
        if heading is not None:
            result.metadata["heading_path_text"] = heading
        assert _reranker_passage(result, filename) == expected

    def test_results_keep_their_content_in_the_reranked_order(self, indexed_project):
        from mrag.core.retrieval.runner import rerank_results

        results = [_r("c1", 0.9, content="first"), _r("c2", 0.8, content="second")]
        for r in results:
            r.metadata["heading_path_text"] = "Loans"
        reranker = _RecordingReranker()
        reranked = rerank_results(reranker, "query", results, indexed_project.db_path)
        assert reranker.passages == ["Loans\nfirst", "Loans\nsecond"]
        assert [(r.chunk_id, r.content) for r in reranked] == [("c2", "second"), ("c1", "first")]
        assert [r.content for r in results] == ["first", "second"]  # the input is not changed

    def test_search_gives_the_reranker_the_document_name(self, indexed_project, sample_txt):
        reranker = _RecordingReranker()
        client = _make_api_client(indexed_project, reranker=reranker)
        with client:
            resp = client.post(
                "/api/v1/retrieve",
                json={"query": "Hello", "strategy": "keyword", "top_k": 3},
            )
        returned = resp.json()["results"]
        assert returned
        assert all(p.startswith(f"{sample_txt.stem}\n") for p in reranker.passages)
        assert not any(r["content"].startswith(f"{sample_txt.stem}\n") for r in returned)

    def test_eval_gives_the_reranker_the_document_name(
        self, indexed_project, sample_txt, monkeypatch
    ):
        from mrag.cli.eval import _run_search

        profile = indexed_project.project_dir / "profiles" / "default.yaml"
        text = profile.read_text(encoding="utf-8")
        before, after = text.split("\nrerank:", 1)
        profile.write_text(
            before + "\nrerank:" + after.replace("enabled: false", "enabled: true", 1),
            encoding="utf-8",
        )
        reranker = _RecordingReranker()
        monkeypatch.setattr("mrag.core.reranking.get_reranker", lambda config: reranker)
        results, _, reranked = _run_search(
            "Hello", "default", indexed_project.project_dir, indexed_project.config,
            3, "keyword", False,
        )
        assert reranked and results
        assert all(p.startswith(f"{sample_txt.stem}\n") for p in reranker.passages)
        assert not any(r.content.startswith(f"{sample_txt.stem}\n") for r in results)


# ---------------------------------------------------------------------------
# API: reranker in app.state
# ---------------------------------------------------------------------------

def _make_api_client(indexed_project, reranker=None):
    from mrag.api.app import create_app
    fastapi_app = create_app(
        project_dir=indexed_project.project_dir,
        profile_name="default",
        config=indexed_project.config,
        _embedding_provider=indexed_project.provider,
        _qdrant_client=indexed_project.qdrant,
        reranker=reranker,
    )
    return TestClient(fastapi_app)


class TestAPIReranking:
    def test_retrieve_reranked_false_when_no_reranker(self, indexed_project):
        client = _make_api_client(indexed_project, reranker=None)
        with client:
            resp = client.post(
                "/api/v1/retrieve",
                json={"query": "Hello", "strategy": "keyword", "top_k": 3},
            )
        assert resp.status_code == 200
        assert resp.json()["reranked"] is False

    def test_retrieve_reranked_true_when_reranker_present(self, indexed_project):
        mock_reranker = MagicMock()
        mock_reranker.rerank.side_effect = lambda query, results: results

        client = _make_api_client(indexed_project, reranker=mock_reranker)
        with client:
            resp = client.post(
                "/api/v1/retrieve",
                json={"query": "Hello", "strategy": "keyword", "top_k": 3},
            )
        assert resp.status_code == 200
        assert resp.json()["reranked"] is True
        mock_reranker.rerank.assert_called_once()

    def test_dify_retrieve_applies_reranker(self, indexed_project):
        mock_reranker = MagicMock()
        mock_reranker.rerank.side_effect = lambda query, results: results

        client = _make_api_client(indexed_project, reranker=mock_reranker)
        with client:
            resp = client.post(
                "/retrieval",
                json={
                    "knowledge_id": indexed_project.config.knowledge_id,
                    "query": "Hello",
                    "retrieval_setting": {"top_k": 3, "score_threshold": 0.0},
                },
            )
        assert resp.status_code == 200
        mock_reranker.rerank.assert_called_once()

    def test_dify_retrieve_skips_reranker_when_none(self, indexed_project):
        client = _make_api_client(indexed_project, reranker=None)
        with client:
            resp = client.post(
                "/retrieval",
                json={
                    "knowledge_id": indexed_project.config.knowledge_id,
                    "query": "Hello",
                    "retrieval_setting": {"top_k": 3, "score_threshold": 0.0},
                },
            )
        assert resp.status_code == 200
