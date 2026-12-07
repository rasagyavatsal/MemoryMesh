"""Debugging aid: start Claude Desktop, then save a screenshot and the accessibility tree to /artifacts."""

import os
import subprocess
import sys
import time

sys.path.insert(0, "/src/exploratory/e2e")
import desktop_driver as ui  # noqa: E402

wait = float(sys.argv[1]) if len(sys.argv) > 1 else 40
clicks = sys.argv[2:]  # optional button names to press, in order, before dumping
proc = subprocess.Popen(["claude-desktop", "--force-renderer-accessibility", *os.environ.get("DESKTOP_FLAGS", "").split()],
                        stdout=open("/artifacts/probe-app.log", "w"), stderr=subprocess.STDOUT)
time.sleep(wait)
ui.screenshot("probe")
try:
    app = ui.find_app(timeout=20)
    print("app:", app.name, "children:", app.childCount)
    for label in clicks:
        hit = next((n for n in ui.walk(app) if ui._role(n) in ("push button", "button", "link", "radio button") and ui._name(n) == label), None)
        print("click", label, "->", "found" if hit else "missing")
        if hit:
            hit.queryAction().doAction(0)
            time.sleep(8)
    ui.screenshot("probe-after")
    print("dump:", ui.dump(app, "probe"))
except Exception as e:
    print("no app on the accessibility bus:", e)
print("exit code so far:", proc.poll())
proc.terminate()
