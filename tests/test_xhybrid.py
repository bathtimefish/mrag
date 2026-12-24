"""`xhybrid`: a question no chunk holds every word of is read again as its
compounds, and a search that does not rerank reorders what that finds.

The rules are tested on hand-segmented questions, so they run everywhere. The
searches run against a small made-up library on a real vaporetto index, and
skip where the sqlite-vaporetto library is not installed.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mrag.cli import app
from mrag.core.retrieval.compound import (
    REORDER_DEPTH,
    compound_phrase_expression,
    compound_runs,
    query_terms,
    reorder_order,
    segmentable_text,
    term_phrase,
    term_weight,
)
from mrag.core.retrieval.keyword import JAPANESE_STOP_SEGMENTS as STOP
from mrag.db.connection import find_db, open_connection
from tests.test_indexing import FakeEmbeddingProvider, _fake_qdrant_client

runner = CliRunner()


def _pieces(text: str) -> list[list[str]]:
    """One whitespace-delimited piece, already segmented: `/` ends a piece."""
    return [piece.split() for piece in text.split("/")]


# ---------------------------------------------------------------------------
# The compounds of a question
# ---------------------------------------------------------------------------

def test_compounds_are_runs_of_kanji_katakana_and_latin_segments():
    question = _pieces("児童 室 の 絵本 の 貸出 期間 は 最長 何 日 まで 延長 できる か")
    assert compound_runs(question, STOP) == [
        ["児童", "室"], ["絵本"], ["貸出", "期間"], ["最長"], ["延長"],
    ]
    assert compound_phrase_expression(question, STOP) == (
        '("児童" + "室") OR ("絵本") OR ("貸出" + "期間") OR ("最長") OR ("延長")'
    )


def test_digits_symbols_stop_segments_and_one_character_runs_end_a_compound():
    # `何` is a stop segment although it is a kanji: the answer says `3冊`, never `何冊`.
    assert compound_runs(_pieces("30 kg 以上 ・ カート 、 時々 何 冊"), STOP) == [
        ["kg", "以上"], ["カート"], ["時々"],
    ]
    assert compound_phrase_expression(_pieces("何 は 1 冊"), STOP) is None
    assert compound_phrase_expression(_pieces("これ は です か"), STOP) is None
    assert compound_phrase_expression([], STOP) is None


def test_whitespace_in_the_question_ends_a_compound():
    assert compound_runs(_pieces("絵本 / 貸出 期間 / 延長"), STOP) == [
        ["絵本"], ["貸出", "期間"], ["延長"],
    ]
    # An English question is a phrase per word, not one phrase of all of them.
    assert compound_runs(_pieces("loan / period / renewal"), STOP) == [
        ["loan"], ["period"], ["renewal"],
    ]


def test_a_segment_with_hiragana_joins_a_run_only_in_two_shapes():
    # A noun written with kana before a compound joins it; a verb does not.
    assert compound_runs(_pieces("読み聞かせ 会 の 受付"), STOP) == [["読み聞かせ", "会"], ["受付"]]
    assert compound_runs(_pieces("借りる 絵本"), STOP) == [["絵本"]]
    # `さ` joins the single kanji before it, and nothing else.
    assert compound_runs(_pieces("館内 の 暗 さ"), STOP) == [["館内"], ["暗", "さ"]]
    assert compound_runs(_pieces("延長 さ れ た"), STOP) == [["延長"]]


def test_a_phrase_quotes_each_segment_and_keeps_them_adjacent():
    assert term_phrase(["貸出", "期間"]) == '("貸出" + "期間")'
    assert term_phrase(['a"b']) == '("a b")'


# ---------------------------------------------------------------------------
# What a chunk is scored by, and the reordering
# ---------------------------------------------------------------------------

def test_the_terms_are_the_distinct_runs_and_the_content_segments_outside_them():
    runs, others = query_terms(
        [["貸出", "期間"], ["延長"], ["貸出", "期間"]],
        "貸出 期間 を 延長 できる 回数 は 回数 ?".split(),
        STOP,
    )
    assert runs == [["貸出", "期間"], ["延長"]]
    # Function words and punctuation are not terms; a segment counts once.
    assert others == ["できる", "回数"]


def test_a_rarer_term_weighs_more():
    assert term_weight(1000, 1) > term_weight(1000, 100) > term_weight(1000, 900) > 0
    assert term_weight(0, 0) > 0


def test_segmentable_text_is_nfkc_without_quotes_or_runs_of_whitespace():
    assert segmentable_text('ＡＢＣ　"貸出"\n\n期間 ') == "ABC 貸出 期間"


def _order(runs, others, weights, chunks, keep=10):
    return reorder_order(
        runs, others, weights, [chunk.split() for chunk in chunks],
        ["".join(chunk.split()) for chunk in chunks], keep,
    )


def test_the_chunk_holding_more_of_the_question_comes_first():
    runs, others = [["貸出", "期間"], ["延長"]], ["回数"]
    chunks = [
        "延長 コード の 延長",                      # one term, many times
        "貸出 期間 の 延長 は 一 回",                # both runs
        "貸出 期間 を 延長 できる 回数 は 一 回",    # every term
    ]
    assert _order(runs, others, [1.0, 1.0, 1.0], chunks) == [2, 1, 0]
    assert _order(runs, others, [1.0, 1.0, 1.0], chunks, keep=1) == [2]


def test_part_of_a_run_earns_less_than_the_run_and_more_than_nothing():
    runs = [["貸出", "期間"]]
    chunks = ["開館 時間", "期間 は 十四 日", "貸出 の 期間", "貸出 期間"]
    # Whole and side by side; both segments apart; one segment; none.
    assert _order(runs, [], [1.0], chunks) == [3, 2, 1, 0]


def test_the_weights_decide_between_chunks_holding_one_term_each():
    runs, others = [["延長"]], ["回数"]
    chunks = ["延長 する", "回数 は"]
    # Exactness favours the run; a rare enough other term outweighs it.
    assert _order(runs, others, [1.0, 1.0], chunks) == [0, 1]
    assert _order(runs, others, [0.1, 5.0], chunks) == [0, 1]
    assert _order([], ["延長", "回数"], [0.1, 5.0], chunks) == [1, 0]


def test_equal_chunks_keep_the_order_they_came_in():
    assert _order([["延長"]], [], [1.0], ["延長 一", "延長 二", "延長 三"]) == [0, 1, 2]


def test_reordering_refuses_mismatched_inputs():
    with pytest.raises(ValueError):
        reorder_order([["延長"]], [], [], [["延長"]], ["延長"], 5)


class _CountingConnection:
    """Answers the two kinds of count `_reordered_rows` asks for, and keeps the
    statements. Segments text at its spaces, as a tokenizer stand-in."""

    def __init__(self, total: int, held: dict[str, int]):
        self.total, self.held, self.asked = total, held, []

    def execute(self, sql: str, parameters=()):
        answer = MagicMock()
        if "vaporetto_split" in sql:
            answer.fetchone.return_value = (parameters[0],)
        elif "MATCH" in sql:
            self.asked.append((sql, tuple(parameters[1:])))
            answer.fetchone.return_value = (self.held[parameters[0]],)
        else:
            self.asked.append((sql, tuple(parameters)))
            answer.fetchone.return_value = (self.total,)
        return answer


def test_rarity_is_counted_over_the_knowledge_base_and_profile_searched():
    from mrag.core.retrieval.keyword import _reordered_rows

    # `回数` is rare and `延長` common among 100 chunks, so the chunk holding
    # the rare word outranks the one holding the common one.
    conn = _CountingConnection(100, {'("延長")': 90, '("回数")': 2})
    rows = [{"chunk_id": "common"}, {"chunk_id": "rare"}]
    contents = {"common": "延長 する", "rare": "回数 は"}
    ordered = _reordered_rows(conn, "延長 / 回数", [["延長"], ["/"], ["回数"]], rows, contents, "kb", "p", 2)
    assert [row["chunk_id"] for row in ordered] == ["rare", "common"]

    # Every count is asked of the one knowledge base and profile: the table
    # holds the whole project's rows.
    assert len(conn.asked) == 3
    for sql, parameters in conn.asked:
        assert parameters == ("kb", "p")
        assert "knowledge_id=? AND profile_name=?" in sql

    # The same chunks where the words are equally common keep BM25's order.
    conn = _CountingConnection(100, {'("延長")': 50, '("回数")': 50})
    ordered = _reordered_rows(conn, "延長 / 回数", [["延長"], ["/"], ["回数"]], rows, contents, "kb", "p", 2)
    assert [row["chunk_id"] for row in ordered] == ["common", "rare"]
    assert [row["chunk_id"] for row in ordered[:1]] == ["common"]


# ---------------------------------------------------------------------------
# The strategy's name and where it is allowed
# ---------------------------------------------------------------------------

def test_xhybrid_is_a_strategy_and_needs_vaporetto():
    from mrag.config.profile import (
        RetrievalConfig,
        validate_retrieval_strategy,
        validate_xhybrid_tokenizer,
    )

    assert validate_retrieval_strategy("xhybrid") == "xhybrid"
    validate_xhybrid_tokenizer("xhybrid", "vaporetto")
    validate_xhybrid_tokenizer("hybrid", "trigram")
    with pytest.raises(ValueError, match="needs the vaporetto tokenizer"):
        validate_xhybrid_tokenizer("xhybrid", "trigram")
    # It fuses both arms, so both arms must be able to fill `top_k`.
    with pytest.raises(ValueError, match="keyword_top_k"):
        RetrievalConfig(strategy="xhybrid", top_k=8, keyword_top_k=4)
    with pytest.raises(ValueError, match="dense_top_k"):
        RetrievalConfig(strategy="xhybrid", top_k=8, dense_top_k=4)


def test_the_mcp_config_accepts_xhybrid():
    from mrag.config.mcp import McpRetrievalConfig

    assert McpRetrievalConfig(strategy="xhybrid").strategy == "xhybrid"


# ---------------------------------------------------------------------------
# A real vaporetto index over a made-up library
# ---------------------------------------------------------------------------

_LIBRARY = {
    "lending.md": (
        "# 貸出規則\n\n一般の利用者は図書を十冊まで借りられます。雑誌の最新号と音楽の楽譜は"
        "館内でご利用ください。返却は窓口か返却ポストへお願いします。貸出期間は十四日です。"
        "予約が入っていなければ、延長を一回だけ申し込めます。延滞した本があるときは"
        "受け付けません。\n"
    ),
    "cords.md": "# 備品\n\n延長コードと延長ケーブルは受付にあります。延長はできません。\n",
    "children.md": "# 児童室\n\n絵本の貸出期間は二十一日です。\n",
    "music.md": "# 楽譜\n\n楽譜の貸出期間は七日です。\n",
    "groups.md": "# 読書会\n\n読書会への貸出期間は三十日です。\n",
    "hours.md": "# 開館時間\n\n平日は午前九時から午後八時まで開館します。\n",
}

# No chunk holds every word of it: `認め` is in none of them.
_LONG_QUESTION = "貸出期間の延長は何回まで認められていますか"
# The lending rules hold both words.
_SHORT_QUESTION = "貸出期間の延長"


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    from mrag.config.project import load_project_config
    from mrag.core.indexing.pipeline import run_index
    from mrag.db.tokenizer import VaporettoLibraryAmbiguityError, find_vaporetto_lib

    try:
        lib = find_vaporetto_lib()
    except VaporettoLibraryAmbiguityError:
        lib = None
    if lib is None:
        pytest.skip("the sqlite-vaporetto library is not installed")

    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "library", "--non-interactive"], catch_exceptions=False)
    project_dir = tmp_path / "library"
    monkeypatch.chdir(project_dir)
    config = load_project_config(project_dir)
    if config.fts_tokenizer != "vaporetto":
        pytest.skip("this environment cannot run the sqlite-vaporetto library")

    source = tmp_path / "source"
    source.mkdir()
    for name, text in _LIBRARY.items():
        (source / name).write_text(text, encoding="utf-8")
    runner.invoke(app, ["add", str(source), "--recursive"], catch_exceptions=False)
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
    conn = open_connection(db_path)
    names = {
        row["id"]: row["filename"]
        for row in conn.execute(
            "SELECT c.id, d.filename FROM chunks c JOIN documents d ON d.id = c.document_id"
        )
    }
    conn.close()
    return SimpleNamespace(
        project_dir=project_dir,
        db_path=db_path,
        config=config,
        provider=provider,
        qdrant=qdrant,
        files=lambda results: [names[result.chunk_id] for result in results],
    )


def _arm(library, question, **options):
    from mrag.core.retrieval.keyword import xhybrid_keyword_search

    return xhybrid_keyword_search(
        question, library.config.knowledge_id, "default", library.db_path, **options
    )


def test_a_question_the_segments_answer_is_searched_as_hybrid_searches_it(library):
    from mrag.core.retrieval.keyword import keyword_search

    plain = keyword_search(
        _SHORT_QUESTION, library.config.knowledge_id, "default", library.db_path,
        tokenizer="vaporetto",
    )
    results, arm = _arm(library, _SHORT_QUESTION)
    assert library.files(plain) == ["lending.md"]
    assert [(r.chunk_id, r.score) for r in results] == [(r.chunk_id, r.score) for r in plain]
    assert arm == {"reading": "segments", "hits": 1}


def test_a_question_no_chunk_holds_whole_is_read_as_its_compounds(library):
    from mrag.core.retrieval.keyword import keyword_search

    plain = keyword_search(
        _LONG_QUESTION, library.config.knowledge_id, "default", library.db_path,
        tokenizer="vaporetto",
    )
    assert plain == [], "the segments joined with AND find nothing"

    # BM25 alone prefers the short chunk that says `延長` three times.
    unordered, arm = _arm(library, _LONG_QUESTION, reorder=False)
    assert library.files(unordered)[:2] == ["cords.md", "lending.md"]
    assert arm == {"reading": "compound_phrases", "hits": 5}
    assert "hours.md" not in library.files(unordered)

    # Reordered, the chunk holding both `貸出期間` and `延長` comes first.
    reordered, arm = _arm(library, _LONG_QUESTION, reorder=True)
    assert library.files(reordered)[:2] == ["lending.md", "cords.md"]
    assert arm == {"reading": "compound_phrases", "hits": 5}
    assert sorted(r.chunk_id for r in reordered) == sorted(r.chunk_id for r in unordered)
    # A result keeps its own BM25 score; only the order changes.
    assert {r.chunk_id: r.score for r in reordered} == {r.chunk_id: r.score for r in unordered}


def test_the_arm_reorders_deeper_than_it_keeps(library):
    # Asked for one, the arm still reads past BM25's first: the best chunk is
    # BM25's second.
    results, arm = _arm(library, _LONG_QUESTION, top_k=1, reorder=True)
    assert library.files(results) == ["lending.md"]
    assert arm == {"reading": "compound_phrases", "hits": 1}
    unordered, _ = _arm(library, _LONG_QUESTION, top_k=1, reorder=False)
    assert library.files(unordered) == ["cords.md"]
    assert REORDER_DEPTH == 50


def test_a_question_with_no_compound_finds_nothing(library):
    results, arm = _arm(library, "これはなんですか")
    assert results == []
    assert arm == {"reading": "compound_phrases", "hits": 0}


def test_rarity_is_counted_within_the_profile_being_searched(library):
    """Another profile's rows share the FTS table and must not change how rare
    a word is here."""
    from mrag.core.retrieval.keyword import _HELD

    # Here `延長` is in two chunks and `貸出期間` in four, so the chunk that
    # holds only `延長` outranks the three that hold only `貸出期間`.
    before, _ = _arm(library, _LONG_QUESTION, reorder=True)
    assert library.files(before)[:2] == ["lending.md", "cords.md"]

    def add_rows(conn):
        # In another profile, and in another knowledge base, `延長` is everywhere.
        with conn:
            for number in range(200):
                for knowledge_id, profile in (
                    (library.config.knowledge_id, "another"),
                    ("another-kb", "default"),
                ):
                    conn.execute(
                        "INSERT INTO fts_chunks(content, knowledge_id, profile_name, chunk_id, document_id) "
                        "VALUES (?,?,?,?,?)",
                        ("延長 延長", knowledge_id, profile, f"{profile}{number}", "x"),
                    )

    _HELD.run(library.db_path, "vaporetto", add_rows)
    after, arm = _arm(library, _LONG_QUESTION, reorder=True)
    assert [r.chunk_id for r in after] == [r.chunk_id for r in before]
    assert arm["hits"] == 5


def _vector_hit(chunk_id: str, document_id: str, score: float):
    hit = MagicMock()
    hit.id = chunk_id
    hit.score = score
    hit.payload = {"chunk_id": chunk_id, "document_id": document_id}
    return hit


def _hours_chunk(library):
    conn = open_connection(library.db_path)
    row = conn.execute(
        "SELECT c.id, c.document_id FROM chunks c JOIN documents d ON d.id = c.document_id "
        "WHERE d.filename = 'hours.md'"
    ).fetchone()
    conn.close()
    return row["id"], row["document_id"]


def test_run_retrieval_reports_how_the_keyword_arm_read_the_question(library):
    from mrag.core.retrieval.runner import run_retrieval

    chunk_id, document_id = _hours_chunk(library)
    qdrant = MagicMock()
    qdrant.query_points.return_value.points = [_vector_hit(chunk_id, document_id, 0.9)]

    def run(strategy, question, **options):
        return run_retrieval(
            query=question, project_dir=library.project_dir, config=library.config,
            strategy=strategy, embedding_provider=library.provider, qdrant_client=qdrant,
            **options,
        )

    hybrid = run("hybrid", _LONG_QUESTION)
    assert hybrid.keyword_arm is None
    assert library.files(hybrid.results) == ["hours.md"], "only the vector arm answers"

    xhybrid = run("xhybrid", _LONG_QUESTION)
    assert xhybrid.strategy == "xhybrid"
    assert xhybrid.keyword_arm == {"reading": "compound_phrases", "hits": 5}
    # The two arms' first results tie; the vector arm's arrived first.
    assert library.files(xhybrid.results)[:3] == ["hours.md", "lending.md", "cords.md"]

    short = run("xhybrid", _SHORT_QUESTION)
    assert short.keyword_arm == {"reading": "segments", "hits": 1}
    same = run("hybrid", _SHORT_QUESTION)
    assert [(r.chunk_id, r.score) for r in short.results] == [
        (r.chunk_id, r.score) for r in same.results
    ]


def test_a_search_that_reranks_does_not_reorder_the_keyword_arm(library, monkeypatch):
    import mrag.core.retrieval.hybrid as hybrid
    from mrag.core.retrieval.runner import run_retrieval

    asked = []
    real = hybrid.xhybrid_keyword_search

    def recording(**options):
        asked.append(options["reorder"])
        return real(**options)

    monkeypatch.setattr(hybrid, "xhybrid_keyword_search", recording)
    profile = library.project_dir / "profiles" / "default.yaml"
    text = profile.read_text(encoding="utf-8")
    head, tail = text.split("\nrerank:", 1)
    profile.write_text(
        head + "\nrerank:" + tail.replace("enabled: false", "enabled: true", 1), encoding="utf-8"
    )
    reranker = MagicMock()
    reranker.rerank.side_effect = lambda query, results: results
    qdrant = MagicMock()
    qdrant.query_points.return_value.points = []
    options = dict(
        query=_LONG_QUESTION, project_dir=library.project_dir, config=library.config,
        strategy="xhybrid", embedding_provider=library.provider, qdrant_client=qdrant,
    )

    reranked = run_retrieval(reranker=reranker, **options)
    assert reranked.reranked and asked == [False]
    assert library.files(reranked.results)[:2] == ["cords.md", "lending.md"]

    plain = run_retrieval(reranker=reranker, no_rerank=True, **options)
    assert not plain.reranked and asked == [False, True]
    assert library.files(plain.results)[:2] == ["lending.md", "cords.md"]


def test_search_json_carries_the_keyword_arm_only_under_xhybrid(library):
    import json

    qdrant = MagicMock()
    qdrant.query_points.return_value.points = []

    def search(*arguments):
        with patch(
            "mrag.core.retrieval.runner.OllamaEmbeddingProvider", return_value=library.provider
        ), patch("mrag.core.retrieval.runner.make_client", return_value=qdrant):
            result = runner.invoke(app, ["search", *arguments], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        return result.output

    payload = json.loads(search(_LONG_QUESTION, "--strategy", "xhybrid", "--json"))
    assert payload["strategy"] == "xhybrid"
    assert payload["keyword_arm"] == {"reading": "compound_phrases", "hits": 5}
    assert payload["results"][0]["filename"] == "lending.md"

    assert "keyword_arm" not in json.loads(search(_LONG_QUESTION, "--strategy", "hybrid", "--json"))

    human = search(_LONG_QUESTION, "--strategy", "xhybrid")
    assert "keyword arm:" in human and "compounds as phrases, 5 hits" in human
    human = search(_SHORT_QUESTION, "--strategy", "xhybrid")
    assert "the question's segments, 1 hits" in human


def test_eval_runs_xhybrid(library):
    from mrag.cli.eval import _run_search

    qdrant = MagicMock()
    qdrant.query_points.return_value.points = []
    with patch("mrag.cli.eval.OllamaEmbeddingProvider", return_value=library.provider), patch(
        "mrag.cli.eval.make_client", return_value=qdrant
    ):
        results, strategy, reranked = _run_search(
            _LONG_QUESTION, "default", library.project_dir, library.config, 3, "xhybrid", False
        )
    assert strategy == "xhybrid" and not reranked
    assert len(results) == 3
    assert library.files(results)[:2] == ["lending.md", "cords.md"]

    # With reranking on, the reranker orders the shortlist: the arm is not
    # reordered, and one that keeps what it is given returns BM25's order.
    profile = library.project_dir / "profiles" / "default.yaml"
    text = profile.read_text(encoding="utf-8")
    head, tail = text.split("\nrerank:", 1)
    profile.write_text(
        head + "\nrerank:" + tail.replace("enabled: false", "enabled: true", 1), encoding="utf-8"
    )
    reranker = MagicMock()
    reranker.rerank.side_effect = lambda query, results: results
    with patch("mrag.cli.eval.OllamaEmbeddingProvider", return_value=library.provider), patch(
        "mrag.cli.eval.make_client", return_value=qdrant
    ), patch("mrag.core.reranking.get_reranker", return_value=reranker):
        results, _, reranked = _run_search(
            _LONG_QUESTION, "default", library.project_dir, library.config, 3, "xhybrid", False
        )
    assert reranked
    assert library.files(results)[:2] == ["cords.md", "lending.md"]


def test_the_api_and_mcp_answer_with_the_keyword_arm(library):
    from mrag.api.app import create_app
    from mrag.mcp.tools import _result_payload

    qdrant = MagicMock()
    qdrant.query_points.return_value.points = []
    client = TestClient(
        create_app(
            project_dir=library.project_dir, profile_name="default", config=library.config,
            _embedding_provider=library.provider, _qdrant_client=qdrant,
        )
    )
    with client:
        body = client.post(
            "/api/v1/retrieve", json={"query": _LONG_QUESTION, "strategy": "xhybrid", "top_k": 3}
        ).json()
        assert body["strategy"] == "xhybrid"
        assert body["keyword_arm"] == {"reading": "compound_phrases", "hits": 5}
        assert body["results"][0]["filename"] == "lending.md"
        hybrid = client.post(
            "/api/v1/retrieve", json={"query": _LONG_QUESTION, "strategy": "hybrid", "top_k": 3}
        ).json()
        assert hybrid["keyword_arm"] is None

    common = dict(
        query="q", profile_name="default", reranked=False, results=[], filename_map={},
        content_max_chars=100,
    )
    assert "keyword_arm" not in _result_payload(strategy="hybrid", **common)
    arm = {"reading": "segments", "hits": 0}
    assert _result_payload(strategy="xhybrid", keyword_arm=arm, **common)["keyword_arm"] == arm


def test_xhybrid_is_refused_on_a_project_whose_tokenizer_is_not_vaporetto(tmp_path, monkeypatch):
    from mrag.config.project import load_project_config
    from mrag.core.retrieval.runner import run_retrieval

    import importlib

    init_module = importlib.import_module("mrag.cli.init")
    monkeypatch.setattr(init_module, "detect_best_tokenizer", lambda: ("trigram", None))
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "plain", "--non-interactive"], catch_exceptions=False)
    project_dir = tmp_path / "plain"
    config = load_project_config(project_dir)
    assert config.fts_tokenizer == "trigram"
    with pytest.raises(ValueError, match="needs the vaporetto tokenizer"):
        run_retrieval(
            query="loan period", project_dir=project_dir, config=config, strategy="xhybrid"
        )
    monkeypatch.chdir(project_dir)
    result = runner.invoke(app, ["search", "loan period", "--strategy", "xhybrid"])
    assert result.exit_code == 1
    assert "needs the vaporetto tokenizer" in result.output
