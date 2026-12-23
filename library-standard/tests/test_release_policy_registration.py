#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A release policy written outside MAS Lab is found and built, from a lab and from an app.

The plugin lives in a folder of its own with a ``library.yaml``. It imports only the contract
(``mas.library.standard.lib.release_policy``). A lab lists the folder in ``lab.libraries``; an app keeps it at its
root, where the walk up from the app finds it.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import mas.library_roots as library_roots
import pytest
from mas.library.standard.lib import release_policy as policies
from mas.runtime.registry import PluginRegistry
from mas.runtime.registry import bootstrap as registry_bootstrap

_PLUGIN = textwrap.dedent(
    """
    from mas.library.standard.lib.release_policy import Candidate, Decision, ReleasePolicy


    class AllowAll(ReleasePolicy):
        PARAMS_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}

        @classmethod
        def from_spec(cls, params):
            return cls()

        async def decide(self, candidate: Candidate) -> Decision:
            return Decision(True, "allowed")
    """
)


def _library(root: Path, package: str) -> Path:
    root.mkdir(parents=True)
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "policy.py").write_text(_PLUGIN, encoding="utf-8")
    (root / "library.yaml").write_text(
        f"apiVersion: mas/v1\nkind: Library\nname: {package}\nversion: '0.1.0'\ntypes: [release_policy]\n"
        f"plugins:\n  - type: release_policy\n    name: {package}-allow\n    module: {package}.policy\n"
        "    class: AllowAll\n",
        encoding="utf-8",
    )
    return root


def _registry(monkeypatch: pytest.MonkeyPatch, cwd: Path, home: Path) -> PluginRegistry:
    monkeypatch.delenv("MAS_LIBRARY_PATHS", raising=False)
    monkeypatch.setattr(library_roots, "_installed_named_libraries", lambda: {})
    monkeypatch.setattr(
        "mas.runtime.workspace_config.RuntimeWorkspaceConfig.load",
        classmethod(lambda cls, start=None: cls({})),
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    registry = PluginRegistry()
    registry_bootstrap._register_library_plugins(registry)
    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: registry)
    return registry


@pytest.mark.parametrize("home", ["lab", "app"])
def test_an_outside_release_policy_is_built_from_its_row(tmp_path, monkeypatch, home) -> None:
    name = f"outside_{home}"
    if home == "lab":
        cwd = tmp_path / "w" / "x" / "some.lab"
        cwd.mkdir(parents=True)
        _library(cwd / name, name)
        (cwd / "lab-config.yaml").write_text(f"lab:\n  name: some\n  libraries:\n    - {name}/\n", encoding="utf-8")
    else:
        app_root = tmp_path / "w" / "x" / name
        _library(app_root, name)
        cwd = app_root / "apps" / "checkout"
        cwd.mkdir(parents=True)
    monkeypatch.syspath_prepend(str(cwd if home == "lab" else cwd.parent.parent.parent))
    _registry(monkeypatch, cwd, tmp_path / "w")

    policy = policies.build({"plugin": f"{name}-allow"})

    assert type(policy).__name__ == "AllowAll"
    assert isinstance(policy, policies.ReleasePolicy)
    sys.modules.pop(f"{name}.policy", None)
