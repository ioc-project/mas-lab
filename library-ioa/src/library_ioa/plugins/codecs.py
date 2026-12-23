#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""bundle_codec plugins: tree, tar-gz, zip. Shared extractor; no protocol imports."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.catalog.extract import extract_tar_gz, extract_zip


class TreeCodec:
    name = "tree"

    def unpack(
        self,
        data: bytes,
        dest: Path,
        *,
        max_file_bytes: int,
        max_bundle_bytes: int,
        max_files: int,
    ) -> None:
        raise TypeError("tree codec unpacks a directory, not bytes; pull uses per-file fetch")


class TarGzCodec:
    name = "tar-gz"

    def unpack(
        self,
        data: bytes,
        dest: Path,
        *,
        max_file_bytes: int,
        max_bundle_bytes: int,
        max_files: int,
    ) -> None:
        extract_tar_gz(
            data, dest, max_file_bytes=max_file_bytes, max_bundle_bytes=max_bundle_bytes, max_files=max_files
        )


class ZipCodec:
    name = "zip"

    def unpack(
        self,
        data: bytes,
        dest: Path,
        *,
        max_file_bytes: int,
        max_bundle_bytes: int,
        max_files: int,
    ) -> None:
        extract_zip(data, dest, max_file_bytes=max_file_bytes, max_bundle_bytes=max_bundle_bytes, max_files=max_files)
