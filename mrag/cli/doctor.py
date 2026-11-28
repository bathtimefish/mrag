"""mrag doctor — runtime environment health check.

This command verifies that the system-level dependencies mrag needs to operate
are present and working. It is intentionally project-agnostic: project-level
configuration (mrag.yaml, profiles, Qdrant mode/host, embedding endpoint) is
the responsibility of the individual project commands at runtime.

Doctor checks:
  - SQLite version (>= 3.35.0)
  - SQLite FTS5 trigram tokenizer
  - apsw (optional; the `vaporetto` extra, which `mrag init` needs to choose vaporetto)
  - sqlite-vaporetto native library (optional)
  - which SQLite runs sqlite-vaporetto: Python's sqlite3, or apsw where it cannot load extensions
  - Ollama default endpoint (http://localhost:11434) reachability
  - Ollama version (0.40.4+ serves EmbeddingGemma 2, the model `mrag init` writes)
"""
import importlib.util
import re
import sqlite3
from typing import Callable

from rich.markup import escape

from mrag.cli._console import make_console

console = make_console()

_OK = "[green]OK   [/green]"
_WARN = "[yellow]WARN [/yellow]"
_ERR = "[red]ERROR[/red]"

_OLLAMA_DEFAULT_ENDPOINT = "http://localhost:11434"
# The first Ollama release that runs EmbeddingGemma 2's GGUF tags.
_EMBEDDINGGEMMA_2_OLLAMA = (0, 40, 4)


# A check's message is plain text, printed through Rich: escaped, so that a
# bracket in it — `'.[vaporetto]'`, a path — is shown rather than taken for
# markup and dropped.


def _check(label: str, fn: Callable[[], tuple[bool, str]]) -> bool:
    try:
        ok, msg = fn()
        badge = _OK if ok else _ERR
        console.print(f"  {badge}  {label}: {escape(msg)}")
        return ok
    except Exception as e:
        console.print(f"  {_ERR}  {label}: {escape(str(e))}")
        return False


def _check_warn(label: str, fn: Callable[[], tuple[bool, str]]) -> bool:
    """Like _check but uses WARN instead of ERROR on failure (for optional components)."""
    try:
        ok, msg = fn()
        badge = _OK if ok else _WARN
        console.print(f"  {badge}  {label}: {escape(msg)}")
        return ok
    except Exception as e:
        console.print(f"  {_WARN}  {label}: {escape(str(e))}")
        return False


def _check_sqlite_version() -> tuple[bool, str]:
    ver_str = sqlite3.sqlite_version
    parts = [int(x) for x in ver_str.split(".")]
    ok = (parts[0], parts[1], parts[2]) >= (3, 35, 0)
    return ok, f"{ver_str}" + ("" if ok else " (need 3.35.0+)")


def _check_fts5_trigram() -> tuple[bool, str]:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE t USING fts5(content, tokenize='trigram')"
        )
        conn.execute("INSERT INTO t VALUES ('hello world')")
        rows = conn.execute("SELECT * FROM t WHERE t MATCH 'ello'").fetchall()
        ok = len(rows) == 1
        return ok, "trigram tokenizer works" if ok else "trigram returned no results"
    finally:
        conn.close()


_APSW_INSTALL_HINT = "uv pip install -e '.[vaporetto]'"


def _apsw_version() -> str | None:
    """Installed apsw version, or None when the module is absent."""
    if importlib.util.find_spec("apsw") is None:
        return None
    import apsw
    return apsw.apswversion()


def _check_apsw() -> tuple[bool, str]:
    """apsw is what `mrag init` loads sqlite-vaporetto with before choosing it,
    and what runs the extension where Python's sqlite3 cannot load extensions.

    Reported on its own line rather than folded into the vaporetto check: there
    a project configured for vaporetto fails at search time with "APSW is not
    installed", and that has to be visible here even when the library check
    stops early (for example on an ambiguous library location).
    """
    version = _apsw_version()
    if version is None:
        return False, (
            f"not installed — mrag init chooses vaporetto only with it ({_APSW_INSTALL_HINT}); "
            "an existing vaporetto project runs without it only where Python's sqlite3 can load extensions"
        )
    return True, version


def _check_vaporetto() -> tuple[bool, str]:
    from mrag.db.tokenizer import (
        VaporettoLibraryAmbiguityError,
        find_vaporetto_lib,
        probe_vaporetto,
    )
    try:
        lib = find_vaporetto_lib()
    except VaporettoLibraryAmbiguityError as exc:
        return False, str(exc)
    if lib is None:
        return False, "library not found (optional — place libsqlite_vaporetto in ~/.mrag/extensions/)"
    if _apsw_version() is None:
        return False, f"found at {lib} but apsw is not installed, so mrag init will not choose it ({_APSW_INSTALL_HINT})"
    if not probe_vaporetto(lib):
        return False, f"found at {lib} but failed to load"
    return True, f"ready ({lib.name})"


def _check_vaporetto_runtime() -> tuple[bool, str]:
    """Which SQLite this process would run sqlite-vaporetto on.

    A warning on apsw: there each keyword search opens its own connection, so
    the API server builds the extension's model again for every one.
    """
    from mrag.db.connection import VAPORETTO_RUNTIME_SQLITE3, vaporetto_runtime
    from mrag.db.tokenizer import find_vaporetto_lib

    lib = find_vaporetto_lib()
    if vaporetto_runtime(lib) == VAPORETTO_RUNTIME_SQLITE3:
        return True, f"Python's sqlite3 (SQLite {sqlite3.sqlite_version})"
    if _apsw_version() is None:
        return False, "nothing: Python's sqlite3 cannot load extensions here and apsw is not installed"
    import apsw
    return False, (
        f"apsw (SQLite {apsw.sqlitelibversion()}): Python's sqlite3 cannot load extensions here, "
        "so every keyword search of the API server builds Vaporetto's model again, about 2 to 3 s"
    )


def _vaporetto_library_present() -> bool:
    from mrag.db.tokenizer import VaporettoLibraryAmbiguityError, find_vaporetto_lib

    try:
        return find_vaporetto_lib() is not None
    except VaporettoLibraryAmbiguityError:
        return False


def _check_ollama() -> tuple[bool, str]:
    """Simple alive check against the default Ollama endpoint."""
    import httpx

    from mrag.core.ollama_client import send_preferring_ipv4_loopback
    try:
        resp = send_preferring_ipv4_loopback(
            httpx.get, f"{_OLLAMA_DEFAULT_ENDPOINT}/api/version", timeout=3.0
        )
        resp.raise_for_status()
        return True, f"running at {_OLLAMA_DEFAULT_ENDPOINT}"
    except Exception as e:
        return False, f"not reachable at {_OLLAMA_DEFAULT_ENDPOINT}: {e}"


def _check_ollama_version() -> tuple[bool, str]:
    """Whether the default endpoint's Ollama can serve the model `mrag init` writes.

    A warning rather than an error: an older Ollama still serves bge-m3, and a
    project may name it."""
    import httpx

    from mrag.core.ollama_client import send_preferring_ipv4_loopback

    version = send_preferring_ipv4_loopback(
        httpx.get, f"{_OLLAMA_DEFAULT_ENDPOINT}/api/version", timeout=3.0
    ).json()["version"]
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    required = ".".join(map(str, _EMBEDDINGGEMMA_2_OLLAMA))
    if match is None:
        return False, f"{version} — cannot tell whether it serves EmbeddingGemma 2, which needs {required}+"
    if tuple(int(part) for part in match.groups()) < _EMBEDDINGGEMMA_2_OLLAMA:
        return False, (
            f"{version} — EmbeddingGemma 2, the embedding model mrag init writes, needs {required}+; "
            "upgrade Ollama, or set embedding.model: bge-m3 and delete embedding.query_prefix"
        )
    return True, version


def doctor() -> None:
    """Check that the mrag runtime environment is healthy.

    This is a system-level check independent of any specific project. Project
    configuration (mrag.yaml, profiles) is validated by individual commands at
    runtime — `mrag doctor` only confirms that the underlying tools mrag needs
    are present and working.
    """
    console.print("[bold]MRAG Environment Check[/bold]\n")

    console.print("[bold]SQLite[/bold]")
    _check("version (3.35.0+)", _check_sqlite_version)
    _check("FTS5 trigram tokenizer", _check_fts5_trigram)
    _check_warn("apsw (optional, vaporetto extra)", _check_apsw)
    _check_warn("sqlite-vaporetto (optional)", _check_vaporetto)
    if _vaporetto_library_present():
        _check_warn("sqlite-vaporetto runs on", _check_vaporetto_runtime)

    console.print()
    console.print("[bold]Ollama[/bold]")
    if _check(f"endpoint ({_OLLAMA_DEFAULT_ENDPOINT})", _check_ollama):
        _check_warn("version (0.40.4+ for EmbeddingGemma 2)", _check_ollama_version)
