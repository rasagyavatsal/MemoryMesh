"""The memorymesh command: subcommands, and what each one opens."""

import subprocess
import sys
from pathlib import Path

from memorymesh import MemoryMesh, cli, paths


def test_help_lists_the_subcommands():
    out = subprocess.run([sys.executable, "-m", "memorymesh", "--help"],
                         capture_output=True, text=True, check=True).stdout
    for command in ("ui", "demo", "mcp"):
        assert command in out


def test_ui_writes_the_personal_memory_as_a_page_without_a_server(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    db = paths.default_personal_db()
    assert cli.main(["ui"]) == 0
    page = Path(db).with_suffix(".html")
    assert page.exists() and not Path(db).exists()  # nothing remembered yet: no database is created
    assert opened == [page.resolve().as_uri()]

    m = MemoryMesh(db)
    m.ingest({"subject": "laptop", "attribute": "os", "value": "macOS"})
    m.store.conn.close()
    assert cli.main(["ui", "--no-open"]) == 0
    assert "macOS" in page.read_text() and len(opened) == 1


def test_demo_writes_its_own_page_and_no_database(tmp_path, monkeypatch):
    monkeypatch.setattr("webbrowser.open", lambda url: None)
    out = tmp_path / "maya.html"
    assert cli.main(["demo", "--out", str(out)]) == 0
    assert "client-shop" in out.read_text()
    assert not list(paths.home().glob("demo.db*"))


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 1
    assert "usage" in capsys.readouterr().out
