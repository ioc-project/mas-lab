#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A built wheel holds every file its package tracks under ``src/``.

A published ``mas-lab-library-standard`` once lacked its ``plugins`` package, so ``mas-ctl --version`` crashed on
a fresh ``pip install``. This builds each workspace package and compares the wheel with the files git tracks.
Without ``uv`` the test is skipped; a failed build fails it.
"""

from __future__ import annotations

import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["workspace"]["members"]


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is needed to build wheels")
@pytest.mark.parametrize("member", MEMBERS)
def test_wheel_holds_every_tracked_file(member, tmp_path):
    package = ROOT / member
    build = subprocess.run(
        ["uv", "build", "--wheel", "-o", str(tmp_path), str(package)], capture_output=True, text=True, timeout=300
    )
    assert build.returncode == 0, build.stderr
    wheel = next(tmp_path.glob("*.whl"))
    packed = set(zipfile.ZipFile(wheel).namelist())
    # every file git tracks under src/ (modules and package data such as schemas and templates)
    tracked = subprocess.run(
        ["git", "ls-files", "--", "src"], cwd=package, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    expected = {name.removeprefix("src/") for name in tracked if "/tests/" not in f"/{name}"}
    assert expected, f"{member} has no sources under src/"
    assert not sorted(expected - packed)[:5], f"{member}: not in the wheel: {sorted(expected - packed)[:5]}"


def test_every_dependency_of_the_meta_package_is_published_by_the_workflow():
    """``pip install mas-lab`` resolves each requirement on PyPI, so the publish job must upload each one."""
    import re

    workflow = (ROOT / ".github" / "workflows" / "publish.yml").read_text()
    published = set(re.findall(r'\("([a-z0-9-]+)", "[^"]+"\)', workflow))
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    needed = {re.split(r"[<>=\[ ;~!]", dep, maxsplit=1)[0] for dep in meta}
    needed = {name for name in needed if name.startswith("mas-lab")}
    assert needed, "the root package names no mas-lab dependency"
    assert not sorted(needed - published), f"not in publish.yml: {sorted(needed - published)}"
    for member in MEMBERS:
        name = tomllib.loads((ROOT / member / "pyproject.toml").read_text())["project"]["name"]
        if name != "mas-lab-testkit":
            assert name in published, f"{name} is a workspace package that publish.yml does not upload"
