#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kind-agnostic remote artifact catalog. Import this package only when a library is declared."""

from mas.runtime.catalog.contract import ArtifactFormat, ArtifactVerifier, BundleCodec, CatalogSource
from mas.runtime.catalog.errors import CatalogError, DigestMismatch, NotFound, PathUnsafe, Unavailable, Unsupported
from mas.runtime.catalog.ref import parse_ref
from mas.runtime.catalog.selector import Selector, pick_version
from mas.runtime.catalog.types import ArtifactRef, EntryInfo, LibraryConfig, ListPage, Resolved, Trust, TrustLevel

__all__ = [
    "ArtifactFormat",
    "ArtifactRef",
    "ArtifactVerifier",
    "BundleCodec",
    "CatalogError",
    "CatalogSource",
    "DigestMismatch",
    "EntryInfo",
    "LibraryConfig",
    "ListPage",
    "NotFound",
    "PathUnsafe",
    "Resolved",
    "Selector",
    "Trust",
    "TrustLevel",
    "Unavailable",
    "Unsupported",
    "parse_ref",
    "pick_version",
]
