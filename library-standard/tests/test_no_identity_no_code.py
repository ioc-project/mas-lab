#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An app with no Identity row loads no identity code: the plugin list names the plugins, it does not import them."""

from __future__ import annotations

import subprocess
import sys
import textwrap

_SCRIPT = textwrap.dedent(
    """
    import sys
    from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
    from mas.runtime.driver.simulated import SimulatedEngine
    from mas.runtime.registry import get_registry

    manifest = {
        "apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "plain"},
        "spec": {"description": "plain", "context": {"role": "Answer."}},
    }
    options = InstantiationOptions(agent_manifest=manifest, validate_manifests=False, engine=SimulatedEngine())
    instantiate_runtime(options)
    from mas.library.standard.lib.system_plugin_host import load_system_plugins

    load_system_plugins(manifest["spec"])  # asks every system plugin whether it wants to load: imports each class
    assert "identity" in get_registry().list_names("system_plugin")  # listed ...
    loaded = sorted(m for m in sys.modules if m.startswith("mas.library.standard.lib.identity"))
    print("LOADED", loaded)  # ... and not imported
    """
)


def test_importing_the_runtime_and_running_an_app_without_identity_loads_no_identity_library() -> None:
    done = subprocess.run([sys.executable, "-c", _SCRIPT], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "LOADED []" in done.stdout, done.stdout
