#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One order: the command-line setting beats the spec, the spec beats the default (TLS off stays off)."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.lib.llm.cache import bind_default_path, bound_default_path, resolve_cache_path
from mas.library.standard.lib.llm_scheduler import resolve_state_path
from mas.library.standard.lib.tls import resolve_ssl_verify
from mas.runtime import settings


def test_cache_path_setting_beats_spec_and_bound(tmp_path):
    with bind_default_path(str(tmp_path / "bound.json")):
        assert bound_default_path() == str(tmp_path / "bound.json")
        assert resolve_cache_path() == (tmp_path / "bound.json").resolve()
        assert resolve_cache_path(tmp_path / "spec.json") == (tmp_path / "spec.json").resolve()
        with settings.using({"MAS_LLM_CACHE": str(tmp_path / "cli.json")}):
            assert resolve_cache_path(tmp_path / "spec.json") == (tmp_path / "cli.json").resolve()
            assert resolve_cache_path() == (tmp_path / "cli.json").resolve()


def test_scheduler_state_setting_beats_the_spec_path(tmp_path):
    assert resolve_state_path(tmp_path / "spec.json") == (tmp_path / "spec.json").resolve()
    with settings.using({"MAS_LLM_SCHEDULER_STATE": str(tmp_path / "cli.json")}):
        assert resolve_state_path(tmp_path / "spec.json") == Path(tmp_path / "cli.json").resolve()
        assert resolve_state_path() == Path(tmp_path / "cli.json").resolve()


def test_tls_spec_off_stays_off_and_setting_off_wins():
    assert resolve_ssl_verify({"verify_ssl": False}) is False
    with settings.using({"MAS_LLM_VERIFY_SSL": "true"}):
        assert resolve_ssl_verify({"verify_ssl": False}) is False
    with settings.using({"MAS_LLM_VERIFY_SSL": "false"}):
        assert resolve_ssl_verify({}) is False
