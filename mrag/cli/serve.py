from pathlib import Path
from typing import Optional

import typer

from mrag.cli._console import make_console
from mrag.config.profile import load_profile, validate_effective_tokenizer
from mrag.config.project import load_project_config
from mrag.db.connection import find_db
from mrag.db.qdrant import make_client

console = make_console()


def serve(
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="Profile name"),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8000, "--port", help="Bind port"),
    no_rerank: bool = typer.Option(False, "--no-rerank", help="Disable reranking for all API requests"),
) -> None:
    """Start the MRAG API server."""
    import uvicorn

    from mrag.api.app import create_app

    project_dir = Path.cwd()

    try:
        config = load_project_config(project_dir)
    except FileNotFoundError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1)

    profile_name = profile or config.default_profile

    try:
        prof = load_profile(profile_name, project_dir)
        validate_effective_tokenizer(prof, config.fts_tokenizer)
    except (FileNotFoundError, ValueError) as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1)

    try:
        find_db(project_dir)
    except FileNotFoundError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1)

    if config.qdrant.mode != "local":
        try:
            make_client(
                mode=config.qdrant.mode,
                host=config.qdrant.host,
                port=config.qdrant.port,
            )
        except ConnectionError as e:
            console.print(f"[red]Error:[/red] Qdrant not reachable: {e}")
            raise typer.Exit(1)

    reranker = None
    if prof.rerank.enabled and not no_rerank:
        if prof.retrieval.strategy == "parent_child":
            console.print(
                "[yellow]WARN[/yellow]  rerank.enabled=true with strategy: parent_child. "
                "Reranking scores parent chunks (~3000 chars) after parent resolution. "
                "BERT-based rerankers truncate at 512 tokens, discarding most parent content. "
                "Consider disabling rerank for parent_child profiles."
            )
        from mrag.core.reranking import get_reranker
        try:
            console.print(f"Loading reranker: [bold]{prof.rerank.model}[/bold]...")
            reranker = get_reranker(prof.rerank)
            console.print("[green]✓[/green] Reranker loaded")
        except ImportError as e:
            console.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(1)

    app = create_app(
        project_dir=project_dir,
        profile_name=profile_name,
        config=config,
        reranker=reranker,
        reranking_allowed=not no_rerank,
    )

    rerank_status = "disabled (--no-rerank)" if no_rerank else (
        "enabled" if prof.rerank.enabled else "disabled (profile)"
    )
    console.print(
        f"[green]Starting MRAG API server[/green] on [cyan]http://{host}:{port}[/cyan]"
    )
    console.print(f"Profile: [bold]{profile_name}[/bold]  |  Docs: http://{host}:{port}/docs")
    console.print(f"Knowledge ID: [bold]{config.knowledge_id}[/bold]")
    console.print(f"Reranking: [bold]{rerank_status}[/bold]")

    uvicorn.run(app, host=host, port=port)
