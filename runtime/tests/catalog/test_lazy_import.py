#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""No ArtifactLibraryRegistry means mas.runtime.catalog is never imported."""

from __future__ import annotations

import subprocess
import sys


def test_importing_runtime_does_not_load_catalog() -> None:
    code = (
        "import mas.runtime\n"
        "import sys\n"
        "loaded = [m for m in sys.modules if m.startswith('mas.runtime.catalog')]\n"
        "print('LOADED', loaded)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=30)
    assert out.stdout.strip().splitlines()[-1] == "LOADED []"
