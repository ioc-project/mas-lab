#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Load-time warnings for still-accepted legacy experiment/dataset shapes.

The rows live in :data:`mas.runtime.deprecation.DEPRECATIONS`.
Callers must keep loading the old shape. Warn once per (code, where) so a
250-item dataset does not flood the log. Docs URLs are the published site;
the source path is in the message so a local checkout still works.
"""

from __future__ import annotations

import logging
import warnings

from mas.runtime.deprecation import deprecation

logger = logging.getLogger(__name__)

DOCS_BASE = "https://ioc-project.github.io/mas-lab"

_emitted: set[tuple[str, str]] = set()


def docs_url(docs_path: str) -> str:
    """MkDocs publishes ``docs/foo.md#bar`` as ``/foo/#bar``."""
    path, _, frag = docs_path.partition("#")
    html = path.removesuffix(".md").strip("/")
    url = f"{DOCS_BASE}/{html}/"
    if frag:
        url = f"{url}#{frag}"
    return url


def warn_deprecated(code: str, *, where: str) -> None:
    """Emit a DeprecationWarning and a log warning. No-op if already seen."""
    row = deprecation(code)
    key = (code, str(where))
    if key in _emitted:
        return
    _emitted.add(key)
    url = docs_url(row.docs)
    message = f"{row.message(f'{code} in {where}.')} See {url} (source: docs/{row.docs}). It still loads."
    warnings.warn(message, DeprecationWarning, stacklevel=2)
    logger.warning(message)


def clear_deprecation_warnings() -> None:
    """Test helper: allow the same (code, where) to warn again."""
    _emitted.clear()
