from pathlib import Path

import pytest

from mrag.config.mcp import load_mcp_config, resolve_mcp_config
from mrag.core.ingestion.inventory import InventoryError
from mrag.config.project import load_project_config
from mrag.mcp.tools import (
    McpToolContext,
    inspect_chunk_tool,
    inspect_document_tool,
    inspect_chunks_tool,
    list_documents_tool,
    list_profiles_tool,
    search_tool,
)
from tests.inspect_fixtures import (
    init_inspect_project,
    open_seed_conn,
    seed_chunk,
    seed_document,
    seed_index,
    seed_profile,
    seed_variant,
)


def _seed_mcp_project(tmp_path: Path, monkeypatch) -> McpToolContext:
    import importlib

    init_mod = importlib.import_module("mrag.cli.init")
    monkeypatch.setattr(init_mod, "detect_best_tokenizer", lambda: ("trigram", None))
    project_dir, db_path = init_inspect_project(tmp_path, monkeypatch)
    knowledge_id = load_project_config(project_dir).knowledge_id
    conn = open_seed_conn(db_path)
    try:
        with conn:
            seed_document(conn, "d1", filename="manual.txt", knowledge_id=knowledge_id)
            seed_profile(conn, "default", knowledge_id=knowledge_id)
            seed_index(
                conn,
                "idx_d1_default",
                document_id="d1",
                profile_name="default",
                knowledge_id=knowledge_id,
            )
            seed_chunk(
                conn,
                "c1",
                document_id="d1",
                profile_name="default",
                content="alpha beta gamma",
                metadata={"heading_path": ["Manual", "Alpha"]},
                knowledge_id=knowledge_id,
            )
            seed_variant(
                conn,
                "v1",
                chunk_id="c1",
                document_id="d1",
                knowledge_id=knowledge_id,
            )
            conn.execute(
                """
                INSERT INTO fts_chunks
                  (content, knowledge_id, profile_name, chunk_id, document_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("alpha beta gamma", knowledge_id, "default", "c1", "d1"),
            )
    finally:
        conn.close()

    cfg = load_mcp_config(env={"MRAG_PROJECT_DIR": str(project_dir)})
    return McpToolContext(resolve_mcp_config(cfg, env={}))


def test_list_documents_tool(tmp_path: Path, monkeypatch):
    ctx = _seed_mcp_project(tmp_path, monkeypatch)

    payload = list_documents_tool(ctx)

    assert payload["total"] == 1
    assert payload["documents"][0]["filename"] == "manual.txt"
    assert payload["filter"]["names"] == []

    # `name` keeps the documents whose name holds any of the texts.
    # The name is the row's `display_name`, compared whatever the case.
    shown = payload["documents"][0]["display_name"]
    kept = list_documents_tool(ctx, name=[shown.upper(), "minutes"])
    assert (kept["total"], kept["returned"]) == (1, 1)
    assert kept["filter"]["names"] == [shown.upper(), "minutes"]
    dropped = list_documents_tool(ctx, name=["minutes"])
    assert (dropped["total"], dropped["returned"], dropped["documents"]) == (1, 0, [])
    with pytest.raises(InventoryError) as raised:
        list_documents_tool(ctx, name=[" "])
    assert raised.value.code == "document_name_filter_empty"


def test_the_served_list_documents_tool_takes_name(tmp_path: Path, monkeypatch):
    """The tool as a client calls it: `name` is advertised and reaches the listing."""
    pytest.importorskip("mcp")
    import asyncio
    import json

    from mrag.mcp.server import build_fastmcp

    ctx = _seed_mcp_project(tmp_path, monkeypatch)
    server = build_fastmcp(ctx.effective)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert "name" in tools["list_documents"].inputSchema["properties"]
    assert "list_documents" in tools["search"].description

    def call(arguments):
        answer = asyncio.run(server.call_tool("list_documents", arguments))
        blocks = answer[0] if isinstance(answer, tuple) else answer
        return json.loads(blocks[0].text)

    assert call({})["returned"] == 1
    dropped = call({"name": ["minutes"]})
    assert (dropped["total"], dropped["returned"], dropped["filter"]["names"]) == (1, 0, ["minutes"])


def _served(tmp_path: Path, monkeypatch):
    """The server and a call through it, as (text payload, structured payload)."""
    pytest.importorskip("mcp")
    import asyncio
    import json

    from mrag.mcp.server import build_fastmcp

    ctx = _seed_mcp_project(tmp_path, monkeypatch)
    server = build_fastmcp(ctx.effective)

    def call(tool, arguments):
        answer = asyncio.run(server.call_tool(tool, arguments))
        blocks, *structured = answer if isinstance(answer, tuple) else (answer,)
        assert len(blocks) == 1
        payload = json.loads(blocks[0].text)
        for part in structured:
            assert part == payload, "a result says one thing in both places"
        return payload

    return ctx, server, call


def test_an_argument_the_tool_does_not_have_is_named_and_the_work_is_done(tmp_path: Path, monkeypatch):
    """`names` written for `name` lists every document, and the answer says so."""
    _, _, call = _served(tmp_path, monkeypatch)

    plain = call("list_documents", {})
    misnamed = call("list_documents", {"names": ["minutes"], "chatInput": "typed words"})

    assert misnamed.pop("ignored_arguments") == ["chatInput", "names"]
    assert misnamed == plain
    assert plain["returned"] == 1


def test_every_tool_names_what_it_ignored_and_never_its_value(tmp_path: Path, monkeypatch):
    """The tool without arguments included."""
    import asyncio

    ctx, server, call = _served(tmp_path, monkeypatch)
    document = list_documents_tool(ctx)["documents"][0]["document_id"]
    chunk = inspect_chunks_tool(ctx, document_id=document)["chunks"][0]["chunk_id"]
    monkeypatch.setattr("mrag.mcp.server.search_tool", lambda ctx, **_: {"results": []})
    known = {"query": "guide", "document_id": document, "chunk_id": chunk}

    tools = asyncio.run(server.list_tools())
    assert len(tools) == 7
    for tool in tools:
        required = {key: known[key] for key in tool.inputSchema.get("required", [])}
        plain = call(tool.name, required)
        assert "ignored_arguments" not in plain, tool.name
        told = call(tool.name, {**required, "toolCallId": "call-1", "chatInput": "typed words"})
        assert told.pop("ignored_arguments") == ["chatInput", "toolCallId"], tool.name
        assert told == plain, tool.name
    # What another tool has is not what this one has.
    assert call("list_profiles", {"name": ["guide"]})["ignored_arguments"] == ["name"]


def test_the_ignored_arguments_pass_the_servers_own_checks(tmp_path: Path, monkeypatch):
    """Through the protocol handler, which holds a result to the schema the tool
    advertises; a call that fails says why, as before."""
    import asyncio

    _, server, _ = _served(tmp_path, monkeypatch)
    from mcp.types import CallToolRequest, CallToolRequestParams

    handler = server._mcp_server.request_handlers[CallToolRequest]

    def request(arguments):
        params = CallToolRequestParams(name="list_documents", arguments=arguments)
        return asyncio.run(handler(CallToolRequest(method="tools/call", params=params))).root

    told = request({"names": ["minutes"]})
    assert told.isError is False
    assert '"ignored_arguments"' in told.content[0].text
    failed = request({"names": ["minutes"], "limit": 100000})
    assert failed.isError is True
    assert "ignored_arguments" not in failed.content[0].text


def test_list_profiles_tool(tmp_path: Path, monkeypatch):
    ctx = _seed_mcp_project(tmp_path, monkeypatch)

    payload = list_profiles_tool(ctx)

    assert payload["default_profile"] == "default"
    assert payload["profiles"][0]["name"] == "default"
    assert payload["profiles"][0]["retrieval_strategy"] == "hybrid"


def test_search_tool_keyword(tmp_path: Path, monkeypatch):
    ctx = _seed_mcp_project(tmp_path, monkeypatch)

    payload = search_tool(ctx, query="alpha", strategy="keyword", top_k=3)

    assert payload["strategy"] == "keyword"
    assert payload["result_count"] == 1
    assert payload["results"][0]["chunk_id"] == "c1"
    assert payload["results"][0]["filename"] == "manual.txt"


def test_search_tool_rejects_top_k_above_limit(tmp_path: Path, monkeypatch):
    ctx = _seed_mcp_project(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="top_k"):
        search_tool(ctx, query="alpha", strategy="keyword", top_k=999)


def test_search_tool_resolves_defaults_from_requested_profile(tmp_path: Path, monkeypatch):
    import yaml
    import mrag.mcp.tools as tools_module

    ctx = _seed_mcp_project(tmp_path, monkeypatch)
    default_path = ctx.project_dir / "profiles" / "default.yaml"
    alternate_path = ctx.project_dir / "profiles" / "alternate.yaml"
    profile_data = yaml.safe_load(default_path.read_text(encoding="utf-8"))
    profile_data["name"] = "alternate"
    profile_data["retrieval"].update({"strategy": "keyword", "top_k": 9})
    alternate_path.write_text(
        yaml.safe_dump(profile_data, sort_keys=False),
        encoding="utf-8",
    )

    captured = {}

    def fake_run_retrieval(**kwargs):
        captured.update(kwargs)
        return type(
            "Run",
            (),
            {
                "results": [],
                "profile_name": "alternate",
                "strategy": "keyword",
                "reranked": False,
                "keyword_arm": None,
            },
        )()

    monkeypatch.setattr(tools_module, "run_retrieval", fake_run_retrieval)

    payload = search_tool(ctx, query="alpha", profile="alternate")

    assert payload["profile"] == "alternate"
    assert captured["profile_name"] == "alternate"
    assert captured["strategy"] is None
    assert captured["top_k"] == 9


def test_inspect_document_tool(tmp_path: Path, monkeypatch):
    ctx = _seed_mcp_project(tmp_path, monkeypatch)

    payload = inspect_document_tool(ctx, document_id="d1")

    assert payload["document"]["filename"] == "manual.txt"
    assert payload["profiles"][0]["name"] == "default"


def test_inspect_chunk_tool_includes_content(tmp_path: Path, monkeypatch):
    ctx = _seed_mcp_project(tmp_path, monkeypatch)

    payload = inspect_chunk_tool(ctx, chunk_id="c1")

    assert payload["content"] == "alpha beta gamma"
    assert payload["metadata"]["heading_path"] == ["Manual", "Alpha"]
