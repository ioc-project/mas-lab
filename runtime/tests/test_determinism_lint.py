#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The runtime touches the world only where ``io_allowlist.yaml`` says, and nothing that decides does it unannounced."""

from __future__ import annotations

from mas.testkit.machines import determinism as lint


def test_the_runtime_touches_the_world_only_where_the_list_says() -> None:
    assert lint.problems() == []


def test_the_scan_finds_each_family() -> None:
    src = (
        "import socket, subprocess, uuid, time, shutil\n"
        "import os\n"
        "from datetime import datetime\n"
        "async def f():\n"
        "    await g()\n"
        "    open('x'); os.environ['k']; datetime.now()\n"
    )
    assert lint.families_of(src) == {"net", "proc", "rand", "time", "fs", "env", "await"}
    assert lint.families_of("import json\nx = sorted({1, 2})\n") == set()


def test_a_new_use_a_stale_listing_and_an_unexplained_zone_listing_are_each_a_problem() -> None:
    found = {"engine/x.py": ["time"], "kernel/y.py": ["fs"]}
    data = {"allowed": {"engine/x.py": ["time", "net"], "kernel/y.py": ["fs"], "kernel/z.py": []}, "zone_reasons": {}}
    found_problems = lint.problems(found, data)
    assert any("engine/x.py is listed for ['net']" in p for p in found_problems)
    assert any("kernel/y.py decides" in p for p in found_problems)
    assert lint.problems({"engine/w.py": ["await"]}, {"allowed": {}, "zone_reasons": {}}) == [
        "engine/w.py uses ['await'], which the list does not allow: an effect is an executor's"
    ]


def test_the_zone_awaits_only_in_the_loop_and_in_the_send_of_a_carried_message() -> None:
    awaiting = [p for p, fams in lint.scan().items() if lint.in_zone(p) and "await" in fams]
    assert awaiting == ["driver/loop.py", "machines/carry.py"]
