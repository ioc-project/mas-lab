#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A layer that declares nothing is accepted; declaring it is checked, and a likely need is suggested."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.validate import validate_file
from mas.ctl.validate.layer_declarations import layer_findings

SOURCE = '''
from mas.library.standard.lib.stack import Layer


class Framer(Layer):
    """Put it above the identity layer, so the header is inside the seal."""
'''


@pytest.fixture
def framer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    (tmp_path / "third_party_framer.py").write_text(SOURCE, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    return {"type": "layer", "name": "framer", "module": "third_party_framer", "class": "Framer"}


def test_an_undeclared_layer_that_reads_like_it_needs_one_gets_the_exact_line_to_add(framer: dict) -> None:
    assert layer_findings(framer, [framer]) == [
        (
            "warning",
            "layer framer: no recommends_below declared; it mentions the identity layer. If it works better above "
            "one, add `recommends_below: [identity]` to its library.yaml row (use `requires_below` only if it cannot "
            "work without it; optional: the layer works as it is)",
        )
    ]


def test_a_layer_that_declares_is_not_asked_again(framer: dict) -> None:
    for kind in ("requires_below", "recommends_below"):
        framer["attributes"] = {kind: ["identity"]}
        assert layer_findings(framer, [framer]) == []


def test_a_layer_that_declares_nothing_and_mentions_nothing_is_silent() -> None:
    row = {"type": "layer", "name": "plain", "module": "no_such_module_anywhere", "class": "X"}
    assert layer_findings(row, [row]) == []
    assert layer_findings({"type": "governance", "name": "g"}, []) == []


def test_a_need_that_no_layer_provides_is_an_error(framer: dict) -> None:
    framer["attributes"] = {"requires_below": ["idenity"]}
    assert layer_findings(framer, [framer]) == [
        ("error", "layer framer: requires_below 'idenity', which no installed layer provides; fix the name")
    ]


def test_a_recommendation_nothing_provides_is_an_error_too(framer: dict) -> None:
    framer["attributes"] = {"recommends_below": ["idenity"]}
    assert layer_findings(framer, [framer]) == [
        ("error", "layer framer: recommends_below 'idenity', which no installed layer provides; fix the name")
    ]


def test_a_row_that_contradicts_its_class_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "third_party_seal.py").write_text("class Seal:\n    provides = ('sealing',)\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    row = {
        "type": "layer",
        "name": "seal",
        "module": "third_party_seal",
        "class": "Seal",
        "attributes": {"provides": ["signing"]},
    }
    assert layer_findings(row, [row]) == [
        ("error", "layer seal: the row says provides: ['signing'] but the class says ['sealing']")
    ]


def test_validate_prints_the_suggestion_and_still_passes(framer: dict, tmp_path: Path) -> None:
    path = tmp_path / "library.yaml"
    doc = {"apiVersion": "mas/v1", "kind": "Library", "name": "third-party", "plugins": [framer]}
    path.write_text(yaml.safe_dump(doc))
    result = validate_file(path, kind="library")
    assert result.ok, result.issues
    assert any("add `recommends_below: [identity]`" in i.message and i.level == "warning" for i in result.issues)
