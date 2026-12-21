#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Plugins that need environment values read them from the host environment, never ``os.environ``."""

from __future__ import annotations

import os
from unittest import mock

from mas.library.standard.lib import tls
from mas.library.standard.plugins.sandbox.workdir import WorkdirSandbox
from mas.runtime import hostenv


def test_ca_bundle_comes_from_the_host_environment(tmp_path) -> None:
    bundle = tmp_path / "ca.pem"
    bundle.write_text("pem", encoding="utf-8")
    with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(bundle)}):
        assert tls._default_ca_bundle() == str(bundle)


def test_two_concurrent_sandbox_calls_never_see_each_others_root(tmp_path) -> None:
    import threading
    import time

    seen: dict[str, str] = {}

    def call(name: str) -> None:
        sandbox = WorkdirSandbox(tmp_path / name)

        def probe() -> str:
            time.sleep(0.05)  # the other thread is trying to enter meanwhile
            return os.getcwd()

        seen[name] = sandbox.run(probe)

    threads = [threading.Thread(target=call, args=(n,)) for n in ("a", "b")]
    before = os.getcwd()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert {n: os.path.realpath(p) for n, p in seen.items()} == {n: os.path.realpath(tmp_path / n) for n in ("a", "b")}
    assert os.getcwd() == before
    assert hostenv.get("MAS_EXECUTE_ROOT") is None
    assert "MAS_EXECUTE_ROOT" not in os.environ
