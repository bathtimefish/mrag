from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Optional

import typer

from mrag.cli._console import make_console
from mrag.config.project import ProjectConfig, load_project_config
from mrag.core.ingestion.directory import DirectoryCandidate, scan_directory
from mrag.core.interrupt import CANCELLED_EXIT, Interrupt
from mrag.core.ingestion.source_identity import NotPortableError, ReservedPathError, SchemeUnsupportedError
from mrag.core.ingestion.document import (
    DuplicateDocumentError,
    PreparedDocument,
    add_document,
    hash_document,
    persist_prepared_document,
    prepare_document,
)
from mrag.extractors import detect_source_type, get_extractor

console = make_console()


def add(
    path: Path = typer.Argument(..., help="File or directory to add (txt, md)"),
    force: bool = typer.Option(False, "--force", help="Re-add if already registered."),
    recursive: bool = typer.Option(False, "--recursive", help="Recursively add a directory."),
    include: Optional[list[str]] = typer.Option(None, "--include", help="Repeatable relative-path glob."),
    exclude: Optional[list[str]] = typer.Option(None, "--exclude", help="Repeatable relative-path glob."),
    hidden: bool = typer.Option(False, "--hidden", help="Include dot-prefixed paths."),
    follow_symlinks: bool = typer.Option(False, "--follow-symlinks", help="Follow links with cycle protection."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Validate without modifying the project."),
    strict: bool = typer.Option(False, "--strict", help="Fail when any recursive item fails."),
    json_output: bool = typer.Option(False, "--json", help="Emit one machine-readable JSON object."),
) -> None:
    """Add one document or recursively ingest a directory without indexing."""
    if not path.exists():
        _fatal(f"File not found: {path}", json_output, "source_not_found")

    is_directory = path.is_dir()
    if is_directory and not recursive:
        _fatal("A directory source requires --recursive", json_output, "directory_requires_recursive", 2)
    if recursive and not is_directory:
        _fatal("--recursive requires a directory source", json_output, "recursive_source_not_directory", 2)
    if not recursive and (include or exclude or hidden or follow_symlinks or dry_run or strict):
        _fatal("Directory options require --recursive", json_output, "recursive_option_requires_recursive", 2)

    project_dir = Path.cwd()
    try:
        config = load_project_config(project_dir)
    except FileNotFoundError as error:
        _fatal(str(error), json_output, "project_not_initialized")

    if recursive:
        report = _add_directory(
            path,
            project_dir,
            config,
            force,
            include or [],
            exclude or [],
            hidden,
            follow_symlinks,
            dry_run,
        )
        _render_report(report, json_output, dry_run)
        if report["status"] == "cancelled":
            raise typer.Exit(CANCELLED_EXIT)
        if report["summary"]["failed"]:
            successful = len(report["items"]) - report["summary"]["failed"]
            raise typer.Exit(1 if strict or successful == 0 else 3)
        return

    _add_single(path, project_dir, config, force, json_output)


def _add_single(
    path: Path,
    project_dir: Path,
    config: ProjectConfig,
    force: bool,
    json_output: bool,
) -> None:
    try:
        document_id, warnings = add_document(
            file_path=path.resolve(),
            project_dir=project_dir,
            config=config,
            force=force,
        )
    except DuplicateDocumentError as error:
        item = _item(str(path), "skipped_duplicate", document_id=error.document_id)
        _render_report(_report([item], False, False), json_output, False)
        return
    except ReservedPathError as error:
        _fatal(str(error), json_output, "source_identity_reserved_path")
    except NotPortableError as error:
        _fatal(str(error), json_output, "source_identity_not_portable")
    except SchemeUnsupportedError as error:
        _fatal(str(error), json_output, "source_identity_scheme_unsupported", 2)
    except (OSError, ValueError) as error:
        _fatal(str(error), json_output, "add_failed")

    item = _item(str(path), "added", document_id=document_id, warnings=warnings)
    _render_report(_report([item], False, False), json_output, False)


def _add_directory(
    source_root: Path,
    project_dir: Path,
    config: ProjectConfig,
    force: bool,
    include: list[str],
    exclude: list[str],
    hidden: bool,
    follow_symlinks: bool,
    dry_run: bool,
) -> dict[str, Any]:
    try:
        scan = scan_directory(
            project_dir,
            source_root,
            include=include,
            exclude=exclude,
            hidden=hidden,
            follow_symlinks=follow_symlinks,
        )
    except ValueError as error:
        return _report([_failed(str(source_root), "directory_scan_failed", str(error))], True, dry_run)

    items: dict[str, dict[str, Any]] = {
        issue.relative_path: _failed(issue.relative_path, issue.code, issue.message)
        for issue in scan.issues
    }
    if dry_run:
        for candidate in scan.candidates:
            try:
                get_extractor(detect_source_type(candidate.source_path))
                items[candidate.relative_path] = _item(candidate.relative_path, "planned")
            except ValueError as error:
                items[candidate.relative_path] = _failed(candidate.relative_path, "unsupported_source", str(error))
        return _report(_ordered_items(items), True, True)

    prepared: dict[str, PreparedDocument] = {}
    for candidate in scan.candidates:
        try:
            file_hash = hash_document(candidate.source_path)
            prepared[candidate.relative_path] = prepare_document(
                candidate.source_path,
                file_hash=file_hash,
            )
        except (OSError, ValueError) as error:
            items[candidate.relative_path] = _failed(candidate.relative_path, "prepare_failed", str(error))

    # Installed after the scan and before the first write: a SIGTERM from a
    # supervisor ends the run at the next file boundary, and the files not
    # reached are reported as cancelled instead of silently left out. Each
    # file is its own transaction, so nothing is half-written.
    interrupt = Interrupt().install()
    cancelled = False
    try:
        for candidate in scan.candidates:
            if candidate.relative_path in items:
                continue
            if cancelled or interrupt.is_cancelled():
                cancelled = True
                items[candidate.relative_path] = _item(candidate.relative_path, "cancelled")
                continue
            _persist_candidate(candidate, prepared, items, project_dir, config, force, source_root)
    finally:
        interrupt.restore()
    return _report(_ordered_items(items), True, False, cancelled=cancelled)


def _persist_candidate(
    candidate: DirectoryCandidate,
    prepared: dict[str, PreparedDocument],
    items: dict[str, dict[str, Any]],
    project_dir: Path,
    config: ProjectConfig,
    force: bool,
    source_root: Path,
) -> None:
    document = prepared.get(candidate.relative_path)
    if document is None:
        items[candidate.relative_path] = _failed(candidate.relative_path, "prepare_failed", "Source was not prepared")
        return
    try:
        document_id, warnings = persist_prepared_document(
            document,
            project_dir,
            config,
            force=force,
            source_root=source_root,
        )
        items[candidate.relative_path] = _item(
            candidate.relative_path,
            "added",
            document_id=document_id,
            original_sha256=document.file_hash,
            warnings=warnings,
        )
    except DuplicateDocumentError as error:
        items[candidate.relative_path] = _item(
            candidate.relative_path,
            "skipped_duplicate",
            document_id=error.document_id,
            original_sha256=document.file_hash,
        )
    except ReservedPathError as error:
        items[candidate.relative_path] = _failed(
            candidate.relative_path, "source_identity_reserved_path", str(error)
        )
    except NotPortableError as error:
        items[candidate.relative_path] = _failed(
            candidate.relative_path, "source_identity_not_portable", str(error)
        )
    except (OSError, ValueError) as error:
        items[candidate.relative_path] = _failed(candidate.relative_path, "persist_failed", str(error))


def _item(
    source: str,
    status: str,
    *,
    document_id: str | None = None,
    original_sha256: str | None = None,
    warnings: Iterable[str] = (),
) -> dict[str, Any]:
    return {
        "source": source,
        "status": status,
        "document_id": document_id,
        "original_sha256": original_sha256,
        "warnings": list(warnings),
        "error": None,
    }


def _failed(source: str, code: str, message: str) -> dict[str, Any]:
    item = _item(source, "failed")
    item["error"] = {"code": code, "message": message}
    return item


def _ordered_items(items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [items[source] for source in sorted(items)]


def _report(items: list[dict[str, Any]], recursive: bool, dry_run: bool, *, cancelled: bool = False) -> dict[str, Any]:
    added = sum(item["status"] == "added" for item in items)
    skipped = sum(item["status"] == "skipped_duplicate" for item in items)
    failed = sum(item["status"] == "failed" for item in items)
    not_reached = sum(item["status"] == "cancelled" for item in items)
    if cancelled:
        status = "cancelled"
    else:
        status = "success" if failed == 0 else ("error" if failed == len(items) else "partial")
    return {
        "schema_version": 1,
        "command": "add",
        "status": status,
        "summary": {"added": added, "skipped": skipped, "failed": failed, "cancelled": not_reached},
        "items": items,
        "index_started": False,
        "recursive": recursive,
        "dry_run": dry_run,
    }


def _render_report(report: dict[str, Any], json_output: bool, dry_run: bool) -> None:
    if json_output:
        typer.echo(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
        return
    for item in report["items"]:
        if item["status"] == "added":
            console.print(f"[green]✓[/green] Added [cyan]{item['source']}[/cyan]")
        elif item["status"] == "skipped_duplicate":
            console.print(f"[yellow]Skipped:[/yellow] {item['source']} already exists")
        elif item["status"] == "planned":
            console.print(f"Would add [cyan]{item['source']}[/cyan]")
        elif item["status"] == "cancelled":
            console.print(f"[yellow]Cancelled:[/yellow] {item['source']} was not reached")
        else:
            console.print(f"[red]Failed:[/red] {item['source']}: {item['error']['message']}")
        if item["document_id"]:
            console.print(f"  document_id: {item['document_id']}")
        for warning in item["warnings"]:
            console.print(f"[yellow]Warning:[/yellow] {warning}")
    summary = report["summary"]
    console.print(
        f"Summary: {summary['added']} added, {summary['skipped']} skipped, {summary['failed']} failed, "
        f"{summary['cancelled']} cancelled"
    )
    if report["status"] == "cancelled":
        console.print("[yellow]Interrupted:[/yellow] files already added were kept; run the command again for the rest.")
    if summary["added"] and not dry_run:
        console.print("  Run [bold]mrag index[/bold] to build the retrieval index.")


def _fatal(message: str, json_output: bool, code: str, exit_code: int = 1) -> None:
    if json_output:
        typer.echo(
            json.dumps(
                {"schema_version": 1, "command": "add", "status": "error", "error": {"code": code, "message": message}},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    else:
        console.print(f"[red]Error:[/red] {message}")
    raise typer.Exit(exit_code)
