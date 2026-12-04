"""The viewer page: everything it shows is embedded, and matches what the memory answers."""

import json
import re
import stat

from memorymesh import MemoryMesh, viewer
from memorymesh.demo import load_demo


def _demo() -> MemoryMesh:
    m = MemoryMesh()
    load_demo(m)
    return m


def _embedded(html: str) -> dict:
    raw = re.search(r'<script id="memorymesh-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(raw.group(1))


def _graph_at(data: dict, stop: int) -> tuple[set, set]:
    """Rebuild the graph at a replay stop the way the page does."""
    nodes, edges = set(), set()
    for f in data["graph"]["frames"][:stop + 1]:
        nodes -= set(f["n-"]); nodes |= set(f["n+"])
        edges -= set(f["e-"]); edges |= set(f["e+"])
    key = lambda o: json.dumps(o, sort_keys=True)  # noqa: E731
    return ({key(data["graph"]["nodes"][i]) for i in nodes},
            {key(data["graph"]["edges"][i]) for i in edges})


def _snapshot(m: MemoryMesh, at) -> tuple[set, set]:
    g = m.snapshot(at)
    key = lambda o: json.dumps(o, sort_keys=True)  # noqa: E731
    return {key(n) for n in g["nodes"]}, {key(e) for e in g["edges"] if e["kind"] != "has"}


def test_the_page_carries_the_graph_at_every_replay_stop():
    m = _demo()
    data = _embedded(viewer.render(viewer.build(m, "demo")))
    assert data["mode"] == "demo" and data["eval"]["totals"]["MemoryMesh"]["accuracy"] == 1.0
    times = data["times"]
    assert len(data["graph"]["frames"]) == len(times) + 1
    for stop in (0, len(times) // 2, len(times) - 1):
        assert _graph_at(data, stop) == _snapshot(m, times[stop])
    assert _graph_at(data, len(times)) == _snapshot(m, None)


def test_the_inspector_answers_match_the_memory():
    m = _demo()
    data = viewer.build(m, "demo")
    key = next(k for k in data["current"] if k.startswith("laptop|python_version|"))
    assert data["current"][key]["value"] == m.current("laptop", "python_version")["value"] == "3.12.4"

    def believed(at):  # as the page looks it up: the last moment at or before `at`
        found = None
        for t, ans in data["believed"][key]:
            if t <= at:
                found = ans
        return found

    for at in data["times"]:
        assert believed(at)["value"] == m.believed_at("laptop", "python_version", at)["value"], at
    assert believed("2026-07-01T23:59:59")["value"] == "3.11"


def test_a_remembered_value_cannot_break_out_of_the_page():
    m = MemoryMesh()
    m.ingest({"subject": "note", "attribute": "text", "value": "</script><script>alert(1)</script>"})
    html = viewer.render(viewer.build(m, "test"))
    assert "<script>alert(1)" not in html
    data = _embedded(html)
    assert data["mode"] == "personal" and "eval" not in data
    assert any(n.get("value") == "</script><script>alert(1)</script>" for n in data["graph"]["nodes"])


def test_the_page_is_written_for_its_owner_only(tmp_path):
    out = viewer.write(_demo(), tmp_path / "sub" / "demo.html", "demo")
    assert out.exists() and stat.S_IMODE(out.stat().st_mode) == 0o600
    assert not (tmp_path / "sub" / "demo.html.tmp").exists()


def test_an_empty_memory_still_makes_a_page():
    data = _embedded(viewer.render(viewer.build(MemoryMesh(), "empty")))
    assert data["times"] == [] and data["graph"]["nodes"] == [] and len(data["graph"]["frames"]) == 1


def test_the_page_needs_no_network():
    html = viewer.render(viewer.build(MemoryMesh(), "empty"))
    assert "Copyright (c) 2016-2024, The Cytoscape Consortium" in html  # the graph library is built in
    assert not re.search(r"<script[^>]+src=", html) and "https://" not in html.split("<style>")[0]


def test_the_page_can_say_how_each_claim_was_obtained():
    m = MemoryMesh()
    m.ingest({"subject": "shop-db", "attribute": "engine", "value": "postgres", "source": "psql",
              "origin": "tool"})
    data = _embedded(viewer.render(viewer.build(m, "test")))
    assert data["origins"]["tool"] == "read from tool output"
    [b] = data["beliefs"].values()
    assert b["versions"][-1]["sources"][0]["origin"] == "tool"
