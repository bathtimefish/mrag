import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, HnswConfigDiff, PointStruct, VectorParams

from mrag.db.qdrant import (
    HNSW_BUILD_BEAM,
    HNSW_LINKS,
    SEARCH_HNSW_EF,
    _identity_fingerprint,
    collection_name,
    ensure_collection,
    legacy_collection_name,
    search,
    upsert_points,
)


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def test_search_asks_for_the_measured_hnsw_beam() -> None:
    client = MagicMock()
    client.query_points.return_value = SimpleNamespace(points=[])

    search(client, "col", [0.5, 0.25], top_k=20)

    kwargs = client.query_points.call_args.kwargs
    assert SEARCH_HNSW_EF == 1600
    assert kwargs["search_params"].hnsw_ef == 1600
    assert not kwargs["search_params"].exact
    assert kwargs["limit"] == 20
    assert kwargs["collection_name"] == "col"


def test_local_mode_accepts_the_beam_and_still_finds_the_nearest_point() -> None:
    client = QdrantClient(location=":memory:")
    client.create_collection("col", vectors_config=VectorParams(size=2, distance=Distance.COSINE))
    client.upsert(
        "col",
        points=[
            PointStruct(id=1, vector=[1.0, 0.0], payload={"name": "east"}),
            PointStruct(id=2, vector=[0.0, 1.0], payload={"name": "north"}),
        ],
    )

    hits = search(client, "col", [0.9, 0.1], top_k=1)

    assert [hit["payload"]["name"] for hit in hits] == ["east"]


# ---------------------------------------------------------------------------
# collection_name
# ---------------------------------------------------------------------------


def test_collection_name_disambiguates_normalize_name_collisions() -> None:
    # "kb-1", "kb 1", and "kb_1" all normalize to the same "kb_1" slug; the
    # collection name must still differ so unrelated knowledge bases can
    # never land in the same Qdrant collection.
    variants = ["kb-1", "kb 1", "kb_1", "kb!!1", "kb.1"]
    names = {collection_name(kb_id, "default", "bge_m3") for kb_id in variants}

    assert len(names) == len(variants)


def test_collection_name_is_stable_for_identical_inputs() -> None:
    first = collection_name("kb_example", "default", "bge_m3")
    second = collection_name("kb_example", "default", "bge_m3")

    assert first == second


def test_collection_name_keeps_readable_prefix_and_fingerprint_suffix() -> None:
    name = collection_name("kb_example", "default", "bge_m3")

    assert name.startswith("mrag_kb_example_default_bge_m3_")
    fingerprint = name.removeprefix("mrag_kb_example_default_bge_m3_")
    assert len(fingerprint) == 8
    assert all(ch in "0123456789abcdef" for ch in fingerprint)


def test_identity_fingerprint_is_boundary_safe() -> None:
    # Naive concatenation would let ("ab", "c") and ("a", "bc") collide
    # ("ab" + "c" == "a" + "bc" == "abc"); the unit-separator join must keep
    # the fingerprint distinct.
    assert _identity_fingerprint("ab", "c") != _identity_fingerprint("a", "bc")


# ---------------------------------------------------------------------------
# ensure_collection
# ---------------------------------------------------------------------------


def _fake_client(existing_names: list[str] | None = None) -> MagicMock:
    client = MagicMock()
    client.get_collections.return_value.collections = [
        SimpleNamespace(name=name) for name in (existing_names or [])
    ]
    return client


def _with_collection_info(
    client: MagicMock,
    vectors: VectorParams | dict[str, VectorParams],
    *,
    m: int = HNSW_LINKS,
    ef_construct: int = HNSW_BUILD_BEAM,
) -> None:
    client.get_collection.return_value = SimpleNamespace(
        config=SimpleNamespace(
            params=SimpleNamespace(vectors=vectors),
            hnsw_config=SimpleNamespace(m=m, ef_construct=ef_construct),
        )
    )


def test_ensure_collection_creates_when_missing() -> None:
    client = _fake_client(existing_names=[])

    ensure_collection(client, "mrag_kb_default_bge_m3_deadbeef", 768)

    client.create_collection.assert_called_once_with(
        collection_name="mrag_kb_default_bge_m3_deadbeef",
        vectors_config=VectorParams(size=768, distance=Distance.COSINE),
        hnsw_config=HnswConfigDiff(m=32, ef_construct=400),
    )
    client.get_collection.assert_not_called()


def test_ensure_collection_accepts_matching_existing_collection() -> None:
    col_name = "mrag_kb_default_bge_m3_deadbeef"
    client = _fake_client(existing_names=[col_name])
    _with_collection_info(client, VectorParams(size=768, distance=Distance.COSINE))

    ensure_collection(client, col_name, 768)

    client.create_collection.assert_not_called()
    client.update_collection.assert_not_called()


@pytest.mark.parametrize(
    ("m", "ef_construct", "asked_m", "asked_ef_construct"),
    [
        (16, 100, 32, 400),  # Qdrant's defaults, which mrag used before
        (32, 100, 32, 400),
        (64, 100, 64, 400),  # a denser setting someone chose is kept
        (16, 800, 32, 800),
    ],
)
def test_ensure_collection_gives_a_sparser_graph_the_measured_settings(
    m: int, ef_construct: int, asked_m: int, asked_ef_construct: int
) -> None:
    col_name = "mrag_kb_default_bge_m3_deadbeef"
    client = _fake_client(existing_names=[col_name])
    _with_collection_info(
        client, VectorParams(size=768, distance=Distance.COSINE), m=m, ef_construct=ef_construct
    )

    ensure_collection(client, col_name, 768)

    client.create_collection.assert_not_called()
    client.update_collection.assert_called_once_with(
        collection_name=col_name,
        hnsw_config=HnswConfigDiff(m=asked_m, ef_construct=asked_ef_construct),
    )


def test_ensure_collection_leaves_a_denser_graph_alone() -> None:
    col_name = "mrag_kb_default_bge_m3_deadbeef"
    client = _fake_client(existing_names=[col_name])
    _with_collection_info(
        client, VectorParams(size=768, distance=Distance.COSINE), m=64, ef_construct=512
    )

    ensure_collection(client, col_name, 768)

    client.update_collection.assert_not_called()


def test_upsert_points_splits_what_one_request_could_not_carry() -> None:
    client = MagicMock()
    points = [{"id": str(uuid.UUID(int=i)), "vector": [0.5, 0.25]} for i in range(600)]

    upsert_points(client, "col", points)

    sent = [[p.id for p in call.kwargs["points"]] for call in client.upsert.call_args_list]
    assert [len(ids) for ids in sent] == [256, 256, 88]
    assert [i for ids in sent for i in ids] == [p["id"] for p in points]


def test_ensure_collection_runs_twice_on_a_local_collection() -> None:
    client = QdrantClient(location=":memory:")

    ensure_collection(client, "col", 2)
    ensure_collection(client, "col", 2)

    assert client.get_collection("col").config.params.vectors.size == 2


def test_ensure_collection_raises_on_dimension_mismatch() -> None:
    col_name = "mrag_kb_default_bge_m3_deadbeef"
    client = _fake_client(existing_names=[col_name])
    _with_collection_info(client, VectorParams(size=384, distance=Distance.COSINE))

    with pytest.raises(ValueError, match="different vector schema"):
        ensure_collection(client, col_name, 768)


def test_ensure_collection_raises_on_distance_mismatch() -> None:
    col_name = "mrag_kb_default_bge_m3_deadbeef"
    client = _fake_client(existing_names=[col_name])
    _with_collection_info(client, VectorParams(size=768, distance=Distance.EUCLID))

    with pytest.raises(ValueError, match="different vector schema"):
        ensure_collection(client, col_name, 768, distance=Distance.COSINE)


def test_ensure_collection_raises_on_named_vector_config() -> None:
    col_name = "mrag_kb_default_bge_m3_deadbeef"
    client = _fake_client(existing_names=[col_name])
    _with_collection_info(client, {"dense": VectorParams(size=768, distance=Distance.COSINE)})

    with pytest.raises(ValueError, match="named vectors"):
        ensure_collection(client, col_name, 768)


# ---------------------------------------------------------------------------
# legacy_collection_name
# ---------------------------------------------------------------------------


def test_legacy_collection_name_reproduces_pre_0_24_scheme() -> None:
    # Projects indexed before 0.24.0 hold their vectors under this exact name;
    # the migration in mrag.db.qdrant_migrate looks it up, so it must not drift.
    assert legacy_collection_name("kb_library_kb", "default", "bge_m3") == "mrag_kb_library_kb_default_bge_m3"
    assert legacy_collection_name("kb-1", "parent child", "bge-m3") == "mrag_kb_1_parent_child_bge_m3"


def test_legacy_collection_name_is_the_fingerprinted_name_without_its_suffix() -> None:
    legacy = legacy_collection_name("kb_example", "default", "bge_m3")
    current = collection_name("kb_example", "default", "bge_m3")

    assert current.startswith(legacy + "_")
    assert current != legacy
