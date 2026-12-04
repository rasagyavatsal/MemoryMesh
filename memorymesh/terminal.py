"""Lasting facts that a terminal command's output states, found with plain patterns.

Only a short list of commands counts: a known tool asked for its version
(``python --version``, ``node -v``, ``go version``), ``brew info <formula>``,
``sw_vers``, ``uname -m`` and ``git config user.name`` or ``user.email``.
Everything else, including any command this module isn't sure how to read,
gives no facts, so a hook built on it stays quiet rather than noisy.

A few commands joined by ``&&`` or ``;`` are read too, when every one of them
is on the list and the output has exactly one line for each, so the lines can
be paired with the commands. No model and no network are involved.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Optional

# Tool -> (attribute name, the arguments that make it print its version).
# Flags are listed per tool because `-v` means verbose for some (python -v
# starts an interpreter), and only commands that print a version and stop belong here.
_V, _SV, _LV = ("--version",), ("--version", "-V"), ("--version", "-v")
TOOLS: dict[str, tuple[str, tuple[str, ...]]] = {
    "python": ("python_version", _SV), "python3": ("python_version", _SV),
    "pip": ("pip_version", _SV), "pip3": ("pip_version", _SV),
    "uv": ("uv_version", _SV + ("version",)), "poetry": ("poetry_version", _SV),
    "conda": ("conda_version", _SV), "pyenv": ("pyenv_version", _V),
    "node": ("node_version", _LV), "npm": ("npm_version", _LV), "pnpm": ("pnpm_version", _LV),
    "yarn": ("yarn_version", _LV), "bun": ("bun_version", _LV), "deno": ("deno_version", _SV),
    "tsc": ("typescript_version", _LV),
    "go": ("go_version", ("version",)),
    "rustc": ("rust_version", _SV), "cargo": ("cargo_version", _SV),
    "java": ("java_version", ("-version", "--version")),
    "javac": ("javac_version", ("-version", "--version")),
    "mvn": ("maven_version", _LV), "gradle": ("gradle_version", _LV),
    "ruby": ("ruby_version", _LV), "gem": ("gem_version", _LV), "bundle": ("bundler_version", _LV),
    "php": ("php_version", _LV), "perl": ("perl_version", _LV), "dotnet": ("dotnet_version", _V),
    "git": ("git_version", _V + ("version",)), "gh": ("gh_version", _V + ("version",)),
    "docker": ("docker_version", _LV), "terraform": ("terraform_version", _LV + ("-version", "version")),
    "kubectl": ("kubectl_version", ("version --client",)),
    "psql": ("psql_version", _SV), "postgres": ("postgres_version", _SV),
    "mysql": ("mysql_version", _SV), "sqlite3": ("sqlite_version", _V),
    "redis-server": ("redis_version", _LV),
    "brew": ("homebrew_version", _LV), "cmake": ("cmake_version", _V), "make": ("make_version", _LV),
    "ffmpeg": ("ffmpeg_version", ("-version",)),
}

# Wrappers that run a tool from the project's own environment.
PROJECT_WRAPPERS = (("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"),
                    ("npx",), ("bunx",), ("pnpm", "exec"))
PROJECT_DIRS = re.compile(r"^(\.{1,2}/|\.?venv/|env/|node_modules/)")

VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)*(?:[-+]?(?:a|b|rc|alpha|beta|dev)\.?\d*)?)"
                     r"|(?<=[a-z])(\d+\.\d+(?:\.\d+)*)")  # also "go1.22.1"
QUOTED = re.compile(r'version "(\d+(?:\.\d+)*)"')  # java -version: openjdk version "26"
FAILED = re.compile(r"command not found|not recognized as|no such file|unknown option|illegal option|"
                    r"invalid option|^\s*(?:[\w./-]+: )?(?:fatal|error)\b|^\s*usage:", re.I | re.M)
REDIRECT = re.compile(r"\s+\d?>&\d|\s+\d?>{1,2}\s*/dev/null")
SPLIT = re.compile(r"\s*(?:&&|;)\s*")


@dataclass
class Fact:
    attribute: str
    value: str
    where: str          # "machine" or "project": whose environment the command looked at
    command: str        # the command that stated it, for the suggestion

    @property
    def scope(self) -> str:
        return "global" if self.where == "machine" else "project"


def _version(text: str) -> Optional[str]:
    """The first version number in the first few lines, unless the output reads as a failure."""
    if FAILED.search(text):
        return None
    for line in text.strip().splitlines()[:4]:
        m = QUOTED.search(line) or VERSION.search(line)
        if m:
            return m.group(1) or m.group(2)
    return None


def _words(command: str) -> Optional[list[str]]:
    """The command's words, or None for anything but one plain command (pipes, subshells, $vars)."""
    command = REDIRECT.sub("", command).strip()
    if not command or re.search(r"[|&;<>`$()\\\n]", command):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0]):
        words = words[1:]  # FOO=bar python --version
    return words or None


def _read_one(command: str, output: str) -> Optional[Fact]:
    words = _words(command)
    if not words:
        return None
    where = "machine"
    for wrapper in PROJECT_WRAPPERS:
        if tuple(words[:len(wrapper)]) == wrapper:
            words, where = words[len(wrapper):], "project"
            break
    if not words:
        return None
    if PROJECT_DIRS.match(words[0]):
        where = "project"
    tool, args = words[0].rsplit("/", 1)[-1], " ".join(words[1:])
    tool = re.sub(r"^(python3|pip3)\.\d+$", r"\1", tool)  # python3.12 --version

    if tool == "brew" and words[1:2] == ["info"]:
        return _brew_info(words[2:], output, command)
    if tool == "git" and words[1:2] == ["config"]:
        return _git_config(words[2:], output, command)
    if tool in TOOLS:
        attribute, flags = TOOLS[tool]
        if args not in flags:
            return None
        value = _version(output)
        return Fact(attribute, value, where, command.strip()) if value else None
    if tool == "sw_vers" and args in ("", "-productVersion", "--productVersion"):
        m = re.search(r"ProductVersion:\s*(\d+(?:\.\d+)*)\s*$", output, re.M) if not args \
            else re.fullmatch(r"\s*(\d+(?:\.\d+)*)\s*", output)
        return Fact("macos_version", m.group(1), "machine", command.strip()) if m else None
    if tool in ("uname", "arch") and args == ("-m" if tool == "uname" else ""):
        value = output.strip()
        ok = re.fullmatch(r"[A-Za-z0-9_]+", value) and not FAILED.search(value)
        return Fact("cpu_architecture", value, "machine", command.strip()) if ok else None
    return None


def _brew_info(args: list[str], output: str, command: str) -> Optional[Fact]:
    """``brew info <formula>``: the installed version, from its "Installed Versions" line or Cellar path."""
    names = [a for a in args if not a.startswith("-")]
    if len(names) != 1 or FAILED.search(output) or re.search(r"^Not installed$", output, re.M):
        return None
    name = names[0].rsplit("/", 1)[-1]  # homebrew/core/node -> node
    n = re.escape(name)
    found = (re.findall(rf"^{n} (\d\S*)(.*)$", output, re.M)  # gh 2.103.3 → 2.106.0 (...) [Linked]
             or re.findall(rf"^\S*/(?:Cellar|Caskroom)/{n}/(\d\S*)(.*)$", output, re.M))  # older brew
    if len(found) > 1:  # several installed: keep the linked one
        found = [f for f in found if "[Linked]" in f[1] or f[1].rstrip().endswith("*")]
    if len(found) != 1:
        return None
    version = re.sub(r"_\d+$", "", found[0][0])  # 3.14.3_1: the _1 is Homebrew's own rebuild number
    attribute = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + "_version"
    return Fact(attribute, version, "machine", command.strip())


def _git_config(args: list[str], output: str, command: str) -> Optional[Fact]:
    """``git config [--global] [--get] user.name`` or ``user.email``."""
    flags = {a for a in args if a.startswith("--")}
    keys = [a for a in args if not a.startswith("--")]
    if len(keys) != 1 or keys[0] not in ("user.name", "user.email") or flags - {"--global", "--get"}:
        return None
    value = output.strip()
    if not value or "\n" in value or FAILED.search(value):
        return None
    where = "machine" if "--global" in flags else "project"
    return Fact("git_" + keys[0].replace(".", "_"), value, where, command.strip())


def read(command: str, output: str) -> list[Fact]:
    """The lasting facts ``command`` printed in ``output``; empty when unsure."""
    if not command or not output or not output.strip():
        return []
    parts = [p for p in SPLIT.split(command.strip()) if p]
    if len(parts) == 1:
        fact = _read_one(parts[0], output)
        return [fact] if fact else []
    lines = [line for line in output.strip().splitlines() if line.strip()]
    if len(lines) != len(parts):
        return []  # can't tell which line came from which command
    facts = [_read_one(p, line) for p, line in zip(parts, lines)]
    return facts if all(facts) else []  # type: ignore[return-value]
