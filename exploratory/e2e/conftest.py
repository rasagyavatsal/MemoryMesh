"""Fixtures for the MemoryMesh end-to-end suite (run by exploratory/run.sh inside a container, never on a laptop)."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from harness import ARTIFACTS, Box

if not os.environ.get("E2E_IN_CONTAINER"):
    raise pytest.UsageError("The e2e suite only runs inside its container; use exploratory/run.sh on the test server.")


def _name(request) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", request.node.name)[:80]


def _box(request, scratch: Path, name: str) -> Box:
    return Box(Path(tempfile.mkdtemp(prefix=name[:30] + "-", dir=scratch)), name)


@pytest.fixture(scope="session")
def scratch() -> Path:
    # Not under /tmp: MemoryMesh's sync deliberately skips sessions started in temporary folders.
    work = Path.home() / "work"
    work.mkdir(exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="mm-e2e-", dir=work))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _finish(box: Box) -> None:
    box.save_db()
    box.save_transcripts()


@pytest.fixture
def box(request, scratch):
    """A brand-new environment with nothing installed."""
    b = _box(request, scratch, _name(request))
    yield b
    _finish(b)


@pytest.fixture
def installed(request, scratch):
    """A brand-new environment with the plugin installed from the checkout and warmed up once."""
    b = _box(request, scratch, _name(request))
    b.install_plugin()
    b.warm()
    b.wait_idle()
    yield b
    _finish(b)


@pytest.fixture(scope="module")
def shared(request, scratch):
    """One installed environment shared by the tests of a module, in order (memory stories build on each other)."""
    name = request.module.__name__.rsplit(".", 1)[-1]
    b = Box(Path(tempfile.mkdtemp(prefix=name + "-", dir=scratch)), name)
    b.install_plugin()
    b.warm()
    b.wait_idle()
    yield b
    _finish(b)


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.failed and rep.when in ("setup", "call"):
        with (ARTIFACTS / "failures.txt").open("a") as f:
            f.write(f"{item.nodeid}\n{rep.longreprtext[-4000:]}\n\n")
        if item.get_closest_marker("desktop_app"):
            import desktop_driver as ui  # only importable in the desktop container
            ui.screenshot(item.name)
            try:
                ui.dump(ui.find_app(timeout=5), item.name)
            except Exception as e:  # the app may be gone; the screenshot still shows why
                (ARTIFACTS / "screens" / f"{item.name}.a11y.txt").write_text(f"no accessibility dump: {e}")
