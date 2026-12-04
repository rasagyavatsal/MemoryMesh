"""The profile: the few facts most likely to matter when a session starts."""

from memorymesh import MemoryMesh


def tell(m, day, subject, attribute, value, project="", context=None, source="cmdb"):
    return m.ingest({"subject": subject, "attribute": attribute, "value": value, "project": project,
                     "context": context, "source": source, "learned_at": f"2026-07-{day:02d}"})


def shown(profile):
    return [(p["project"], p["subject"], p["attribute"], p["context"], p["value"]) for p in profile]


def test_an_empty_memory_has_no_profile():
    assert MemoryMesh().profile("shop") == []
    assert MemoryMesh().profile() == []


def test_the_projects_latest_facts_come_first_then_global_ones():
    m = MemoryMesh()
    tell(m, 1, "laptop", "python_version", "3.12")
    tell(m, 2, "api", "port", "8000", project="shop")
    tell(m, 3, "shop-db", "deploy_branch", "main", project="shop")
    tell(m, 4, "api", "port", "3000", project="other")  # another project's: never shown
    assert shown(m.profile("shop")) == [
        ("shop", "shop-db", "deploy_branch", "", "main"),
        ("shop", "api", "port", "", "8000"),
        ("", "laptop", "python_version", "", "3.12"),
    ]
    assert shown(m.profile()) == [("", "laptop", "python_version", "", "3.12")]


def test_a_reconfirmed_fact_counts_as_recent():
    m = MemoryMesh()
    tell(m, 1, "api", "port", "8000", project="shop")
    tell(m, 2, "shop-db", "deploy_branch", "main", project="shop")
    tell(m, 3, "api", "port", "8000", project="shop", source="terminal")
    assert [p["subject"] for p in m.profile("shop", limit=1)] == ["api"]


def test_neither_kind_crowds_out_the_other_and_spare_lines_are_shared():
    m = MemoryMesh()
    for day in range(1, 9):
        tell(m, day, f"svc-{day}", "port", str(8000 + day), project="shop")
        tell(m, day, f"tool-{day}", "version", f"1.{day}")
    both = m.profile("shop", limit=6)
    assert [p["project"] for p in both] == ["shop"] * 3 + [""] * 3
    assert [p["subject"] for p in both[:3]] == ["svc-8", "svc-7", "svc-6"]
    assert len(m.profile("nothing-here", limit=6)) == 6  # only global facts: they take every line
    m2 = MemoryMesh()
    for day in range(1, 9):
        tell(m2, day, f"svc-{day}", "port", str(8000 + day), project="shop")
    tell(m2, 9, "laptop", "python_version", "3.12")
    assert [p["project"] for p in m2.profile("shop", limit=6)] == ["shop"] * 5 + [""]


def test_each_context_is_its_own_fact():
    m = MemoryMesh()
    tell(m, 1, "shop-db", "port", "5432", project="shop", context="prod")
    tell(m, 2, "shop-db", "port", "5433", project="shop", context="staging")
    assert shown(m.profile("shop")) == [("shop", "shop-db", "port", "staging", "5433"),
                                        ("shop", "shop-db", "port", "prod", "5432")]


def test_a_global_fact_the_project_overrides_is_left_out():
    m = MemoryMesh()
    tell(m, 1, "node", "version", "22")
    tell(m, 2, "node", "version", "20", project="shop")
    assert shown(m.profile("shop")) == [("shop", "node", "version", "", "20")]
    assert shown(m.profile("other")) == [("", "node", "version", "", "22")]


def test_disputed_and_stale_facts_are_flagged_or_left_out():
    m = MemoryMesh()
    m.set_trust("pm", 0.8)
    m.set_trust("cto", 0.8)
    tell(m, 1, "shop", "launch_date", "2026-09-01", project="shop", source="pm")
    tell(m, 2, "shop", "launch_date", "2026-09-08", project="shop", source="cto")
    tell(m, 3, "api", "port", "8000", project="shop")
    m.ingest({"subject": "api", "attribute": "tests_pass", "value": "yes", "project": "shop",
              "source": "cmdb", "learned_at": "2026-07-04",
              "depends_on": [{"subject": "laptop", "attribute": "python_version"}]})
    tell(m, 4, "laptop", "python_version", "3.12")
    m.ingest({"subject": "laptop", "attribute": "python_version", "value": "3.13", "kind": "change",
              "source": "cmdb", "learned_at": "2026-07-05"})  # the test result above goes stale
    statuses = {p["attribute"]: p["status"] for p in m.profile("shop")}
    assert statuses == {"launch_date": "disputed", "tests_pass": "stale", "port": "current",
                        "python_version": "current"}
    [disputed] = [p for p in m.profile("shop") if p["attribute"] == "launch_date"]
    assert disputed["status"] == "disputed" and set(disputed["values"]) == {"2026-09-01", "2026-09-08"}
    assert shown(m.profile("shop", flagged=False)) == [("shop", "api", "port", "", "8000"),
                                                      ("", "laptop", "python_version", "", "3.13")]
