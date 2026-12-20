#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.tools`` names that a tool server offers are kept for the registry, not loaded as local tools."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.tools.local import load_local_tool_provider
from mas.runtime.registry.provider_protocol import ManifestToolLoadError


def test_with_a_server_a_name_no_catalog_knows_and_a_pattern_are_deferred(tmp_path):
    local = load_local_tool_provider(["records_get", "records_search_*", "*"], tmp_path, remote_names_ok=True)
    assert local.deferred_tool_names == ("records_get", "records_search_*", "*")


def test_without_a_server_an_unknown_name_is_still_an_error(tmp_path):
    with pytest.raises(ManifestToolLoadError, match="not found in any library catalog"):
        load_local_tool_provider(["records_get"], tmp_path)


def test_without_a_server_a_pattern_is_an_error_too(tmp_path):
    with pytest.raises(ManifestToolLoadError, match="not found in any library catalog"):
        load_local_tool_provider(["records_*"], tmp_path)
