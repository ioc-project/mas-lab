#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.library.lab.steps.services.service_start import ServiceStartStep
from mas.library.lab.steps.services.service_stop import ServiceStopStep


@pytest.mark.asyncio
async def test_service_start_stop_share_process_manager(tmp_path: Path) -> None:
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "services.yaml").write_text(
        "\n".join(
            [
                "apiVersion: infra/v1",
                "kind: ServiceBundle",
                "metadata: {name: demo}",
                "spec:",
                "  services:",
                "    sleeper:",
                "      backend: process",
                '      command: [python3, -c, "import time; time.sleep(30)"]',
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "experiment.yaml").write_text("name: demo\n", encoding="utf-8")
    ctx = SimpleNamespace(
        output_dir=tmp_path,
        pipeline=SimpleNamespace(config_path=tmp_path / "experiment.yaml"),
    )
    start = ServiceStartStep(
        "start",
        {"service": "sleeper", "health_timeout": 0, "keep_running": True},
    )
    stop = ServiceStopStep("stop", {"service": "sleeper"})
    started = await start.execute(ctx)
    assert started.metadata["started"] is True
    stopped = await stop.execute(ctx)
    assert stopped.metadata["stopped"] is True
    missing = await ServiceStartStep("miss", {"service": "nope", "health_timeout": 0}).execute(ctx)
    assert missing.metadata["started"] is False


def _bundle(tmp_path: Path, command: str, health_url: str) -> SimpleNamespace:
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "services.yaml").write_text(
        "\n".join(
            [
                "apiVersion: infra/v1",
                "kind: ServiceBundle",
                "metadata: {name: demo}",
                "spec:",
                "  services:",
                "    web:",
                "      backend: process",
                f"      command: {command}",
                f"      health_check: {{url: '{health_url}'}}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "experiment.yaml").write_text("name: demo\n", encoding="utf-8")
    return SimpleNamespace(output_dir=tmp_path, pipeline=SimpleNamespace(config_path=tmp_path / "experiment.yaml"))


@pytest.mark.asyncio
async def test_service_start_waits_for_the_health_url(tmp_path: Path) -> None:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ctx = _bundle(
        tmp_path,
        f'[python3, -m, http.server, "{port}", --bind, 127.0.0.1]',
        f"http://127.0.0.1:{port}/",
    )
    try:
        out = await ServiceStartStep("start", {"service": "web", "health_timeout": 20}).execute(ctx)
        assert out.metadata["healthy"] is True
    finally:
        await ServiceStopStep("stop", {"service": "web"}).execute(ctx)


@pytest.mark.asyncio
async def test_service_start_says_unhealthy_when_the_url_never_answers(tmp_path: Path) -> None:
    ctx = _bundle(tmp_path, '[python3, -c, "import time; time.sleep(30)"]', "http://127.0.0.1:9/")
    try:
        out = await ServiceStartStep("start", {"service": "web", "health_timeout": 1}).execute(ctx)
        assert out.metadata["started"] is True and out.metadata["healthy"] is False
    finally:
        await ServiceStopStep("stop", {"service": "web"}).execute(ctx)
