"""The CLI never breaks a printed message with a newline of its own.

Off a terminal rich assumes 80 columns, and a message holding a long path used
to reach the reader split in two, whatever the platform: how long the
temporary directory's path was decided where the break fell.
"""
from __future__ import annotations

from rich.table import Table
from typer.testing import CliRunner

from mrag.cli import app
from mrag.cli._console import make_console

runner = CliRunner()

# Long enough that the message cannot fit in 80 columns on any machine.
_LONG = "a-directory-name-long-enough-to-push-the-message-past-eighty-columns"


def test_an_error_on_stderr_keeps_a_long_path_on_one_line(tmp_path):
    missing = tmp_path / _LONG / "nope"
    result = runner.invoke(app, ["registry", "generate", str(missing)], catch_exceptions=False)
    assert result.exit_code == 1
    assert f"Error: {missing} does not exist or is not a directory\n" in result.stderr


def test_an_error_on_stdout_keeps_a_long_path_on_one_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    missing = tmp_path / _LONG / "missing.json"
    result = runner.invoke(app, ["init", "--kb-info-json", str(missing), "--non-interactive"])
    assert result.exit_code == 1
    assert f"Error: kb-info-json file not found: {missing}\n" in result.stdout


def test_a_table_still_lays_out_to_the_console_width(capsys):
    console = make_console()
    console.width = 40
    table = Table("key", "value")
    table.add_row("name", "a value long enough to need a second line in its cell")
    console.print(table)
    lines = capsys.readouterr().out.splitlines()
    assert lines and all(len(line) <= 40 for line in lines)
    assert any("second line" in line for line in lines[4:])
