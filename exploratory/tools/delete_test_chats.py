"""Delete chats the Desktop app tests left in the signed-in account (for example from runs that
stopped before cleaning up). Only chats whose first message starts like one of the tests'
prompts are deleted; everything else is opened, checked and left alone.

    exploratory/run.sh desktop-clean
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, "/src/exploratory/e2e")
import desktop_driver as ui  # noqa: E402

LIMIT = int(os.environ.get("E2E_CLEAN_LIMIT", "30"))  # how many recent chats to check


def recents(app):
    titled = {ui._name(n)[len("More options for "):] for n in ui.walk(app)
              if ui._role(n) in ("button", "push button") and ui._name(n).startswith("More options for ")
              and (e := ui._extents(n)) and e[0] < 400}
    return [n for n in ui.walk(app) if ui._role(n) == "link" and ui._name(n) in titled and (e := ui._extents(n)) and e[0] < 400]


proc = subprocess.Popen(["claude-desktop", "--force-renderer-accessibility", *os.environ.get("DESKTOP_FLAGS", "").split()],
                        stdout=open("/artifacts/clean-app.log", "w"), stderr=subprocess.STDOUT)
try:
    app = ui.find_app()
    ui.check_blockers(app)
    ui.chat_mode(app)
    time.sleep(5)
    pos = deleted = 0
    while pos < LIMIT:
        links = recents(app)
        if pos >= len(links):
            break
        title = ui._name(links[pos])
        links[pos].queryAction().doAction(0)
        time.sleep(4)
        first = ui._first_message(app).removeprefix("You said:").strip()
        prompt = next((p for p in ui.TEST_PROMPTS if first.lower().startswith(p.lower())), None)
        if prompt:
            ui.delete_open_chat(app, prompt)
            deleted += 1
            print(f"deleted: {title}")
            time.sleep(2)
        else:
            pos += 1
    print(f"e2e: deleted {deleted} test chat(s); checked the {pos} most recent other chats and left them alone.")
finally:
    proc.terminate()
