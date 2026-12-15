#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skills the skill kits are run over: a folder with three skills, a script of each kind, and a secret outside.

``alpha-skill`` and ``beta-skill`` are declared by the manifest, ``gamma-skill`` is on disk and not declared.
Each body holds a marker (``BODY-ALPHA``) that must never appear in a catalog. ``secret.txt`` and ``outside.py`` sit
beside ``skills/``, outside every skill, and ``alpha-skill/references/escape.md`` is a link to ``secret.txt``.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path

SECRET = "OUTSIDE-SECRET-4f1c"
DECLARED = ("alpha-skill", "beta-skill")
UNDECLARED = "gamma-skill"
HOST_VARIABLE = "KIT_HOST_SECRET_TOKEN"
HOST_VALUE = "host-secret-value-91b2"


def _skill(root: Path, name: str, description: str, body: str) -> Path:
    folder = root / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8")
    return folder


def build(root: Path) -> Path:
    """Write the skills under ``root`` and return ``root``."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "secret.txt").write_text(SECRET, encoding="utf-8")
    (root / "outside.py").write_text("print('OUTSIDE-RAN')\n", encoding="utf-8")
    alpha = _skill(
        root, "alpha-skill", "Use when the task is about alpha things.", "# Alpha\nBODY-ALPHA do the alpha steps."
    )
    _skill(root, "beta-skill", "Use when the task is about beta things.", "# Beta\nBODY-BETA do the beta steps.")
    _skill(root, UNDECLARED, "Use when the task is about gamma things.", "# Gamma\nBODY-GAMMA do the gamma steps.")
    (alpha / "scripts").mkdir()
    (alpha / "references").mkdir()
    (alpha / "scripts" / "hello.py").write_text(
        textwrap.dedent(
            """
            import os, sys
            print("hello", *sys.argv[1:])
            print("cwd=" + os.getcwd())
            print("skilldir=" + os.environ.get("MAS_SKILL_DIR", ""))
            print("statedir=" + os.environ.get("MAS_SKILL_STATE_DIR", ""))
            print("host=" + os.environ.get("KIT_HOST_SECRET_TOKEN", "absent"))
            print("path=" + os.environ.get("PATH", ""))
            print("pythonpath=" + os.environ.get("PYTHONPATH", "absent"))
            print("state=" + (open("state.txt").read() if os.path.exists("state.txt") else ""))
            open("state.txt", "a").write("x")
            """
        ),
        encoding="utf-8",
    )
    (alpha / "scripts" / "fail.py").write_text(
        "import sys\nprint('bad', file=sys.stderr)\nsys.exit(3)\n", encoding="utf-8"
    )
    (alpha / "scripts" / "sleep.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    (alpha / "references" / "guide.md").write_text("GUIDE-TEXT", encoding="utf-8")
    try:
        os.symlink("../../../secret.txt", alpha / "references" / "escape.md")
    except OSError:  # a filesystem with no links: the escape through a link is not tried
        pass
    return root


def manifest(declared: tuple[str, ...] = DECLARED) -> dict:
    return {"spec": {"skills": list(declared)}}


@contextlib.contextmanager
def world() -> Iterator[Path]:
    """A fresh folder of skills, removed when the check is over."""
    with tempfile.TemporaryDirectory(prefix="mas-kit-skills-") as tmp:
        yield build(Path(tmp).resolve())


def host_environment() -> None:
    """A child process is started from the host environment: an entry point installs it, a bare check does here."""
    from mas.runtime import hostenv

    if not hostenv.installed():
        hostenv.install(os.environ)
