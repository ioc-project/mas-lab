#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Safe unpack of tar.gz / zip / a directory. Path rules, size caps, no links."""

from __future__ import annotations

import io
import os
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

from mas.runtime.catalog.errors import PathUnsafe
from mas.runtime.catalog.paths import check_manifest_paths, normalised_path, resolve_under

_DEFAULT_FILE_BYTES = 1_048_576
_DEFAULT_BUNDLE_BYTES = 16 * 1_048_576
_DEFAULT_FILES = 512


def extract_tree(
    source: Path,
    dest: Path,
    *,
    max_file_bytes: int = _DEFAULT_FILE_BYTES,
    max_bundle_bytes: int = _DEFAULT_BUNDLE_BYTES,
    max_files: int = _DEFAULT_FILES,
) -> None:
    """Copy a directory tree into *dest*, refusing links and oversize files."""
    dest.mkdir(parents=True, exist_ok=True)
    files: list[tuple[str, Path]] = []
    for item in sorted(source.resolve().rglob("*")):
        if item.is_symlink():
            raise PathUnsafe(f"symlink {item} is not allowed in an artifact tree")
        if item.is_dir():
            continue
        if not item.is_file():
            continue
        rel = item.resolve().relative_to(source.resolve()).as_posix()
        files.append((normalised_path(rel), item))
    check_manifest_paths([rel for rel, _ in files])
    _copy_files(files, dest, max_file_bytes=max_file_bytes, max_bundle_bytes=max_bundle_bytes, max_files=max_files)


def extract_tar_gz(
    data: bytes,
    dest: Path,
    *,
    max_file_bytes: int = _DEFAULT_FILE_BYTES,
    max_bundle_bytes: int = _DEFAULT_BUNDLE_BYTES,
    max_files: int = _DEFAULT_FILES,
) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = [member for member in archive.getmembers() if member.isfile()]
        if len(members) > max_files:
            raise PathUnsafe(f"archive has {len(members)} files; cap is {max_files}")
        raw_names = [_tar_name(member) for member in members]
        prefix = _common_leading_dir(raw_names)
        if prefix:
            raw_names = [name[len(prefix) :] for name in raw_names]
        names = check_manifest_paths(raw_names)
        total = 0
        for member, name in zip(members, names, strict=True):
            if member.issym() or member.islnk():
                raise PathUnsafe(f"archive entry {member.name!r} is a link")
            size = int(member.size or 0)
            if size > max_file_bytes:
                raise PathUnsafe(f"archive file {name!r} is {size} bytes; cap is {max_file_bytes}")
            total += size
            if total > max_bundle_bytes:
                raise PathUnsafe(f"archive is larger than {max_bundle_bytes} bytes")
            extracted = archive.extractfile(member)
            if extracted is None:
                raise PathUnsafe(f"archive file {name!r} could not be read")
            payload = extracted.read(max_file_bytes + 1)
            if len(payload) > max_file_bytes:
                raise PathUnsafe(f"archive file {name!r} is larger than {max_file_bytes} bytes")
            _write_file(dest, name, payload, executable=bool(member.mode & 0o111))


def extract_zip(
    data: bytes,
    dest: Path,
    *,
    max_file_bytes: int = _DEFAULT_FILE_BYTES,
    max_bundle_bytes: int = _DEFAULT_BUNDLE_BYTES,
    max_files: int = _DEFAULT_FILES,
) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > max_files:
            raise PathUnsafe(f"archive has {len(infos)} files; cap is {max_files}")
        names = check_manifest_paths([info.filename for info in infos])
        total = 0
        for info, name in zip(infos, names, strict=True):
            if _zip_is_link(info):
                raise PathUnsafe(f"archive entry {info.filename!r} is a link")
            size = int(info.file_size or 0)
            if size > max_file_bytes:
                raise PathUnsafe(f"archive file {name!r} is {size} bytes; cap is {max_file_bytes}")
            total += size
            if total > max_bundle_bytes:
                raise PathUnsafe(f"archive is larger than {max_bundle_bytes} bytes")
            payload = archive.read(info)
            if len(payload) > max_file_bytes:
                raise PathUnsafe(f"archive file {name!r} is larger than {max_file_bytes} bytes")
            executable = bool(info.external_attr >> 16 & 0o111)
            _write_file(dest, name, payload, executable=executable)


def _tar_name(member: tarfile.TarInfo) -> str:
    name = member.name
    if name.startswith("./"):
        name = name[2:]
    return name


def _common_leading_dir(names: list[str]) -> str | None:
    firsts: set[str] = set()
    for name in names:
        if "/" not in name:
            return None
        firsts.add(name.split("/", 1)[0])
    if len(firsts) != 1:
        return None
    return firsts.pop() + "/"


def _zip_is_link(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat_is_link(mode)


def stat_is_link(mode: int) -> bool:
    return (mode & 0o170000) == 0o120000


def _copy_files(
    files: list[tuple[str, Path]],
    dest: Path,
    *,
    max_file_bytes: int,
    max_bundle_bytes: int,
    max_files: int,
) -> None:
    if len(files) > max_files:
        raise PathUnsafe(f"tree has {len(files)} files; cap is {max_files}")
    total = 0
    for rel, src in files:
        size = src.stat().st_size
        if size > max_file_bytes:
            raise PathUnsafe(f"file {rel!r} is {size} bytes; cap is {max_file_bytes}")
        total += size
        if total > max_bundle_bytes:
            raise PathUnsafe(f"tree is larger than {max_bundle_bytes} bytes")
        payload = src.read_bytes()
        if len(payload) > max_file_bytes:
            raise PathUnsafe(f"file {rel!r} is larger than {max_file_bytes} bytes")
        executable = (src.stat().st_mode & 0o111) != 0
        _write_file(dest, rel, payload, executable=executable)


def _write_file(dest: Path, rel: str, payload: bytes, *, executable: bool) -> None:
    target = resolve_under(dest, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    mode = 0o755 if executable else 0o644
    os.chmod(target, mode)


def strip_github_tarball_prefix(rel: str) -> str:
    """Drop a single wrapping directory when *rel* has one."""
    path = normalised_path(rel) if rel else ""
    prefix = _common_leading_dir([path])
    if not prefix:
        return path
    return path[len(prefix) :]


CodecFn = Callable[..., None]
