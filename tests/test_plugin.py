"""Tests for Claude Code plugin and marketplace manifests."""

from __future__ import annotations

import json
import re
from pathlib import Path

from memorymesh import __version__, install


def test_claude_plugin_manifests_match_package():
    root = Path(__file__).resolve().parent.parent
    plugin = json.loads((root / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((root / ".claude-plugin" / "marketplace.json").read_text())
    hooks = json.loads((root / "hooks" / "hooks.json").read_text())
    skill = (root / "skills" / "remember" / "SKILL.md").read_text()

    assert plugin["name"] == "memorymesh" and plugin["version"] == __version__
    assert "memorymesh" in plugin["mcpServers"]
    assert "--frozen" in plugin["mcpServers"]["memorymesh"]["args"]
    assert market["plugins"][0]["name"] == "memorymesh" and market["plugins"][0]["version"] == __version__
    assert plugin["displayName"] == market["plugins"][0]["displayName"] == "MemoryMesh"
    assert set(hooks["hooks"]) == {"SessionStart", "UserPromptSubmit", "Stop", "PostToolUse"}
    assert "uv run" not in json.dumps(hooks)
    assert "name: remember" in skill and "update_memory" in skill
    installed_skill = re.sub(r"<!--.*?-->\n+", "", install.SKILL)
    assert skill.strip() == installed_skill.strip()
