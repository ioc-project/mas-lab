#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""bundle_codec and artifact_verifier plugins."""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest
from library_ioa.plugins.codecs import TarGzCodec, TreeCodec, ZipCodec
from library_ioa.plugins.digest_verifier import DigestVerifier
from mas.runtime.catalog.digest import bundle_digest
from mas.runtime.catalog.errors import DigestMismatch
from mas.runtime.catalog.types import Resolved

LIMITS = {"max_file_bytes": 1000, "max_bundle_bytes": 5000, "max_files": 10}


def test_tar_gz_and_zip_unpack(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("SKILL.md")
        data = b"hello"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    TarGzCodec().unpack(buf.getvalue(), tmp_path / "tar", **LIMITS)
    assert (tmp_path / "tar" / "SKILL.md").read_bytes() == b"hello"

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as archive:
        archive.writestr("SKILL.md", "hi")
    ZipCodec().unpack(zbuf.getvalue(), tmp_path / "zip", **LIMITS)
    assert (tmp_path / "zip" / "SKILL.md").read_bytes() == b"hi"


def test_tree_codec_refuses_bytes(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="directory"):
        TreeCodec().unpack(b"", tmp_path, **LIMITS)


def test_digest_verifier(tmp_path: Path) -> None:
    (tmp_path / "SKILL.md").write_text("x", encoding="utf-8")
    good = bundle_digest(tmp_path)
    verifier = DigestVerifier()
    verifier.verify(Resolved(name="s", kind="skill", version="1", digest=good), tmp_path)
    verifier.verify(Resolved(name="s", kind="skill", version="1", digest=""), tmp_path)
    with pytest.raises(DigestMismatch):
        verifier.verify(Resolved(name="s", kind="skill", version="1", digest="sha256:" + "00" * 32), tmp_path)
