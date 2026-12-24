from pathlib import Path

from mrag.core.embedding.base import BaseEmbeddingProvider
from mrag.core.retrieval.base import RetrievalResult
from mrag.core.retrieval.fusion import rrf_fusion, weighted_fusion
from mrag.core.retrieval.keyword import keyword_search, xhybrid_keyword_search
from mrag.core.retrieval.vector import vector_search


def hybrid_search(
    query_text: str,
    knowledge_id: str,
    profile_name: str,
    db_path: Path,
    embedding_provider: BaseEmbeddingProvider,
    qdrant_client,
    col_name: str,
    dense_top_k: int = 20,
    keyword_top_k: int = 20,
    top_k: int = 8,
    fusion: str = "rrf",
    weights: list[float] | None = None,
    tokenizer: str = "trigram",
    query_prefix: str | None = None,
) -> list[RetrievalResult]:
    vector_results = vector_search(
        query_text=query_text,
        knowledge_id=knowledge_id,
        profile_name=profile_name,
        db_path=db_path,
        embedding_provider=embedding_provider,
        qdrant_client=qdrant_client,
        col_name=col_name,
        top_k=dense_top_k,
        query_prefix=query_prefix,
    )
    keyword_results = keyword_search(
        query_text=query_text,
        knowledge_id=knowledge_id,
        profile_name=profile_name,
        db_path=db_path,
        top_k=keyword_top_k,
        tokenizer=tokenizer,
    )

    if fusion == "weighted":
        fused = weighted_fusion([vector_results, keyword_results], weights=weights)
    else:
        fused = rrf_fusion([vector_results, keyword_results])

    return fused[:top_k]


def xhybrid_search(
    query_text: str,
    knowledge_id: str,
    profile_name: str,
    db_path: Path,
    embedding_provider: BaseEmbeddingProvider,
    qdrant_client,
    col_name: str,
    dense_top_k: int = 20,
    keyword_top_k: int = 20,
    top_k: int = 8,
    fusion: str = "rrf",
    weights: list[float] | None = None,
    query_prefix: str | None = None,
    reorder: bool = True,
) -> tuple[list[RetrievalResult], dict]:
    """`hybrid_search` whose keyword arm reads a question a second time when
    its segments joined with AND find nothing (`xhybrid_keyword_search`). The
    vector arm and the fusion are `hybrid`'s. Needs a vaporetto project.

    Returns the fused results and how the keyword arm read the question.
    """
    vector_results = vector_search(
        query_text=query_text,
        knowledge_id=knowledge_id,
        profile_name=profile_name,
        db_path=db_path,
        embedding_provider=embedding_provider,
        qdrant_client=qdrant_client,
        col_name=col_name,
        top_k=dense_top_k,
        query_prefix=query_prefix,
    )
    keyword_results, keyword_arm = xhybrid_keyword_search(
        query_text=query_text,
        knowledge_id=knowledge_id,
        profile_name=profile_name,
        db_path=db_path,
        top_k=keyword_top_k,
        reorder=reorder,
    )

    if fusion == "weighted":
        fused = weighted_fusion([vector_results, keyword_results], weights=weights)
    else:
        fused = rrf_fusion([vector_results, keyword_results])

    return fused[:top_k], keyword_arm
