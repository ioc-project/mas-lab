#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The hygiene scan skips every dot-directory."""

from mas.lab.config_hygiene import run_hygiene_check


def test_hidden_directories_are_skipped(tmp_path):
    bad = "x:\n  model: vertex_ai/gemini\n"
    for d in ("labs/.hidden/config", "labs/shown/config"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "a.yaml").write_text(bad, encoding="utf-8")
    report = run_hygiene_check(tmp_path)
    paths = [v.path for v in report.violations]
    assert any("shown" in p for p in paths)
    assert not any(".hidden" in p for p in paths)
