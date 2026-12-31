"""Tests for Phase 4: embedding provider, cache, and Qdrant client."""
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from mrag.core.embedding.base import BaseEmbeddingProvider
from mrag.core.embedding.ollama import (
    OllamaEmbeddingProvider,
    _normalize,
    _validate_embed_response,
)
from mrag.core.embedding.cache import (
    EmbeddingCache,
    EmbeddingCacheCorruptionError,
    _cache_key,
)
from mrag.db.qdrant import (
    collection_name,
    normalize_name,
    ensure_collection,
    upsert_points,
    search,
    delete_points,
)
from qdrant_client.models import Distance, HnswConfigDiff, SearchParams, VectorParams
from mrag.db.migrate import apply_schema


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_embed_response(texts: list[str], dim: int = 4) -> dict:
    return {"embeddings": [[float(i)] * dim for i in range(len(texts))]}


def _make_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "mrag.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    apply_schema(conn)
    conn.commit()
    conn.close()
    return db_path


# ---------------------------------------------------------------------------
# OllamaEmbeddingProvider — unit tests (mocked HTTP)
# ---------------------------------------------------------------------------

class TestOllamaEmbeddingProvider:
    def _provider(self) -> OllamaEmbeddingProvider:
        return OllamaEmbeddingProvider(model="nomic-embed-text", endpoint="http://localhost:11434")

    def test_is_base_provider(self):
        assert isinstance(self._provider(), BaseEmbeddingProvider)

    def test_embed_returns_vectors(self):
        prov = self._provider()
        fake_resp = MagicMock()
        fake_resp.json.return_value = _fake_embed_response(["hello", "world"], dim=4)
        fake_resp.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=fake_resp):
            result = prov.embed(["hello", "world"])

        assert len(result) == 2
        assert len(result[0]) == 4

    def test_embed_empty_returns_empty(self):
        prov = self._provider()
        assert prov.embed([]) == []

    def test_input_limit_sends_ctx_and_physical_batch_together(self):
        payloads = []

        def fake_post(endpoint, path, payload, **kwargs):
            payloads.append(payload)
            return {"embeddings": [[1.0, 2.0]]}

        with patch("mrag.core.embedding.ollama.ollama_post", side_effect=fake_post):
            self._provider().embed(["short"])
            OllamaEmbeddingProvider("bge-m3", max_input_tokens=8192).embed(["long"])
        assert "options" not in payloads[0]
        assert payloads[1]["options"] == {"num_ctx": 8192, "num_batch": 8192}

    def test_dimension_set_after_embed(self):
        prov = self._provider()
        fake_resp = MagicMock()
        fake_resp.json.return_value = _fake_embed_response(["hi"], dim=768)
        fake_resp.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=fake_resp):
            prov.embed(["hi"])

        assert prov.get_dimension() == 768

    def test_get_dimension_raises_before_embed(self):
        prov = self._provider()
        with pytest.raises(RuntimeError, match="Dimension unknown"):
            prov.get_dimension()

    def test_get_model_id_format(self):
        prov = self._provider()
        fake_resp = MagicMock()
        fake_resp.json.return_value = _fake_embed_response(["x"], dim=768)
        fake_resp.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=fake_resp):
            prov.embed(["x"])

        model_id = prov.get_model_id()
        assert model_id == "ollama:nomic-embed-text:768:v1"

    def test_get_normalized_name(self):
        prov = OllamaEmbeddingProvider(model="nomic-embed-text")
        assert prov.get_normalized_name() == "nomic_embed_text"

    def test_batch_splitting(self):
        """Texts exceeding batch_size must be sent in multiple POST requests."""
        prov = OllamaEmbeddingProvider(model="nomic-embed-text", batch_size=2)
        texts = ["a", "b", "c", "d", "e"]

        call_count = 0

        def fake_post(url, **kwargs):
            nonlocal call_count
            call_count += 1
            batch = kwargs["json"]["input"]
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            resp.json.return_value = _fake_embed_response(batch, dim=4)
            return resp

        with patch("httpx.post", side_effect=fake_post):
            result = prov.embed(texts)

        assert call_count == 3  # ceil(5/2) = 3
        assert len(result) == 5

    @pytest.mark.parametrize(
        ("data", "expected_count", "message"),
        [
            (None, 1, "expected an object"),
            ({}, 1, "'embeddings' must be a list"),
            (
                {"embeddings": []},
                1,
                "embedding count 0 does not match input count 1",
            ),
            ({"embeddings": [[1.0], [2.0]]}, 1, "embedding count 2"),
            ({"embeddings": [[]]}, 1, "must be a non-empty list"),
            ({"embeddings": ["not-a-vector"]}, 1, "must be a non-empty list"),
            ({"embeddings": [[True]]}, 1, "non-finite or non-numeric"),
            ({"embeddings": [["1.0"]]}, 1, "non-finite or non-numeric"),
            ({"embeddings": [[float("nan")]]}, 1, "non-finite or non-numeric"),
            ({"embeddings": [[float("inf")]]}, 1, "non-finite or non-numeric"),
            (
                {"embeddings": [[1.0], [1.0, 2.0]]},
                2,
                "inconsistent dimensions",
            ),
        ],
    )
    def test_response_validation_rejects_unsafe_vectors(
        self, data, expected_count, message
    ):
        with pytest.raises(RuntimeError, match=message):
            _validate_embed_response(
                data,
                expected_count=expected_count,
                expected_dimension=None,
            )

    def test_response_validation_rejects_known_dimension_mismatch(self):
        with pytest.raises(RuntimeError, match="does not match expected dimension 3"):
            _validate_embed_response(
                {"embeddings": [[1.0, 2.0]]},
                expected_count=1,
                expected_dimension=3,
            )

    def test_invalid_response_is_retried_before_success(self):
        prov = OllamaEmbeddingProvider(
            model="nomic-embed-text",
            max_attempts=2,
            initial_delay=0.0,
        )
        invalid = MagicMock()
        invalid.raise_for_status = MagicMock()
        invalid.json.return_value = {"embeddings": []}
        valid = MagicMock()
        valid.raise_for_status = MagicMock()
        valid.json.return_value = {"embeddings": [[1.0, 2.0]]}

        with patch("httpx.post", side_effect=[invalid, valid]) as post:
            assert prov.embed(["text"]) == [[1.0, 2.0]]

        assert post.call_count == 2
        assert prov.get_dimension() == 2

    def test_dimension_mismatch_across_batches_is_rejected_atomically(self):
        prov = OllamaEmbeddingProvider(
            model="nomic-embed-text",
            batch_size=1,
            max_attempts=1,
        )
        first = MagicMock()
        first.raise_for_status = MagicMock()
        first.json.return_value = {"embeddings": [[1.0, 2.0]]}
        second = MagicMock()
        second.raise_for_status = MagicMock()
        second.json.return_value = {"embeddings": [[1.0, 2.0, 3.0]]}

        with patch("httpx.post", side_effect=[first, second]):
            with pytest.raises(RuntimeError, match="expected dimension 2"):
                prov.embed(["first", "second"])

        with pytest.raises(RuntimeError, match="Dimension unknown"):
            prov.get_dimension()

    def test_dimension_mismatch_with_previous_call_is_rejected(self):
        prov = OllamaEmbeddingProvider(model="nomic-embed-text", max_attempts=1)
        first = MagicMock()
        first.raise_for_status = MagicMock()
        first.json.return_value = {"embeddings": [[1.0, 2.0]]}
        second = MagicMock()
        second.raise_for_status = MagicMock()
        second.json.return_value = {"embeddings": [[1.0, 2.0, 3.0]]}

        with patch("httpx.post", side_effect=[first, second]):
            assert prov.embed(["first"]) == [[1.0, 2.0]]
            with pytest.raises(RuntimeError, match="expected dimension 2"):
                prov.embed(["second"])

        assert prov.get_dimension() == 2

    def test_connect_error_raises_connection_error(self):
        import httpx as _httpx
        prov = self._provider()
        with patch("httpx.post", side_effect=_httpx.ConnectError("refused")):
            with pytest.raises(ConnectionError, match="Cannot connect to Ollama"):
                prov.embed(["text"])

    def test_http_status_error_raises_runtime_error(self):
        import httpx as _httpx
        prov = OllamaEmbeddingProvider(model="nomic-embed-text", max_attempts=1)
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Internal Server Error"
        with patch(
            "httpx.post",
            side_effect=_httpx.HTTPStatusError("500", request=MagicMock(), response=mock_resp),
        ):
            with pytest.raises(RuntimeError, match="failed after 1 attempt"):
                prov.embed(["text"])

    @staticmethod
    def _not_found(model: str):
        import httpx as _httpx
        resp = MagicMock()
        resp.status_code = 404
        # The body Ollama 0.40.7 answers /api/embed with for a model it lacks.
        resp.text = f'{{"error":"model \'{model}\' not found"}}'
        return _httpx.HTTPStatusError("404", request=MagicMock(), response=resp)

    def test_a_model_ollama_lacks_is_reported_once_with_the_pull_to_run(self):
        from mrag.core.ollama_client import OllamaModelNotFoundError
        prov = OllamaEmbeddingProvider(model="bge-m3", max_attempts=3)
        with patch("httpx.post", side_effect=self._not_found("bge-m3")) as post:
            with pytest.raises(OllamaModelNotFoundError) as raised:
                prov.embed(["text"])
        assert post.call_count == 1
        message = str(raised.value)
        assert "has no model 'bge-m3'" in message
        assert message.endswith("Pull it with: ollama pull bge-m3")

    def test_a_missing_embeddinggemma_2_tag_names_the_ollama_it_needs(self):
        from mrag.core.ollama_client import OllamaModelNotFoundError
        prov = OllamaEmbeddingProvider(model="embeddinggemma-2:740m-q8_0", max_attempts=1)
        with patch("httpx.post", side_effect=self._not_found("embeddinggemma-2:740m-q8_0")):
            with pytest.raises(OllamaModelNotFoundError, match=(
                r"ollama pull embeddinggemma-2:740m-q8_0 \(EmbeddingGemma 2 needs Ollama 0\.40\.4 or later\)"
            )):
                prov.embed(["text"])

    def test_a_404_that_is_not_a_missing_model_stays_a_plain_http_error(self):
        import httpx as _httpx
        from mrag.core.ollama_client import OllamaModelNotFoundError
        resp = MagicMock()
        resp.status_code = 404
        resp.text = "404 page"
        prov = OllamaEmbeddingProvider(model="bge-m3", max_attempts=1)
        with patch("httpx.post", side_effect=_httpx.HTTPStatusError("404", request=MagicMock(), response=resp)):
            with pytest.raises(RuntimeError, match="Ollama returned HTTP 404: 404 page") as raised:
                prov.embed(["text"])
        assert not isinstance(raised.value, OllamaModelNotFoundError)

    def test_ensure_model_registered(self, tmp_path: Path):
        db_path = _make_db(tmp_path)
        prov = self._provider()
        fake_resp = MagicMock()
        fake_resp.json.return_value = _fake_embed_response(["x"], dim=768)
        fake_resp.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=fake_resp):
            prov.embed(["x"])

        prov.ensure_model_registered(db_path)

        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM embedding_models").fetchone()
        conn.close()

        assert row is not None
        assert row["provider"] == "ollama"
        assert row["model_name"] == "nomic-embed-text"
        assert row["dimension"] == 768
        assert row["normalized_name"] == "nomic_embed_text"

    def test_ensure_model_registered_idempotent(self, tmp_path: Path):
        """Calling ensure_model_registered twice must not raise or duplicate rows."""
        db_path = _make_db(tmp_path)
        prov = self._provider()
        fake_resp = MagicMock()
        fake_resp.json.return_value = _fake_embed_response(["x"], dim=768)
        fake_resp.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=fake_resp):
            prov.embed(["x"])

        prov.ensure_model_registered(db_path)
        prov.ensure_model_registered(db_path)

        conn = sqlite3.connect(str(db_path))
        count = conn.execute("SELECT COUNT(*) FROM embedding_models").fetchone()[0]
        conn.close()
        assert count == 1


# ---------------------------------------------------------------------------
# _normalize helper
# ---------------------------------------------------------------------------

def test_normalize_name():
    assert _normalize("nomic-embed-text") == "nomic_embed_text"
    assert _normalize("My Model v2") == "my_model_v2"
    assert _normalize("---test---") == "test"


# ---------------------------------------------------------------------------
# EmbeddingCache — unit tests (no real HTTP needed)
# ---------------------------------------------------------------------------

class TestEmbeddingCache:
    def _cache(self, tmp_path: Path) -> tuple[EmbeddingCache, Path]:
        db_path = _make_db(tmp_path)
        # Register a fake embedding model so FK constraint passes
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "INSERT INTO embedding_models (id, provider, model_name, dimension, created_at) "
            "VALUES (?,?,?,?,?)",
            ("ollama:nomic-embed-text:4:v1", "ollama", "nomic-embed-text", 4, "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()
        conn.close()
        cache = EmbeddingCache(cache_dir=tmp_path / "cache" / "embeddings", db_path=db_path)
        return cache, db_path

    def test_miss_returns_none(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        assert cache.get("nonexistent_key") is None

    def test_put_rejects_non_digest_key_before_path_construction(
        self, tmp_path: Path
    ):
        cache, _ = self._cache(tmp_path)
        with pytest.raises(ValueError, match="cache key"):
            cache.put(
                "../../outside",
                "ollama:nomic-embed-text:4:v1",
                [1.0, 2.0, 3.0, 4.0],
            )
        assert not (tmp_path / "outside.npy").exists()

    def test_put_and_get(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "hello")
        vector = [0.1, 0.2, 0.3, 0.4]

        cache.put(key, model_id, vector)
        result = cache.get(key)

        assert result is not None
        assert len(result) == 4
        for a, b in zip(result, vector):
            assert abs(a - b) < 1e-5

    def test_cache_key_is_deterministic(self):
        k1 = _cache_key("model_id", "content")
        k2 = _cache_key("model_id", "content")
        assert k1 == k2

    def test_cache_key_differs_by_content(self):
        assert _cache_key("m", "a") != _cache_key("m", "b")

    def test_cache_key_differs_by_model(self):
        assert _cache_key("m1", "text") != _cache_key("m2", "text")

    def test_cache_key_has_unambiguous_component_boundaries(self):
        assert _cache_key("ab", "c") != _cache_key("a", "bc")

    def test_npy_file_created(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "hello")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])
        npy_path = tmp_path / "cache" / "embeddings" / f"{key}.npy"
        assert npy_path.exists()

    def test_db_record_created(self, tmp_path: Path):
        cache, db_path = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "hello")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])

        conn = sqlite3.connect(str(db_path))
        row = conn.execute(
            "SELECT * FROM embedding_cache WHERE cache_key = ?", (key,)
        ).fetchone()
        conn.close()
        assert row is not None

    def test_unregistered_vector_file_is_not_a_cache_hit(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        key = cache.key_for("ollama:nomic-embed-text:4:v1", "orphan")
        npy_path = tmp_path / "cache" / "embeddings" / f"{key}.npy"
        import numpy as np

        np.save(npy_path, np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32))

        assert cache.get(key) is None

    @pytest.mark.parametrize(
        ("array", "message"),
        [
            ([1.0, 2.0, 3.0], "dimension"),
            ([1.0, 2.0, 3.0, float("nan")], "non-finite"),
        ],
    )
    def test_get_rejects_corrupt_vector_values(
        self, tmp_path: Path, array: list[float], message: str
    ):
        import numpy as np

        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "corrupt")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])
        np.save(
            tmp_path / "cache" / "embeddings" / f"{key}.npy",
            np.array(array, dtype=np.float32),
        )

        with pytest.raises(EmbeddingCacheCorruptionError, match=message):
            cache.get(key)

    def test_get_rejects_wrong_vector_dtype(self, tmp_path: Path):
        import numpy as np

        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "wrong-dtype")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])
        np.save(
            tmp_path / "cache" / "embeddings" / f"{key}.npy",
            np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float64),
        )

        with pytest.raises(EmbeddingCacheCorruptionError, match="data type"):
            cache.get(key)

    def test_get_rejects_missing_registered_vector_file(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "missing")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])
        (tmp_path / "cache" / "embeddings" / f"{key}.npy").unlink()

        with pytest.raises(EmbeddingCacheCorruptionError, match="missing"):
            cache.get(key)

    def test_get_rejects_truncated_registered_vector_file(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "truncated")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])
        (tmp_path / "cache" / "embeddings" / f"{key}.npy").write_bytes(b"")

        with pytest.raises(EmbeddingCacheCorruptionError, match="unreadable"):
            cache.get(key)

    def test_get_rejects_tampered_metadata_path(self, tmp_path: Path):
        cache, db_path = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "tampered-path")
        cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "UPDATE embedding_cache SET vector_path = ? WHERE cache_key = ?",
            ("../../outside.npy", key),
        )
        conn.commit()
        conn.close()

        with pytest.raises(EmbeddingCacheCorruptionError, match="path"):
            cache.get(key)

    @pytest.mark.parametrize(
        "vector",
        [
            [],
            [1.0, 2.0, 3.0],
            [1.0, 2.0, 3.0, float("inf")],
            [1.0, 2.0, 3.0, True],
        ],
    )
    def test_put_rejects_invalid_vectors_without_publishing(
        self, tmp_path: Path, vector: list[float]
    ):
        cache, db_path = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "invalid")

        with pytest.raises(ValueError):
            cache.put(key, model_id, vector)

        assert not (tmp_path / "cache" / "embeddings" / f"{key}.npy").exists()
        conn = sqlite3.connect(str(db_path))
        count = conn.execute(
            "SELECT count(*) FROM embedding_cache WHERE cache_key = ?", (key,)
        ).fetchone()[0]
        conn.close()
        assert count == 0

    def test_failed_atomic_replace_leaves_no_row_or_temporary_file(
        self, tmp_path: Path
    ):
        cache, db_path = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "replace-failure")

        with patch(
            "mrag.core.embedding.cache.os.replace",
            side_effect=OSError("simulated replace failure"),
        ):
            with pytest.raises(OSError, match="simulated replace failure"):
                cache.put(key, model_id, [1.0, 2.0, 3.0, 4.0])

        cache_dir = tmp_path / "cache" / "embeddings"
        assert not (cache_dir / f"{key}.npy").exists()
        assert list(cache_dir.glob(".*.tmp")) == []
        conn = sqlite3.connect(str(db_path))
        count = conn.execute(
            "SELECT count(*) FROM embedding_cache WHERE cache_key = ?", (key,)
        ).fetchone()[0]
        conn.close()
        assert count == 0

    def test_concurrent_same_key_publish_is_idempotent(self, tmp_path: Path):
        cache, db_path = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        key = cache.key_for(model_id, "concurrent")
        vector = [0.1, 0.2, 0.3, 0.4]

        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = [
                executor.submit(cache.put, key, model_id, vector)
                for _ in range(16)
            ]
            for future in futures:
                future.result()

        assert cache.get(key) == pytest.approx(vector)
        conn = sqlite3.connect(str(db_path))
        count = conn.execute(
            "SELECT count(*) FROM embedding_cache WHERE cache_key = ?", (key,)
        ).fetchone()[0]
        conn.close()
        assert count == 1
        assert list((tmp_path / "cache" / "embeddings").glob(".*.tmp")) == []

    def test_get_or_embed_uses_cache_on_hit(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        vector = [0.1, 0.2, 0.3, 0.4]
        key = cache.key_for(model_id, "hello")
        cache.put(key, model_id, vector)

        called = []
        def embed_fn(texts):
            called.extend(texts)
            return [[0.9] * 4 for _ in texts]

        result = cache.get_or_embed(["hello"], model_id, embed_fn)
        assert called == []  # embed_fn must NOT be called on cache hit
        for a, b in zip(result[0], vector):
            assert abs(a - b) < 1e-5

    def test_get_or_embed_reuses_one_lookup_connection_for_batch_hits(
        self, tmp_path: Path
    ):
        from mrag.db.connection import db_connection

        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        texts = ["first", "second", "third"]
        for index, text in enumerate(texts):
            cache.put(
                cache.key_for(model_id, text),
                model_id,
                [float(index)] * 4,
            )

        with patch(
            "mrag.core.embedding.cache.db_connection",
            wraps=db_connection,
        ) as connections:
            result = cache.get_or_embed(
                texts,
                model_id,
                lambda _: pytest.fail("cache hits must not call the provider"),
            )

        assert connections.call_count == 1
        assert result == [[0.0] * 4, [1.0] * 4, [2.0] * 4]

    def test_get_or_embed_calls_embed_on_miss(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"

        called = []
        def embed_fn(texts):
            called.extend(texts)
            return [[0.5] * 4 for _ in texts]

        result = cache.get_or_embed(["new text"], model_id, embed_fn)
        assert "new text" in called
        assert len(result) == 1

    def test_get_or_embed_mixed_hit_and_miss(self, tmp_path: Path):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"

        # Pre-populate "cached" but not "fresh"
        cached_key = cache.key_for(model_id, "cached")
        cache.put(cached_key, model_id, [1.0, 1.0, 1.0, 1.0])

        called = []
        def embed_fn(texts):
            called.extend(texts)
            return [[2.0] * 4 for _ in texts]

        result = cache.get_or_embed(["cached", "fresh"], model_id, embed_fn)
        assert called == ["fresh"]
        assert len(result) == 2

    def test_failure_aware_cache_preserves_original_indexes_and_caches_successes(
        self, tmp_path: Path
    ):
        cache, _ = self._cache(tmp_path)
        model_id = "ollama:nomic-embed-text:4:v1"
        cached_key = cache.key_for(model_id, "cached")
        cache.put(cached_key, model_id, [1.0] * 4)

        called = []

        def embed_fn(texts):
            called.extend(texts)
            return [None, [2.0] * 4], {0: "provider failure"}

        vectors, failures = cache.get_or_embed_with_failures(
            ["cached", "failed", "fresh"],
            model_id,
            embed_fn,
        )

        assert called == ["failed", "fresh"]
        assert vectors == [[1.0] * 4, None, [2.0] * 4]
        assert failures == {1: "provider failure"}
        assert cache.get(cache.key_for(model_id, "failed")) is None
        assert cache.get(cache.key_for(model_id, "fresh")) == [2.0] * 4


# ---------------------------------------------------------------------------
# Qdrant helpers — unit tests (mocked QdrantClient)
# ---------------------------------------------------------------------------

class TestQdrantHelpers:
    def test_normalize_name_lower(self):
        assert normalize_name("MyKB") == "mykb"

    def test_normalize_name_replaces_special(self):
        assert normalize_name("kb-001") == "kb_001"
        assert normalize_name("nomic-embed-text") == "nomic_embed_text"

    def test_collection_name_format(self):
        # A trailing fingerprint is appended to make the name collision-safe
        # (see tests/test_qdrant.py); the readable prefix is still exact.
        name = collection_name("my_kb", "default", "nomic_embed_text")
        assert name.startswith("mrag_my_kb_default_nomic_embed_text_")
        fingerprint = name.removeprefix("mrag_my_kb_default_nomic_embed_text_")
        assert len(fingerprint) == 8

    def test_collection_name_normalizes_inputs(self):
        # Case/punctuation differences still normalize to the same readable
        # prefix, but the raw inputs differ, so the two must not collide
        # into the same collection name (see tests/test_qdrant.py).
        name = collection_name("My-KB", "Default", "nomic-embed-text")
        assert name.startswith("mrag_my_kb_default_nomic_embed_text_")
        assert name != collection_name("my_kb", "default", "nomic_embed_text")

    def test_ensure_collection_creates_when_absent(self):
        client = MagicMock()
        client.get_collections.return_value.collections = []
        ensure_collection(client, "mrag_test", dimension=768)
        client.create_collection.assert_called_once()

    def test_ensure_collection_skips_if_exists(self):
        existing = MagicMock()
        existing.name = "mrag_test"
        client = MagicMock()
        client.get_collections.return_value.collections = [existing]
        client.get_collection.return_value.config.params.vectors = VectorParams(
            size=768, distance=Distance.COSINE
        )
        client.get_collection.return_value.config.hnsw_config = HnswConfigDiff(
            m=32, ef_construct=400
        )
        ensure_collection(client, "mrag_test", dimension=768)
        client.create_collection.assert_not_called()
        client.update_collection.assert_not_called()

    def test_upsert_points_calls_client(self):
        client = MagicMock()
        points = [
            {"id": str(uuid.uuid4()), "vector": [0.1, 0.2], "payload": {"chunk_id": "c1"}},
            {"id": str(uuid.uuid4()), "vector": [0.3, 0.4], "payload": {"chunk_id": "c2"}},
        ]
        upsert_points(client, "mrag_test", points)
        client.upsert.assert_called_once()
        call_args = client.upsert.call_args
        assert call_args.kwargs["collection_name"] == "mrag_test"
        assert len(call_args.kwargs["points"]) == 2

    def test_search_returns_list_of_dicts(self):
        hit = MagicMock()
        hit.id = str(uuid.uuid4())
        hit.score = 0.95
        hit.payload = {"chunk_id": "c1"}
        client = MagicMock()
        client.query_points.return_value.points = [hit]

        result = search(client, "mrag_test", vector=[0.1, 0.2], top_k=5)
        assert len(result) == 1
        assert result[0]["score"] == 0.95
        assert result[0]["payload"]["chunk_id"] == "c1"
        client.query_points.assert_called_once_with(
            collection_name="mrag_test",
            query=[0.1, 0.2],
            limit=5,
            with_payload=True,
            search_params=SearchParams(hnsw_ef=1600),
        )

    def test_delete_points_calls_client(self):
        client = MagicMock()
        ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        delete_points(client, "mrag_test", ids)
        client.delete.assert_called_once()


# ---------------------------------------------------------------------------
# Integration tests — skipped when services are unavailable
# ---------------------------------------------------------------------------

def _ollama_model_available(model: str = "nomic-embed-text") -> bool:
    try:
        import httpx
        resp = httpx.get("http://localhost:11434/api/tags", timeout=2.0)
        if resp.status_code != 200:
            return False
        models = [m["name"].split(":")[0] for m in resp.json().get("models", [])]
        return model in models
    except Exception:
        return False


def _qdrant_available() -> bool:
    try:
        from qdrant_client import QdrantClient
        QdrantClient(host="localhost", port=6333).get_collections()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _ollama_model_available(), reason="Ollama nomic-embed-text not available")
def test_ollama_integration_embed():
    prov = OllamaEmbeddingProvider(model="nomic-embed-text")
    vectors = prov.embed(["Hello, Ollama!"])
    assert len(vectors) == 1
    assert len(vectors[0]) > 0
    assert prov.get_dimension() == len(vectors[0])


@pytest.mark.skipif(not _qdrant_available(), reason="Qdrant not running")
def test_qdrant_integration_upsert_search_delete():
    from mrag.db.qdrant import make_client

    client = make_client()
    col = f"mrag_test_integration_{uuid.uuid4().hex[:8]}"
    dim = 4

    try:
        ensure_collection(client, col, dim)

        pts = [
            {"id": str(uuid.uuid4()), "vector": [1.0, 0.0, 0.0, 0.0], "payload": {"chunk_id": "c1"}},
            {"id": str(uuid.uuid4()), "vector": [0.0, 1.0, 0.0, 0.0], "payload": {"chunk_id": "c2"}},
        ]
        upsert_points(client, col, pts)

        results = search(client, col, vector=[1.0, 0.0, 0.0, 0.0], top_k=2)
        assert len(results) > 0
        assert results[0]["score"] > 0.9

        delete_points(client, col, [pts[0]["id"]])
        results_after = search(client, col, vector=[1.0, 0.0, 0.0, 0.0], top_k=2)
        deleted_ids = {r["id"] for r in results_after}
        assert pts[0]["id"] not in deleted_ids
    finally:
        client.delete_collection(col)
