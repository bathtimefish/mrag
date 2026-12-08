# Recursive directory ingestion

Use `mrag add <DIRECTORY> --recursive` to register a directory tree as
independent mrag documents. Recursive add performs extraction and catalog
registration only; it never starts `mrag index` implicitly.

Supported source files are plain text (`.txt`), Markdown (`.md`) and
`.markdown`. Use include rules when a source tree also contains unrelated file
types.

mrag does not convert documents. Formats that need a conversion engine — `.pdf`,
`.html`, `.htm`, `.docx`, `.pptx`, `.xlsx` — are reported as `failed` items with
`requires external conversion to Markdown`. Convert them first (docling for PDF,
MarkItDown for Office formats) and add the resulting Markdown. A single
unconvertible file does not stop the run: the remaining sources are still
ingested and the command exits 3.

## Safe workflow

Preview the exact selection first. Globs must be quoted so the shell passes them
to mrag unchanged.

```bash
# Preview without changing mrag.db or data/documents/.
mrag add /path/to/documents --recursive --dry-run --json \
  --include '**/*.md' --include '**/*.markdown' --include '**/*.txt' \
  --exclude 'drafts/'

# Apply the reviewed selection.
mrag add /path/to/documents --recursive --json \
  --include '**/*.md' --include '**/*.markdown' --include '**/*.txt' \
  --exclude 'drafts/'

# Index is a separate, explicit stage.
mrag index
```

A directory argument without `--recursive` is rejected. Directory-only options
such as `--include`, `--exclude`, `--hidden`, `--follow-symlinks`, `--dry-run`,
and `--strict` are likewise rejected for a single-file source.

## Path selection

All matching uses normalized POSIX paths relative to the supplied source root.
Candidates and report items are sorted by that relative path, so the same tree
produces deterministic reporting.

Selection is evaluated in this order:

1. When one or more `--include` rules are present, require a match against at
   least one of them.
2. Reject every `--exclude` match. This is a hard exclusion.
3. Apply rules from `.mragignore` at the source root in file order. A later
   `!pattern` can re-include a path ignored by an earlier `.mragignore` rule,
   but cannot override `--exclude`.

Both `--include` and `--exclude` are repeatable. `*` stays within one path
component, `**` crosses directories, `?` matches one character, and a trailing
`/` covers a directory subtree. A pattern without `/` matches that name at any
depth.

Example `.mragignore`:

```gitignore
# Ignore generated and draft trees.
generated/
drafts/

# Retain one reviewed draft.
!drafts/approved.md
```

`.mragignore` must be a regular, non-symlink UTF-8 file no larger than 1 MiB.
The ignore file itself is never ingested.

## Traversal safeguards

- Dot-prefixed path components are skipped by default. Pass `--hidden` to
  include them.
- Symbolic links are skipped by default. Pass `--follow-symlinks` only for a
  trusted tree. mrag detects directory cycles and ingests each canonical file
  target at most once.
- The project's `data/` subtree is always skipped, including symlink aliases.
  A source root inside that subtree is rejected. This prevents mrag from
  ingesting its own retained artifacts.
- The project's `identities/` directory is reserved for the names mrag gives
  sources outside the project (`identities/external/...`) and documents whose
  path is unknown (`identities/legacy/...`). It is always skipped, a source root
  inside it is rejected, and a single file inside it is refused with
  `source_identity_reserved_path`. `mrag init` puts a README there; if the
  directory is missing, the next `add` that writes recreates it.
- A file or directory name holding a backslash (`a\b.md`), which Linux and
  macOS allow, is refused with `source_identity_not_portable`, alone or within
  a recursive add, whose other files are still added. mrag reads `\` as a path
  separator on every platform, so such a name would otherwise take the identity
  of `a/b.md` and replace that document. Rename the file to add it.
- Everything else the project keeps for itself at its root is skipped too,
  silently: `mrag.yaml`, `kb_information.yaml`, `mrag.db` (and the `mrag.db-*`
  files beside it) and the directories `profiles/`, `qdrant/`, `logs/` and
  `cache/`. So `mrag add . --recursive` in a project that is also the directory
  your documents are in takes the documents and nothing else. The names are the
  project's own only at its root (`docs/profiles/` is an ordinary directory),
  and a source root inside one of them is rejected. Before 1.7.3 these files
  were counted as failed sources and `profiles/context_prompt.txt` was
  ingested as a document.
- Non-regular files are ignored.

## Duplicates and replacement

Content identity uses SHA-256. A file whose content is already registered —
from this source, from another path, or as a document migrated from before
source identities — is reported as `skipped_duplicate` and is not an error.
Changed content at a registered source replaces the retained extraction under
the same document ID. Pass `--force` only when unchanged content must be
extracted again; mrag preserves the existing document ID, and a document matched
by content keeps its own source identity. External directory ingestion registers
an opaque root key, so later single-file additions can find the same source.

Files are read and extracted one at a time, then persisted one at a time; no
step runs concurrently. The final report remains in stable relative-path order.

## JSON report and exit codes

Use `--json` for automation. It emits one object with a summary and one item per
candidate or scan issue:

```json
{
  "schema_version": 1,
  "command": "add",
  "status": "partial",
  "summary": {"added": 4, "skipped": 2, "failed": 1, "cancelled": 0},
  "items": [
    {"source": "manuals/a.md", "status": "added", "document_id": "...",
     "original_sha256": "...", "warnings": [], "error": null},
    {"source": "manuals/b.md", "status": "skipped_duplicate", "document_id": "...",
     "original_sha256": "...", "warnings": [], "error": null},
    {"source": "manuals/c.pdf", "status": "failed", "document_id": null,
     "original_sha256": null, "warnings": [],
     "error": {"code": "prepare_failed",
               "message": "Unsupported file type: .pdf (requires external conversion to Markdown)"}}
  ],
  "index_started": false,
  "recursive": true,
  "dry_run": false
}
```

`original_sha256` is the SHA-256 of the file for the `added` and
`skipped_duplicate` items of a recursive add and `null` for every other item.
`warnings` is a list of strings, empty when there is nothing to report. With
`--dry-run`, a file the run would try to add has `status: "planned"`, and a file
in an unsupported format is `failed` with the code `unsupported_source`
(`prepare_failed` without `--dry-run`). The top-level `status` is `success`,
`partial`, `error` (every item failed) or `cancelled`.

A source root the scan refuses — one inside `data/`, `identities/` or another of
the project's own directories, a symlinked directory without
`--follow-symlinks`, an invalid `--include` or `--exclude` glob, an unusable
`.mragignore` — is reported as one `failed` item with the code
`directory_scan_failed`, and the command exits 1. A source that does not exist,
a working directory that is not an initialised project, and invalid usage
produce no report; with `--json` they emit
`{"schema_version": 1, "command": "add", "status": "error", "error": {"code": "...", "message": "..."}}`.

| Exit code | Meaning |
|---:|---|
| `0` | No failed items. Added and duplicate-skipped items may both be present. |
| `3` | Partial success in the default best-effort mode. Successful documents remain registered. |
| `1` | Every item failed (a refused source root is one failed item), or at least one item failed with `--strict`. Also: the source does not exist, or the command was not run inside an initialised project. |
| `2` | Invalid CLI usage. |
| `130` | Interrupted: the run stopped at a file boundary. See below. |

`--strict` changes the exit code; it does not make ingestion atomic and does not
roll back earlier successes. After correcting failed items, rerun the command:
previous successes safely become `skipped_duplicate` unless `--force` is used.

## Stopping a run

A recursive add stops at the next file boundary when it receives `SIGINT`
(Ctrl-C) or `SIGTERM` — what `timeout`, cron, systemd and service wrappers
send. Files already added are kept, the files not reached are reported as
`cancelled` (counted in `summary.cancelled`), the report says
`status: "cancelled"` and the exit code is 130. Running the command again
finishes the work: earlier successes become `skipped_duplicate`. A second
signal ends the process at once, with no report.

Run `mrag index` only after the ingestion report is acceptable. See the
[tutorial](./tutorial.md) for the full add → index → search lifecycle.
