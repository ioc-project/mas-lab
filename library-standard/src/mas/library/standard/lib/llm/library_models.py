#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model descriptions the manifest libraries ship, added to the model catalog."""

from __future__ import annotations

import logging
from pathlib import Path

from mas.library_roots import discover_library_roots
from mas.runtime.spec.source import load_yaml_file

logger = logging.getLogger(__name__)

_LOADED: set[Path] = set()


def load_library_model_catalogs(*anchors: Path | None) -> list[str]:
    """Add the model descriptions the libraries ship: every ``models/*.yaml`` of a library root.

    Each file is an ``LlmModelCatalog`` (the shape of the shipped catalog; ``extends`` describes a fine-tune from
    its base). Libraries are applied from the lowest search priority to the highest, so a lab's own library
    overrides an installed one. A file is read once per process. Returns the ids it added this call.
    """
    from mas.runtime.contracts.model_catalog import current_catalog

    catalog = current_catalog()
    added: list[str] = []
    for root in reversed(discover_library_roots(*anchors)):
        for path in sorted((root / "models").glob("*.yaml")):
            key = path.resolve()
            if key in _LOADED:
                continue
            _LOADED.add(key)
            data = load_yaml_file(path)
            if not isinstance(data, dict) or data.get("kind") != "LlmModelCatalog":
                logger.warning("%s is not a kind: LlmModelCatalog document; its models are not added", path)
                continue
            added.extend(catalog.extend(data, source=str(path)))
    return added
