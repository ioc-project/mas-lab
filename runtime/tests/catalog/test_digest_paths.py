#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest
from mas.runtime.catalog.digest import bundle_digest, parse_digest, sha256_bytes
from mas.runtime.catalog.errors import PathUnsafe
from mas.runtime.catalog.extract import extract_zip
from mas.runtime.catalog.paths import normalised_path, resolve_under
from mas.runtime.catalog.types import FileEntry


def test_bundle_digest_is_order_independent() -> None:
    a = (
        FileEntry("b.txt", 1, sha256_bytes(b"x"), False),
        FileEntry("a.txt", 1, sha256_bytes(b"y"), False),
    )
    b = tuple(reversed(a))
    assert bundle_digest(a) == bundle_digest(b)


def test_parse_digest_requires_64_hex() -> None:
    with pytest.raises(ValueError, match="64 hex"):
        parse_digest("sha256:abcd")
    assert parse_digest("AB" * 32) == "sha256:" + "ab" * 32


@pytest.mark.parametrize(
    "raw",
    ["../x", "/etc/passwd", "C:foo", "a\\b", "a\x00b", " a", ""],
)
def test_unsafe_paths_are_refused(raw: str) -> None:
    with pytest.raises(PathUnsafe):
        normalised_path(raw)


def test_resolve_under_stays_inside(tmp_path: Path) -> None:
    dest = tmp_path / "tree"
    dest.mkdir()
    assert resolve_under(dest, "ok/file.txt").is_relative_to(dest.resolve())
    with pytest.raises(PathUnsafe):
        resolve_under(dest, "../escape")


def test_case_fold_collision_is_refused() -> None:
    from mas.runtime.catalog.paths import check_manifest_paths

    with pytest.raises(PathUnsafe, match="collide"):
        check_manifest_paths(["Readme.md", "readme.md"])


def test_symlink_in_tree_is_refused(tmp_path: Path) -> None:
    from mas.runtime.catalog.paths import iter_tree_files

    root = tmp_path / "tree"
    root.mkdir()
    (root / "ok.txt").write_text("x", encoding="utf-8")
    (root / "link").symlink_to(root / "ok.txt")
    with pytest.raises(PathUnsafe, match="symlink"):
        list(iter_tree_files(root))


def test_file_size_cap_on_extract(tmp_path: Path) -> None:
    from mas.runtime.catalog.extract import extract_tree

    src = tmp_path / "src"
    src.mkdir()
    (src / "big.txt").write_bytes(b"x" * 50)
    dest = tmp_path / "dest"
    with pytest.raises(PathUnsafe, match="bytes"):
        extract_tree(src, dest, max_file_bytes=10, max_bundle_bytes=100, max_files=10)


def test_tar_gz_strips_a_shared_leading_directory(tmp_path: Path) -> None:
    import io
    import tarfile

    from mas.runtime.catalog.extract import extract_tar_gz

    payload = b"---\nname: pdf\n---\n"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        info = tarfile.TarInfo("acme-skills-abc123/SKILL.md")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    dest = tmp_path / "out"
    extract_tar_gz(buf.getvalue(), dest)
    assert (dest / "SKILL.md").read_bytes() == payload
    assert not (dest / "acme-skills-abc123").exists()


def test_zip_traversal_is_refused(tmp_path: Path) -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("../escape.txt", "no")
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(PathUnsafe):
        extract_zip(buf.getvalue(), dest)
