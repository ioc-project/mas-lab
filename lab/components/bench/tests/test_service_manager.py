#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from mas.lab.benchmark.service_manager import ServiceManager


def test_reads_service_bundle_spec(tmp_path: Path) -> None:
    path = tmp_path / "bundle.yaml"
    path.write_text(
        "\n".join(
            [
                "apiVersion: infra/v1",
                "kind: ServiceBundle",
                "metadata: {name: demo}",
                "spec:",
                "  services:",
                "    demo:",
                "      backend: process",
                "      command: [python3, -c, pass]",
                "",
            ]
        ),
        encoding="utf-8",
    )
    mgr = ServiceManager(path)
    assert mgr._services["demo"].backend == "process"
    assert mgr._services["demo"].command == ["python3", "-c", "pass"]


def test_process_start_then_stop_via_shared_manager(tmp_path: Path) -> None:
    import time

    from mas.lab.benchmark.service_manager import shared_manager, stop_all_shared

    path = tmp_path / "bundle.yaml"
    path.write_text(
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
    a = shared_manager(path, output_dir=tmp_path)
    assert a.start("sleeper")
    time.sleep(0.05)
    b = shared_manager(path, output_dir=tmp_path)
    assert a is b
    assert b.stop("sleeper")
    stop_all_shared(include_keep_running=True)


def test_reads_legacy_top_level_services(tmp_path: Path) -> None:
    path = tmp_path / "legacy.yaml"
    path.write_text(
        "services: {demo: {backend: process, command: [python3]}}\n",
        encoding="utf-8",
    )
    mgr = ServiceManager(path)
    assert "demo" in mgr._services


def test_a_process_service_sees_what_an_earlier_service_exports(tmp_path: Path) -> None:
    import sys
    import time

    from mas.lab.benchmark.service_manager import shared_manager, stop_all_shared

    seen = tmp_path / "seen.txt"
    code = f"import os,time; open({str(seen)!r}, 'w').write(os.environ.get('SVC_ENDPOINT', 'missing')); time.sleep(30)"
    path = tmp_path / "bundle.yaml"
    path.write_text(
        "\n".join(
            [
                "apiVersion: infra/v1",
                "kind: ServiceBundle",
                "metadata: {name: demo}",
                "spec:",
                "  services:",
                "    first:",
                "      backend: process",
                f'      command: [{sys.executable!r}, -c, "import time; time.sleep(30)"]',
                "      env: {SVC_ENDPOINT: 'http://first'}",
                "    second:",
                "      backend: process",
                f"      command: [{sys.executable!r}, -c, {code!r}]",
                "",
            ]
        ),
        encoding="utf-8",
    )
    mgr = shared_manager(path, output_dir=tmp_path, base_env={"PATH": "/usr/bin:/bin"})
    try:
        assert mgr.start("first") and mgr.start("second")
        for _ in range(300):
            if seen.exists() and seen.read_text():
                break
            time.sleep(0.05)
        assert seen.read_text() == "http://first"
    finally:
        stop_all_shared(include_keep_running=True)


def _bundle(tmp_path: Path, services: str) -> Path:
    path = tmp_path / "bundle.yaml"
    path.write_text(
        f"apiVersion: infra/v1\nkind: ServiceBundle\nmetadata: {{name: demo}}\nspec:\n  services:\n{services}",
        encoding="utf-8",
    )
    return path


def test_a_failed_start_is_a_warning_unless_the_service_is_required(tmp_path: Path) -> None:
    import pytest
    from mas.ctl.service.spec import ServiceError

    path = _bundle(
        tmp_path,
        "    soft:\n      backend: process\n      command: [no-such-program-xyz]\n"
        "    hard:\n      backend: process\n      required: true\n      command: [no-such-program-xyz]\n",
    )
    mgr = ServiceManager(path, {"output_dir": str(tmp_path)})
    assert mgr.start("soft") is False
    with pytest.raises(ServiceError, match="command not found"):
        mgr.start("hard")
    assert not list(tmp_path.rglob("*.json"))  # a failed start leaves no pidfile


def test_a_required_service_raises_when_its_health_wait_times_out(tmp_path: Path) -> None:
    import pytest
    from mas.ctl.service.spec import ServiceError

    sleeper = '[python3, -c, "import time; time.sleep(30)"]'
    path = _bundle(
        tmp_path,
        f"    soft:\n      backend: process\n      command: {sleeper}\n      health_check: {{url: 'http://127.0.0.1:9/h'}}\n"
        f"    hard:\n      backend: process\n      required: true\n      command: {sleeper}\n"
        "      health_check: {url: 'http://127.0.0.1:9/h'}\n",
    )
    mgr = ServiceManager(path, {"output_dir": str(tmp_path)})
    try:
        assert mgr.start("soft") and mgr.start("hard")
        assert mgr.wait_healthy("soft", 0.2) is False
        with pytest.raises(ServiceError, match="not healthy"):
            mgr.wait_healthy("hard", 0.2)
        assert mgr.wait_healthy("missing", 0.2) is None
    finally:
        mgr.stop_all()


def test_a_process_service_logs_its_output_and_autostart_stops_only_what_it_started(tmp_path: Path) -> None:
    import time

    path = _bundle(
        tmp_path,
        "    talker:\n      backend: process\n"
        "      command: [python3, -u, -c, \"import time; print('hello from talker'); time.sleep(30)\"]\n",
    )
    mgr = ServiceManager(path, {"output_dir": str(tmp_path)})
    mgr.start("talker")
    with mgr.autostart(["talker"]):  # already running: this block owns nothing
        pass
    assert "talker" in mgr._started
    log = tmp_path / ".environment" / "fixtures" / ".services" / "talker" / "fixture.log"
    for _ in range(100):
        if log.is_file() and "hello from talker" in log.read_text():
            break
        time.sleep(0.05)
    assert "hello from talker" in log.read_text()
    with mgr.autostart(["talker"]):
        pass
    mgr.stop("talker")
    assert "talker" not in mgr._started
    with ServiceManager(path, {"output_dir": str(tmp_path)}).autostart(["talker"]) as fresh:
        assert "talker" in fresh._started
    assert not fresh._started  # started by the block, stopped by it
