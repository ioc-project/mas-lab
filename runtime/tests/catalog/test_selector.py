#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import pytest
from mas.runtime.catalog.ref import format_ref, parse_ref
from mas.runtime.catalog.selector import Selector, pick_version


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("latest", "latest", "latest"),
        ("1.2.0", "exact", "1.2.0"),
        ("^1.2", "caret", "1.2"),
        ("~1.2", "tilde", "1.2"),
        ("main", "tag", "main"),
        ("sha256:" + "ab" * 32, "digest", "sha256:" + "ab" * 32),
    ],
)
def test_parse_selector(text: str, kind: str, value: str) -> None:
    sel = Selector.parse(text)
    assert sel.kind == kind
    assert sel.value == value


def test_empty_selector_is_an_error() -> None:
    with pytest.raises(ValueError, match="empty"):
        Selector.parse("")


def test_prerelease_sorts_before_release() -> None:
    versions = ("1.2.0-rc.1", "1.2.0", "1.1.9")
    assert pick_version(versions, Selector.latest()) == "1.2.0"
    assert pick_version(versions, Selector.latest(include_prerelease=True)) == "1.2.0"


def test_caret_and_tilde() -> None:
    versions = ("1.2.0", "1.2.9", "1.3.0", "2.0.0")
    assert pick_version(versions, Selector.parse("^1.2")) == "1.3.0"
    assert pick_version(versions, Selector.parse("~1.2")) == "1.2.9"


def test_parse_ref_source_and_selector() -> None:
    ref = parse_ref("@team-skills/pdf-tools@1.2.0")
    assert ref.source == "team-skills"
    assert ref.name == "pdf-tools"
    assert str(ref.selector) == "1.2.0"
    assert format_ref(ref) == "@team-skills/pdf-tools@1.2.0"


def test_parse_ref_rejects_empty_selector() -> None:
    with pytest.raises(ValueError, match="empty selector"):
        parse_ref("pdf-tools@")
