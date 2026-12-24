#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Errors a catalog source raises. Messages name the library, the ref, and the fix — never a token."""

from __future__ import annotations


class CatalogError(Exception):
    """Base for catalog_source failures."""


class NotFound(CatalogError):
    """Unknown name, or the selector matches nothing."""


class Unsupported(CatalogError):
    """The protocol cannot list, or cannot serve this kind."""


class Unavailable(CatalogError):
    """Network, timeout, rate limit, or the source is down."""


class DigestMismatch(CatalogError):
    """Source digest ≠ local digest, or an immutable selector's bytes moved."""


class PathUnsafe(CatalogError):
    """A path in a bundle would escape the tree or collide."""
