"""The viewer page: everything it shows is embedded, and matches what the memory answers.

The page holds each fact's versions once and works out the graph and the answers
at any replay moment itself. The tests run that part of the page, its model
script, under Node and compare it with the memory, so they need ``node``.
"""

import json
import re
import shutil
import stat
import subprocess

import pytest

from memorymesh import MemoryMesh, viewer
from memorymesh.demo import load_demo

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="runs the page's own script with node")


def _demo() -> MemoryMesh:
    m = MemoryMesh()
    load_demo(m)
    return m


def _embedded(html: str) -> dict:
    raw = re.search(r'<script id="memorymesh-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(raw.group(1))


def _run_page(html: str, body: str, tmp_path, **args):
    """Run ``body`` against the page's model of its own data, with ``args`` as globals; return its result."""
    model = re.search(r'<script id="memorymesh-model">(.*?)</script>', html, re.S).group(1)
    data = re.search(r'<script id="memorymesh-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    script = tmp_path / "run.js"
    script.write_text(f"const D = {data};\nconst ARGS = {json.dumps(args)};\n{model}\nconst M = makeModel(D);\n"
                      f"process.stdout.write(JSON.stringify((() => {{ {body} }})()));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def _facts(data: dict) -> list[dict]:
    """The page's facts, with the empty fields it leaves out filled in."""
    return [{"project": "", "context": "", "subject_norm": f["subject"], "attribute_norm": f["attribute"], **f}
            for f in data["facts"].values()]


def _key(o) -> str:
    return json.dumps(o, sort_keys=True)


def _snapshot(m: MemoryMesh, at) -> tuple[list, list]:
    g = m.snapshot(at)
    return sorted(map(_key, g["nodes"])), sorted(_key(e) for e in g["edges"] if e["kind"] != "has")


def test_the_page_holds_each_version_once():
    m = _demo()
    data = _embedded(viewer.render(viewer.build(m, "demo")))
    assert data["mode"] == "demo" and data["eval"]["totals"]["MemoryMesh"]["accuracy"] == 1.0
    rows = m.store.conn.execute("SELECT belief_id, version FROM beliefs").fetchall()
    held = [(bid, v["version"]) for bid, f in data["facts"].items() for v in f["versions"]]
    assert sorted(held) == sorted(map(tuple, rows))
    # one copy of each version, not a graph per replay moment nor an answer per moment
    assert not {"graph", "beliefs", "slots", "current", "believed", "subjects"} & data.keys()
    b = data["facts"][m.current("laptop", "python_version")["beliefs"][0]["belief_id"]]
    assert b["subject"] == "laptop" and [v["value"] for v in b["versions"]][-1] == "3.12.4"
    assert data["focus_above"] == viewer.FOCUS_ABOVE and len(data["facts"]) <= viewer.FOCUS_ABOVE


@needs_node
def test_the_page_draws_the_graph_the_memory_held_at_every_replay_stop(tmp_path):
    m = _demo()
    html = viewer.render(viewer.build(m, "demo"))
    times = m.timeline()
    graphs = _run_page(html, """
      const key = (o) => JSON.stringify(Object.keys(o).sort().reduce((x, k) => (x[k] = o[k], x), {}));
      return [...ARGS.times, null].map((t) => { const g = M.graphAt(t);
        return [g.nodes.map(key).sort(), g.edges.map(key).sort()]; });""", tmp_path, times=times)
    assert len(graphs) == len(times) + 1
    for at, (nodes, edges) in zip([*times, None], graphs):
        want_nodes, want_edges = _snapshot(m, at)
        assert [json.loads(n) for n in nodes] == [json.loads(n) for n in want_nodes], at
        assert [json.loads(e) for e in edges] == [json.loads(e) for e in want_edges], at


ANSWER = ("value", "values", "status", "confidence", "note", "question", "context", "project")


def _answer(ans: dict) -> dict:
    out = {k: ans.get(k) for k in ANSWER}
    out["beliefs"] = [b["belief_id"] for b in ans["beliefs"]]
    out["alternatives"] = [b["belief_id"] for b in ans["alternatives"]]
    return out


@needs_node
def test_the_inspector_answers_match_the_memory(tmp_path):
    m = _demo()
    html = viewer.render(viewer.build(m, "demo"))
    times = m.timeline()
    slots = sorted({(f["subject_norm"], f["attribute_norm"], f["context"], f["subject"], f["attribute"])
                    for f in _facts(_embedded(html))})
    got = _run_page(html, """
      const pick = (a) => a && ({...a, beliefs: a.beliefs.map((b) => b.belief_id),
                                 alternatives: a.alternatives.map((b) => b.belief_id)});
      return ARGS.slots.map(([s, a, ctx, subj, attr]) => ({
        now: pick(M.current(s, a, ctx, subj, attr)),
        then: ARGS.times.map((t) => pick(M.believedAt(s, a, ctx, t, subj, attr)))}));""",
                    tmp_path, slots=slots, times=times)
    for (s, a, ctx, subj, attr), page in zip(slots, got):
        now = m._current_at(s, a, subj, attr, ctx or None)
        assert {k: page["now"][k] for k in [*ANSWER, "beliefs", "alternatives"]} == _answer(now), (s, a, ctx)
        for t, then in zip(times, page["then"]):
            held = m.store.rows_at(t, s, a)
            if not held:
                assert then is None, (s, a, t)
                continue
            want = _answer(m._believed_at(s, a, subj, attr, t, ctx or None))
            assert {k: then[k] for k in want} == want, (s, a, ctx, t)
    # the story's own example: before the 3.12 change, the laptop ran 3.11
    [laptop] = [i for i, x in enumerate(slots) if x[:2] == ("laptop", "python_version")]
    early = max(i for i, t in enumerate(times) if t <= "2026-07-01T23:59:59")
    assert got[laptop]["then"][early]["value"] == "3.11" and got[laptop]["now"]["value"] == "3.12.4"


@needs_node
def test_a_subject_shows_what_the_memory_knows_about_it(tmp_path):
    m = _demo()
    html = viewer.render(viewer.build(m, "demo"))
    subjects = sorted({f["subject_norm"] for f in _facts(_embedded(html))})
    got = _run_page(html, "return ARGS.subjects.map((s) => M.subjectAnswers(s).map((a) => [a.attribute, a.value, a.status]));",
                    tmp_path, subjects=subjects)
    for s, page in zip(subjects, got):
        project, _, name = s.rpartition("/")
        want = [[a["attribute"], a["value"], a["status"]] for a in m.subject(name, project=project or None)]
        assert page == want, s


def _large(n: int) -> MemoryMesh:
    """``n`` facts about services, eight to a service; each port depends on the previous service's ip."""
    m = MemoryMesh()
    attrs = ["port", "ip", "os", "owner", "region", "runtime", "disk", "host"]
    for i in range(n):
        svc, attr = f"svc-{i // len(attrs)}", attrs[i % len(attrs)]
        f = {"subject": svc, "attribute": attr, "value": f"v{i}", "source": "cmdb",
             "learned_at": f"2026-07-01T{i // 60 // 60:02d}:{i // 60 % 60:02d}:{i % 60:02d}"}
        if attr == "port" and i >= len(attrs):
            f["depends_on"] = [{"subject": f"svc-{i // len(attrs) - 1}", "attribute": "ip"}]
        m.ingest(f)
    return m


@needs_node
def test_a_large_memory_is_drawn_one_subject_at_a_time(tmp_path):
    m = _large(viewer.FOCUS_ABOVE + 100)
    html = viewer.render(viewer.build(m, "big"))
    data = _embedded(html)
    assert len(data["facts"]) > data["focus_above"]
    got = _run_page(html, """
      const s = M.latestSubject();
      return {latest: s, near: M.neighbours("svc-10"), nodes: M.graphAt(null, new Set(["svc-10", ...M.neighbours("svc-10")])).nodes.length,
              edges: M.graphAt(null, new Set(["svc-10", ...M.neighbours("svc-10")])).edges.length};""", tmp_path)
    last = (viewer.FOCUS_ABOVE + 99) // 8
    assert got["latest"] == f"svc-{last}"  # the subject changed last
    # neighbours through dependencies, both ways: svc-10's port needs svc-9's ip, svc-11's port needs svc-10's
    assert sorted(got["near"]) == ["svc-11", "svc-9"]
    assert got["nodes"] == 3 + 3 * 8 and got["edges"] == 2


def test_the_page_grows_with_the_versions_not_the_moments():
    """Twice the facts, each written at its own moment, makes about twice the data, not four times."""
    small = len(json.dumps(viewer.build(_large(200), "x")))
    big = len(json.dumps(viewer.build(_large(400), "x")))
    assert big < 2.2 * small


def test_a_remembered_value_cannot_break_out_of_the_page():
    m = MemoryMesh()
    m.ingest({"subject": "note", "attribute": "text", "value": "</script><script>alert(1)</script>"})
    html = viewer.render(viewer.build(m, "test"))
    assert "<script>alert(1)" not in html
    data = _embedded(html)
    assert data["mode"] == "personal" and "eval" not in data
    [f] = data["facts"].values()
    assert f["versions"][0]["value"] == "</script><script>alert(1)</script>"


def test_the_page_is_written_for_its_owner_only(tmp_path):
    out = viewer.write(_demo(), tmp_path / "sub" / "demo.html", "demo")
    assert out.exists() and stat.S_IMODE(out.stat().st_mode) == 0o600
    assert not (tmp_path / "sub" / "demo.html.tmp").exists()


def test_an_empty_memory_still_makes_a_page():
    data = _embedded(viewer.render(viewer.build(MemoryMesh(), "empty")))
    assert data["times"] == [] and data["facts"] == {} and data["links"] == []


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
    [f] = data["facts"].values()
    assert f["versions"][-1]["sources"][0]["origin"] == "tool"
