"""The memorymesh command: subcommands, and what each one opens."""

import subprocess
import sys

import pytest

from memorymesh import cli, paths


def test_help_lists_the_subcommands():
    out = subprocess.run([sys.executable, "-m", "memorymesh", "--help"],
                         capture_output=True, text=True, check=True).stdout
    for command in ("ui", "demo", "mcp"):
        assert command in out


def test_ui_serves_the_personal_memory_and_demo_a_separate_one(monkeypatch):
    served = {}
    monkeypatch.setattr(cli, "_serve", lambda app, host, port, what: served.update(
        state=app.state.memory, port=port))
    assert cli.main(["ui"]) == 0
    assert served["state"].db_path == paths.personal_db() and not served["state"].demo
    assert served["port"] == 8765

    assert cli.main(["demo", "--port", "9000"]) == 0
    st = served["state"]
    assert st.db_path == paths.demo_db() and st.demo and served["port"] == 9000
    assert st.memory.store.subjects()  # the story was loaded


def test_demo_refuses_the_personal_memory(capsys):
    assert cli.main(["demo", "--db", paths.default_personal_db()]) == 2
    assert "database of its own" in capsys.readouterr().err


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 1
    assert "usage" in capsys.readouterr().out
