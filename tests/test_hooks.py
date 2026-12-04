"""The prompt hook makes the memory work without the user asking: the facts a message mentions, and a reminder to store new ones."""

import json
import os

import pytest

from memorymesh import MemoryMesh, hook


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "memory.db")
    m = MemoryMesh(path)
    m.set_trust("pm", 0.8)
    m.set_trust("cto", 0.8)
    facts = [
        ("shop-db", "port", "5433", "staging", "client-shop", "pm"),
        ("shop-db", "database_name", "shop_staging", "staging", "client-shop", "pm"),
        ("shop-db", "user", "maya", "staging", "client-shop", "pm"),
        ("api", "port", "3000", "", "client-api", "pm"),
        ("laptop", "python_version", "3.12", "", "", "pm"),
        ("shop", "launch_date", "2026-09-01", "", "client-shop", "pm"),
        ("shop", "launch_date", "2026-09-08", "", "client-shop", "cto"),
    ]
    for subject, attribute, value, context, project, source in facts:
        m.ingest({"subject": subject, "attribute": attribute, "value": value, "context": context or None,
                  "project": project, "source": source, "learned_at": "2026-08-01"})
    m.store.conn.close()
    repo = tmp_path / "client-shop"
    (repo / ".git").mkdir(parents=True)
    return path, str(repo)


def ask(db, cwd, prompt):
    return hook.prompt(json.dumps({"cwd": cwd, "prompt": prompt}), db=db)


def test_a_message_brings_the_facts_it_mentions(db):
    path, repo = db
    text = ask(path, repo, "Write me the psql command to connect to the staging database")
    assert "shop-db.database_name (staging) = shop_staging" in text
    assert "shop-db.port (staging) = 5433" in text and "shop-db.user (staging) = maya" in text


def test_global_facts_show_in_every_project_and_other_projects_never_do(db):
    path, repo = db
    text = ask(path, repo, "Which python version is on my laptop, and what port does the api use?")
    assert "laptop.python_version = 3.12" in text
    assert "3000" not in text  # client-api's port belongs to another project


def test_disputed_facts_are_flagged(db):
    path, repo = db
    text = ask(path, repo, "When is the shop launch?")
    line = next(x for x in text.splitlines() if "shop.launch_date" in x)
    assert "2026-09-01" in line and "2026-09-08" in line and "disputed" in line


def test_a_message_that_states_a_fact_gets_the_reminder_and_slash_commands_get_nothing(db):
    path, repo = db
    assert ask(path, repo, "the submit button is called Send now") == hook.REMINDER
    assert ask(path, repo, "the staging database moved to port 5434").endswith(hook.REMINDER)
    assert ask(path, repo, "/remember the shop database is on port 5433") == ""
    assert ask(path, repo, "   ") == ""


@pytest.mark.parametrize("message", [
    "the shop database is on port 5433",
    "5433",
    "Postgres 16",
    "we moved staging to Fly",
    "my laptop runs python 3.12",
    "I prefer pnpm over npm",
    "always use tabs in this repo",
    "ask Maya about billing",
    "the config lives in ~/.config/shop",
    "FYI the api moved to api.shop.example",
    "staging uses a separate bucket now",
    "from now on, deploy with make release",
    "what is the staging port?",  # unsure, so the reminder stays
])
def test_messages_that_may_state_a_fact_get_the_reminder(message):
    assert hook.states_facts(message)


@pytest.mark.parametrize("message", [
    "run the tests",
    "ok",
    "go ahead",
    "yes please",
    "continue",
    "rename the submit button",
    "fix the failing test",
    "Refactor this into two functions",
    "can you explain this function",
    "show me the diff",
    "commit and push",
    "and/or check the logs please",
])
def test_requests_that_state_nothing_get_no_reminder(message):
    assert not hook.states_facts(message)


def test_a_request_still_gets_the_facts_it_mentions_without_the_reminder(db):
    path, repo = db
    text = ask(path, repo, "connect to the staging database")
    assert "shop-db.port (staging) = 5433" in text
    assert hook.REMINDER not in text
    assert ask(path, repo, "run the tests") == ""


def test_with_no_memory_yet_only_the_reminder_is_shown(db, tmp_path):
    _, repo = db
    assert ask(str(tmp_path / "missing.db"), repo, "the staging database is shop_staging") == hook.REMINDER
    assert ask(str(tmp_path / "missing.db"), repo, "run the tests") == ""
    assert not (tmp_path / "missing.db").exists()


def test_a_session_gets_the_reminder_a_limited_number_of_times(db, tmp_path, monkeypatch):
    path, repo = db
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hook, "MAX_REMINDERS", 2)

    def say(session, message):
        return hook.prompt(json.dumps({"cwd": repo, "prompt": message, "session_id": session}), db=path)

    assert say("one", "the api is on port 3001") == hook.REMINDER
    assert say("one", "run the tests") == ""  # a request uses up none of them
    assert say("one", "the api moved to port 3002") == hook.REMINDER
    assert say("one", "the api moved to port 3003") == ""
    assert "shop-db.port (staging) = 5433" in say("one", "staging database is up")  # facts still shown
    assert say("two", "the api is on port 3001") == hook.REMINDER  # another session counts anew


def test_the_reminder_count_never_fails_the_session(db, tmp_path, monkeypatch):
    path, repo = db
    blocked = tmp_path / "home"
    blocked.write_text("a file where the folder should be")
    monkeypatch.setenv("MEMORYMESH_HOME", str(blocked))
    monkeypatch.setattr(hook, "MAX_REMINDERS", 1)
    for _ in range(3):
        event = {"cwd": repo, "prompt": "the api is on port 3001", "session_id": "s1"}
        assert hook.prompt(json.dumps(event), db=path) == hook.REMINDER
    for session_id in (None, 42, "../../"):
        event = {"cwd": repo, "prompt": "the api is on port 3001", "session_id": session_id}
        assert hook.prompt(json.dumps(event), db=path) == hook.REMINDER


def test_counts_from_old_sessions_are_cleared(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path))
    folder = tmp_path / "reminders"
    folder.mkdir()
    old = folder / "old-session"
    old.write_text("3")
    os.utime(old, (0, 0))
    assert hook._remind("new-session")
    assert not old.exists() and (folder / "new-session").read_text() == "1"


# ------------------------------------------------------------- when a session starts

def start(db, cwd):
    return hook.session_start(json.dumps({"cwd": cwd, "source": "startup"}), db=db)


def test_a_session_starts_with_a_profile_of_the_project_and_global_facts(db):
    path, repo = db
    text = start(path, repo)
    profile = text.split("Open questions")[0].splitlines()
    assert profile[0] == "MemoryMesh, the user's personal memory (project 'client-shop' and global facts):"
    assert set(profile[2:5]) == {"- [client-shop] shop-db.port (staging) = 5433",
                                 "- [client-shop] shop-db.database_name (staging) = shop_staging",
                                 "- [client-shop] shop-db.user (staging) = maya"}
    assert profile[5:] == ["- laptop.python_version = 3.12"]
    assert "3000" not in text  # another project's facts are never shown


def test_the_profile_leaves_out_what_the_questions_already_show(db):
    path, repo = db
    text = start(path, repo)
    assert "launch_date of shop" in text  # the open question
    assert "shop.launch_date" not in text and "disputed" not in text


def test_the_profile_is_capped_at_a_handful_of_lines(db):
    path, repo = db
    m = MemoryMesh(path)
    for i in range(20):
        m.ingest({"subject": f"svc-{i}", "attribute": "port", "value": str(9000 + i),
                  "project": "client-shop", "source": "pm", "learned_at": "2026-08-02"})
    m.store.conn.close()
    facts = [x for x in start(path, repo).split("Open questions")[0].splitlines() if x.startswith("- ")]
    assert len(facts) == 6 and facts[-1] == "- laptop.python_version = 3.12"


def test_an_empty_memory_or_a_broken_profile_never_spoils_the_start(db, tmp_path, monkeypatch):
    path, repo = db
    empty = str(tmp_path / "empty.db")
    MemoryMesh(empty).store.conn.close()
    assert start(empty, repo) == ""

    def broken(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(MemoryMesh, "profile", broken)
    text = start(path, repo)
    assert "launch_date of shop" in text and "shop-db" not in text


# ------------------------------------------------------------- after a Bash command

def ran(db, cwd, command, stdout="", stderr="", **response):
    event = {"cwd": cwd, "hook_event_name": "PostToolUse", "tool_name": "Bash",
             "tool_input": {"command": command, "description": ""},
             "tool_response": {"stdout": stdout, "stderr": stderr, "interrupted": False,
                               "isImage": False, **response}}
    out = hook.tool_output(json.dumps(event), db=db)
    if not out:
        return ""
    answer = json.loads(out)["hookSpecificOutput"]
    assert answer["hookEventName"] == "PostToolUse" and "\n" not in answer["additionalContext"]
    return answer["additionalContext"]


BREW_INFO = """==> node: 21.7.1 → stable 22.1.0 (bottled), HEAD
Platform built on V8 to build network applications
Installed (on request)
==> Installed Versions
node 21.7.1 → 22.1.0 (2,397 files, 69.4MB) [Linked]
==> Analytics
build-error: 1,807 (30 days)
"""


@pytest.mark.parametrize("command, stdout, stderr, fact", [
    ("python3 --version", "Python 3.13.1\n", "", "python_version = 3.13.1 for this machine"),
    ("node -v", "v20.11.0\n", "", "node_version = 20.11.0"),
    ("go version", "go version go1.22.1 darwin/arm64\n", "", "go_version = 1.22.1"),
    ("java -version", "", 'openjdk version "21.0.2" 2024-01-16\nOpenJDK Runtime\n', "java_version = 21.0.2"),
    ("brew info node", BREW_INFO, "", "node_version = 21.7.1"),
    ("sw_vers", "ProductName:\tmacOS\nProductVersion:\t14.4.1\n", "", "macos_version = 14.4.1"),
    ("git config --global user.email", "me@example.com\n", "", "git_user_email = me@example.com"),
    ("uv run python --version", "Python 3.11.9\n", "", "python_version = 3.11.9 for this project's"),
    ("python3 --version && node -v", "Python 3.13.1\nv20.11.0\n", "", "node_version = 20.11.0"),
])
def test_output_that_states_a_lasting_fact_gets_a_suggestion(db, command, stdout, stderr, fact):
    path, repo = db
    text = ran(path, repo, command, stdout, stderr)
    assert text.startswith("MemoryMesh:") and fact in text
    assert 'source "terminal", origin "tool"' in text
    assert ('scope "global"' in text) == ("this machine" in text)


@pytest.mark.parametrize("command, stdout, stderr", [
    ("ls", "README.md\nmemorymesh\n", ""),
    ("pytest -q", "120 passed in 3.2s\n", ""),
    ("cat VERSION", "3.12.4\n", ""),
    ("echo 3.12", "3.12\n", ""),
    ("python -v", "import _frozen_importlib # frozen\n", ""),
    ("python --version", "", "zsh: command not found: python\n"),
    ("python --version | head -1", "Python 3.13.1\n", ""),
    ("python3 --version && node -v", "Python 3.13.1\n", ""),
    ("brew info wget", "==> wget: stable 1.25.0 (bottled)\nNot installed\n", ""),
    ("brew info nope", "", "Error: No available formula with the name \"nope\".\n"),
    ("git config user.email me@example.com", "", ""),
    ("npm install", "added 3 packages in 1s\n", ""),
])
def test_commands_that_state_nothing_lasting_stay_quiet(db, command, stdout, stderr):
    path, repo = db
    assert ran(path, repo, command, stdout, stderr) == ""


def test_a_value_already_stored_stays_quiet_and_a_different_one_is_shown(db):
    path, repo = db
    assert ran(path, repo, "python3 --version", "Python 3.12\n") == ""  # laptop.python_version = 3.12
    text = ran(path, repo, "python3 --version", "Python 3.13.1\n")
    assert "python_version = 3.13.1" in text and "memory has laptop.python_version = 3.12" in text


def test_it_never_stores_anything(db):
    path, repo = db
    before = MemoryMesh(path).store.rows_at(None)
    ran(path, repo, "node -v", "v20.11.0\n")
    assert len(MemoryMesh(path).store.rows_at(None)) == len(before)


def test_other_tools_interrupted_commands_and_junk_input_stay_quiet(db, tmp_path):
    path, repo = db
    assert ran(path, repo, "node -v", "v20.11.0\n", interrupted=True) == ""
    other = {"tool_name": "Read", "tool_input": {"file_path": "x"}, "tool_response": "Python 3.13.1"}
    assert hook.tool_output(json.dumps(other), db=path) == ""
    assert hook.tool_output("not json", db=path) == ""
    assert hook.tool_output("", db=path) == ""
    # with no memory yet it still suggests, and doesn't create the database
    assert "node_version" in ran(str(tmp_path / "missing.db"), repo, "node -v", "v20.11.0\n")
    assert not (tmp_path / "missing.db").exists()
