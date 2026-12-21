#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The retry layer reads MAS_LLM_HTTP_* from the job's run settings."""

from __future__ import annotations

from mas.ctl.session.llm_retry_env import llm_http_retry_overrides
from mas.runtime import settings


def test_unset_settings_are_an_empty_overlay() -> None:
    with settings.using({}):
        assert llm_http_retry_overrides() == {}


def test_retries_are_extra_attempts() -> None:
    with settings.using({"MAS_LLM_HTTP_RETRIES": "2"}):
        assert llm_http_retry_overrides() == {"max_attempts": 3}


def test_backoff_disables_jitter() -> None:
    with settings.using({"MAS_LLM_HTTP_RETRY_BACKOFF": "0.25"}):
        assert llm_http_retry_overrides() == {"backoff_s": 0.25, "jitter": False}
