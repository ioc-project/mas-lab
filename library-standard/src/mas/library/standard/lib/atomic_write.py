#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Write a file so that a reader sees the old content or the new, never a part."""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path


def write_atomic(path: Path, *, text: str | None = None, copy_from: str | Path | None = None) -> None:
    """Put ``text`` (or a copy of the file ``copy_from``) at ``path`` through a temp file beside it.

    The temp file is flushed to disk and then replaces ``path``. A write that fails leaves the earlier file
    untouched and no temp file behind.
    """
    if (text is None) == (copy_from is None):
        raise ValueError("give exactly one of text and copy_from")
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        if text is not None:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        else:
            shutil.copy2(copy_from, tmp)  # type: ignore[arg-type]
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def write_text_atomic(path: Path, text: str) -> None:
    write_atomic(path, text=text)
