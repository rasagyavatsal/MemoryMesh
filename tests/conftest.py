"""Keep every test away from the real home folder and Claude config."""

import os
import tempfile

_HOME = tempfile.mkdtemp(prefix="memorymesh-test-home-")
os.environ["HOME"] = _HOME
os.environ["MEMORYMESH_HOME"] = os.path.join(_HOME, ".memorymesh")
os.environ.pop("MEMORYMESH_DB", None)
os.environ.pop("MEMORYMESH_DEMO", None)
os.environ.pop("CLAUDE_CONFIG_DIR", None)
os.environ.pop("CLAUDE_PROJECT_DIR", None)
