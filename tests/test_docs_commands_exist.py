# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Every command and flag the docs show exists.

A first-run report found documented commands and options that the tools did not have.
This reads the fenced shell blocks of the docs and checks each ``mas-lab`` / ``mas-ctl``
subcommand with ``--help``, and each long flag as a whole option token of that help text.
"""

from __future__ import annotations

import re
import shlex
from collections import defaultdict
from pathlib import Path

import pytest
from tutorial_support import REPO_ROOT, run_cli

_FENCE = re.compile(r"```(?:bash|sh|shell|console|zsh)\n(.*?)```", re.S)
_TOOLS = ("mas-lab", "mas-ctl")
# words that follow the tool name in prose or in a sentence, not subcommands
_SKIP = {"does", "reads", "follows", "<", "..."}


def _doc_files() -> list[Path]:
    files = [REPO_ROOT / "README.md"]
    files += sorted((REPO_ROOT / "docs").rglob("*.md"))
    return [f for f in files if f.is_file() and "blog" not in f.parts and "paper" not in f.parts]


def _commands() -> dict[tuple[str, tuple[str, ...]], set[str]]:
    """(tool, up to three lowercase words after it) → long flags used on those lines in the docs."""
    found: dict[tuple[str, tuple[str, ...]], set[str]] = defaultdict(set)
    for doc in _doc_files():
        for block in _FENCE.findall(doc.read_text(encoding="utf-8")):
            for line in block.replace("\\\n", " ").splitlines():
                line = line.strip().removeprefix("$ ")
                try:
                    words = shlex.split(line, comments=True)
                except ValueError:
                    continue
                if len(words) < 2 or words[0] not in _TOOLS or words[1] in _SKIP:
                    continue
                path: list[str] = []
                for w in words[1:4]:
                    if not re.fullmatch(r"[a-z][a-z0-9-]*", w):
                        break
                    path.append(w)
                if not path:
                    continue
                flags = {w.split("=")[0] for w in words[1:] if re.fullmatch(r"--[a-z][a-z-]*(=.*)?", w)}
                found[(words[0], tuple(path))] |= flags
    return found


_COMMANDS = _commands()


def _help(tool: str, path: tuple[str, ...]) -> tuple[int, str]:
    result = run_cli([tool, *path, "--help"], timeout=60)
    return result.returncode, result.stdout + result.stderr


@pytest.mark.parametrize("tool,path", sorted(_COMMANDS), ids=lambda v: v if isinstance(v, str) else "-".join(v))
def test_documented_command_and_flags_exist(tool, path):
    # the words after the subcommand may be arguments (``mas-ctl chat hello``): use the deepest that is a command
    for depth in range(len(path), 0, -1):
        code, text = _help(tool, path[:depth])
        if code == 0:
            break
    assert code == 0, f"`{tool} {path[0]}` is in the docs but the tool has no such command:\n{text[-400:]}"
    if "\nCommands:" in text:
        return  # a command group: the flags on the line belong to a verb written after an argument
    # a whole option token, not a part of another option or of a sentence of the help
    missing = sorted(f for f in _COMMANDS[(tool, path)] if not re.search(rf"(?<![\w-]){re.escape(f)}(?![\w-])", text))
    assert not missing, (
        f"`{tool} {' '.join(path[:depth])}` is documented with {missing}, which its --help does not list"
    )


def test_the_docs_show_commands():
    assert len(_COMMANDS) > 20, "no commands found in the docs: the scan is broken"


def test_install_docs_never_pin_a_version_or_commit():
    """Install the latest release: a pin goes stale and hides fixes."""
    pin = re.compile(
        r"pip install[^\n`]*\bmas-[a-z-]+==|git (?:checkout|reset --hard) [0-9a-f]{7,40}\b|mas-lab@[0-9a-f]{7,40}"
    )
    hits = [
        f"{doc.relative_to(REPO_ROOT)}: {m.group(0)}"
        for doc in _doc_files()
        for m in pin.finditer(doc.read_text(encoding="utf-8"))
    ]
    assert not hits, "docs pin a version or commit:\n" + "\n".join(hits)
