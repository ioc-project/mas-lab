#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parse ``[@source/]name[@selector]``. A leading ``@`` always starts a source id."""

from __future__ import annotations

from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import ArtifactRef

_NAME = "abcdefghijklmnopqrstuvwxyz0123456789._-"


def parse_ref(text: str) -> ArtifactRef:
    """Split a spec or CLI ref. Raises ValueError with the fix, not a stack dump."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("artifact ref is empty; write a name or @source/name@selector")
    source = ""
    rest = raw
    if raw.startswith("@"):
        body = raw[1:]
        if not body or "/" not in body:
            raise ValueError(f"artifact ref {raw!r} needs @source/name; the source id comes after @")
        source, rest = body.split("/", 1)
        source = source.strip()
        if not source or "/" in source or not rest.strip():
            raise ValueError(f"artifact ref {raw!r} needs @source/name; the source id cannot contain /")
        if source.startswith("@"):
            raise ValueError(f"artifact ref {raw!r} has an empty source id")
    name = rest
    selector = Selector.latest()
    if "@" in rest:
        name, sel_text = rest.rsplit("@", 1)
        if not sel_text:
            raise ValueError(f"artifact ref {raw!r} has an empty selector after @; write latest or a version")
        selector = Selector.parse(sel_text)
    name = name.strip()
    if not name:
        raise ValueError(f"artifact ref {raw!r} has no name")
    if "/" in name:
        raise ValueError(f"artifact ref {raw!r}: the name cannot contain /")
    if any(ch not in _NAME and not ch.isalpha() for ch in name):
        raise ValueError(f"artifact ref {raw!r}: the name may use letters, digits, dot, underscore, hyphen")
    return ArtifactRef(name=name, source=source, selector=selector, raw=raw)


def format_ref(ref: ArtifactRef) -> str:
    sel = str(ref.selector)
    body = f"{ref.name}@{sel}" if sel and sel != "latest" else ref.name
    return f"@{ref.source}/{body}" if ref.source else body
