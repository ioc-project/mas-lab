#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``agent_directory`` contract: how a plugin is found, built and refused an operation it does not declare."""

from __future__ import annotations

import pytest
from mas.ctl.directory import (
    CAPABILITIES,
    PUBLISH,
    QUERY_FIELDS,
    SEARCH,
    DirectoryError,
    Unsupported,
    check_query,
    directory_class,
    open_directory,
    require,
)


class ReadOnly:
    kind = "read-only"
    capabilities = frozenset({SEARCH})

    def __init__(self, params, reveal):
        self.built_with = (params, reveal)


def test_require_refuses_what_a_plugin_did_not_declare():
    directory = ReadOnly({}, None)
    require(directory, SEARCH)
    with pytest.raises(Unsupported, match="'read-only' does not support publish") as info:
        require(directory, PUBLISH)
    assert isinstance(info.value, DirectoryError)
    assert CAPABILITIES == {"search", "publish", "withdraw"}


def test_open_directory_builds_the_registered_plugin_with_params_and_reveal():
    def reveal(ref):
        return ""

    built = open_directory("agntcy-dir", {"server_address": "x:1"}, reveal)
    assert type(built) is directory_class("agntcy-dir")


def test_an_unknown_plugin_is_an_error_and_no_class():
    assert directory_class("no-such-directory") is None
    with pytest.raises(DirectoryError, match="'no-such-directory' is not installed"):
        open_directory("no-such-directory", {}, lambda ref: "")


def test_a_query_holds_only_the_known_fields_with_non_empty_strings():
    assert check_query({}) == {}
    assert check_query({"name": "a*", "skill": "x/y"}) == {"name": "a*", "skill": "x/y"}
    assert QUERY_FIELDS == ("name", "version", "author", "skill", "domain")
    for bad in ({"id": "x"}, {"name": ""}, {"name": 1}, ["name"]):
        with pytest.raises(DirectoryError, match="directory search"):
            check_query(bad)
