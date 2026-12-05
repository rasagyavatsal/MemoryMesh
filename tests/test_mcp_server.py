"""MCP server tests: an in-process MCP client calls the tools over the real protocol."""

import asyncio

from mcp import Client

from memorymesh import MemoryMesh
from memorymesh.demo import load_demo
from memorymesh.mcp_server import build_server


def run(coro):
    return asyncio.run(coro)


async def call(server, name, **args):
    async with Client(server) as client:
        return await client.call_tool(name, args)


def demo_server():
    memory = MemoryMesh(":memory:")
    load_demo(memory)
    return build_server(memory)


def test_lists_tools_with_read_only_hints():
    async def go():
        async with Client(build_server(MemoryMesh(":memory:"))) as client:
            return (await client.list_tools()).tools
    tools = {t.name: t for t in run(go())}
    assert {"remember", "retract", "recall", "current_value", "value_on", "believed_at",
            "describe_subject", "open_questions", "resolve_question", "list_sources",
            "set_trust", "add_alias", "set_multi_valued", "set_freshness", "review", "decline_suggestion",
            "session_digest", "show_graph"} <= set(tools)
    assert tools["recall"].annotations.read_only_hint is True
    assert tools["remember"].annotations.read_only_hint is False


def test_both_timelines_over_mcp():
    server = demo_server()
    now = run(call(server, "current_value", subject="laptop", attribute="python_version"))
    assert not now.is_error and now.structured_content["value"] == "3.12.4"
    then = run(call(server, "value_on", subject="laptop", attribute="python_version",
                    date="2026-07-01"))
    assert then.structured_content["value"] == "3.11"
    believed = run(call(server, "believed_at", subject="laptop", attribute="python_version",
                        at="2026-07-13"))
    assert believed.structured_content["value"] == "3.11"
    hits = run(call(server, "recall", query="laptop python"))
    assert hits.structured_content["results"][0]["value"] == "3.12.4"
    moved = run(call(server, "believed_at", subject="shop-db", attribute="region", at="2026-08-05",
                     valid_at="2026-08-05", project="client-shop"))
    assert moved.structured_content["value"] == "eu-west-1"


def test_remember_reports_decisions_and_disputes_reach_the_user():
    server = build_server(MemoryMesh(":memory:"))
    first = run(call(server, "remember", subject="api", attribute="port", value="8080",
                     source="alice", learned_at="2026-08-01"))
    assert first.structured_content["action"] == "add"
    again = run(call(server, "remember", subject="API", attribute="Port", value="8080",
                     source="bob", learned_at="2026-08-02"))
    assert again.structured_content["action"] == "reinforce"
    clash = run(call(server, "remember", subject="api", attribute="port", value="9090",
                     source="carol", learned_at="2026-08-02"))
    assert clash.structured_content["action"] in ("dispute", "reject")

    run(call(server, "set_trust", source="dave", trust=0.5))
    rival = run(call(server, "remember", subject="cache", attribute="ttl", value="60",
                     source="dave", learned_at="2026-08-03"))
    other = run(call(server, "remember", subject="cache", attribute="ttl", value="90",
                     source="erin", learned_at="2026-08-03"))
    assert other.structured_content["action"] == "dispute"
    qs = run(call(server, "open_questions")).structured_content["questions"]
    q = next(q for q in qs if q["subject_norm"] == "cache")
    pick = rival.structured_content["belief_id"]
    res = run(call(server, "resolve_question", question_id=q["id"], belief_id=pick))
    assert not res.is_error
    now = run(call(server, "current_value", subject="cache", attribute="ttl"))
    assert now.structured_content["value"] == "60"


def test_remember_suggests_an_alias_for_a_new_attribute_name():
    server = build_server(MemoryMesh(":memory:"))
    run(call(server, "remember", subject="server-a", attribute="python_version", value="3.10",
             source="cmdb", learned_at="2026-06-01"))
    new = run(call(server, "remember", subject="server-a", attribute="interpreter",
                   value="Python 3.12", source="deploy-log", learned_at="2026-07-14",
                   kind="change"))
    out = new.structured_content
    assert out["similar_attributes"][0]["attribute"] == "python_version"
    assert "add_alias" in out["hint"] and "interpreter" in out["hint"]

    # Once the user confirms, the alias brings both facts into one slot and the rules
    # decide between them: the deploy log said the value changed, so 3.10 becomes history.
    merged = run(call(server, "add_alias", kind="attribute", alias="interpreter",
                      canonical="python_version"))
    assert merged.structured_content["decisions"][0]["action"] == "replace"
    now = run(call(server, "current_value", subject="server-a", attribute="interpreter"))
    assert now.structured_content["value"] == "Python 3.12"
    assert now.structured_content["status"] == "current"


def test_copies_from_one_origin_cannot_outvote_a_person():
    server = build_server(MemoryMesh(":memory:"))
    run(call(server, "remember", subject="billing-api", attribute="owner", value="team-x",
             source="alice", learned_at="2026-06-01"))
    for i, page in enumerate("abcde"):
        out = run(call(server, "remember", subject="billing-api", attribute="owner", value="team-y",
                       source=f"wiki-{page}", learned_at=f"2026-06-0{i + 2}",
                       derived_from="2025 org chart")).structured_content
    assert out["action"] == "reinforce" and "not independent" in out["reason"]
    now = run(call(server, "current_value", subject="billing-api", attribute="owner"))
    assert now.structured_content["status"] == "disputed"


def test_bad_input_comes_back_as_a_readable_tool_error():
    server = build_server(MemoryMesh(":memory:"))
    run(call(server, "remember", subject="x", attribute="y", value="1", learned_at="2026-08-02"))
    late = run(call(server, "remember", subject="x", attribute="y", value="2",
                    learned_at="2026-08-01"))
    assert late.is_error and "time order" in late.content[0].text
    missing = run(call(server, "resolve_question", question_id=999, belief_id="b1"))
    assert missing.is_error and "not open" in missing.content[0].text


def test_facts_belong_to_the_servers_project_unless_global():
    memory = MemoryMesh(":memory:")
    in_api = build_server(memory, project="client-api")
    in_recipes = build_server(memory, project="recipes-app")
    run(call(in_api, "remember", subject="api", attribute="port", value="3000",
             learned_at="2026-08-01"))
    run(call(in_recipes, "remember", subject="api", attribute="port", value="8000",
             learned_at="2026-08-02"))
    run(call(in_recipes, "remember", subject="maya", attribute="timezone", value="Europe/Lisbon",
             scope="global", learned_at="2026-08-03"))
    api = run(call(in_api, "current_value", subject="api", attribute="port")).structured_content
    assert api["value"] == "3000" and api["project"] == "client-api"
    recipes = run(call(in_recipes, "current_value", subject="api", attribute="port"))
    assert recipes.structured_content["value"] == "8000"
    other = run(call(in_api, "current_value", subject="api", attribute="port",
                     project="recipes-app")).structured_content
    assert other["value"] == "8000"
    tz = run(call(in_api, "current_value", subject="maya", attribute="timezone"))
    assert tz.structured_content["value"] == "Europe/Lisbon"
    assert run(call(in_api, "open_questions")).structured_content["questions"] == []


def test_open_questions_shows_the_projects_questions_and_stale_facts():
    memory = MemoryMesh(":memory:")
    memory.set_trust("pm", 0.8)
    memory.set_trust("cto", 0.8)
    shop = build_server(memory, project="client-shop")
    run(call(shop, "remember", subject="shop", attribute="launch_date", value="2026-09-15",
             source="pm", learned_at="2026-08-01"))
    run(call(shop, "remember", subject="shop", attribute="launch_date", value="2026-09-22",
             source="cto", learned_at="2026-08-02"))
    run(call(shop, "remember", subject="laptop", attribute="python_version", value="3.11",
             scope="global", learned_at="2026-08-03"))
    run(call(shop, "remember", subject="tests", attribute="pass", value="yes", learned_at="2026-08-04",
             depends_on=[{"subject": "laptop", "attribute": "python_version"}]))
    run(call(shop, "remember", subject="laptop", attribute="python_version", value="3.12",
             scope="global", kind="change", learned_at="2026-08-05"))
    seen = run(call(shop, "open_questions")).structured_content
    assert [q["subject"] for q in seen["questions"]] == ["shop"]
    assert [s["attribute"] for s in seen["stale"]] == ["pass"]
    elsewhere = run(call(build_server(memory, project="recipes-app"), "open_questions"))
    assert elsewhere.structured_content["questions"] == []


def test_set_freshness_over_mcp():
    server = build_server(MemoryMesh(":memory:"))
    out = run(call(server, "set_freshness", attribute="python_version", days=5))
    assert not out.is_error
    assert out.structured_content == {"attribute": "python_version", "freshness_days": 5.0,
                                      "default": False}
    assert run(call(server, "set_freshness", attribute="python_version", days=0)).is_error
    back = run(call(server, "set_freshness", attribute="python_version"))
    assert back.structured_content["default"] is True
