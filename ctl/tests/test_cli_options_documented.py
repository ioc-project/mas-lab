#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every long option of ``mas-ctl`` is in the docs.

``tests/test_docs_commands_exist.py`` checks the other way (every flag the docs show exists). Together they keep the
command-line reference and the commands from drifting. The doc cells are richer than the ``help=`` strings, so they stay
hand-written; this only asks that each option is named somewhere under ``docs/`` or in the README.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import click
from mas.ctl.cli.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]


def _commands(cmd: click.Command, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], click.Command]]:
    yield path, cmd
    if isinstance(cmd, click.Group):
        ctx = click.Context(cmd)
        for name in cmd.list_commands(ctx):
            sub = cmd.get_command(ctx, name)
            if sub is not None:
                yield from _commands(sub, (*path, name))


def test_every_long_option_of_mas_ctl_is_in_the_docs():
    docs = "\n".join(
        p.read_text(encoding="utf-8") for p in [REPO_ROOT / "README.md", *(REPO_ROOT / "docs").rglob("*.md")]
    )
    missing = sorted(
        f"mas-ctl {' '.join(path)}: {opt}"
        for path, cmd in _commands(app)
        for param in cmd.params
        if isinstance(param, click.Option) and not param.hidden
        for opt in (*param.opts, *param.secondary_opts)
        if opt.startswith("--") and opt != "--help" and not re.search(rf"(?<![\w-]){re.escape(opt)}(?![\w-])", docs)
    )
    assert not missing, "options with no mention in docs/:\n" + "\n".join(missing)
