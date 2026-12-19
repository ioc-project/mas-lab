#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``models.router`` of an infra: it reaches the leaf the runtime routes with, and the last one named wins."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs

_BASE = """\
apiVersion: infra/v1
kind: LLMProxy
metadata: {name: gateway}
spec:
  protocol: openai
  proxy: {api_base: "https://gw.example/v1", api_key: {secret: gw}}
  models:
    served:
      - {model: gemma4, alias: gemma-worker, hints: [cheap]}
      - {model: gpt-4o, hints: [strong]}
"""
_RULES = "    router: {type: rules, params: {default: cheap}}\n"


def _resolve(tmp_path: Path, *texts: str):
    refs = []
    for index, text in enumerate(texts):
        path = tmp_path / f"i{index}.yaml"
        path.write_text(text, encoding="utf-8")
        refs.append(str(path))
    return resolve_infra_refs(refs, anchor=tmp_path)


def test_the_router_of_an_infra_reaches_its_leaf(tmp_path: Path) -> None:
    infra = _resolve(tmp_path, _BASE + _RULES)
    assert infra.llm_proxies["gateway"]["router"] == {"type": "rules", "params": {"default": "cheap"}}
    assert infra.llm_proxy["router"]["type"] == "rules"
    assert "router" not in _resolve(tmp_path, _BASE).llm_proxies["gateway"]  # no router: the leaf is as before


def test_a_router_needs_a_type(tmp_path: Path) -> None:
    with pytest.raises(InfraResolveError, match=r"models\.router is \{type"):
        _resolve(tmp_path, _BASE + "    router: {params: {}}\n")


def test_the_later_file_of_the_same_leaf_replaces_the_router(tmp_path: Path) -> None:
    later = _BASE + "    router: {type: rules, params: {default: strong}}\n"
    infra = _resolve(tmp_path, _BASE + _RULES, later)
    assert infra.llm_proxies["gateway"]["router"]["params"] == {"default": "strong"}
