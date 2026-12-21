#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every generated file is in sync with its source (``task verify-generated``, ``scripts/gen_all.py``)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_generated_files_are_current():
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "gen_all.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
