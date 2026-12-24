#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Version selectors. Plugins call this; they do not reimplement ranges."""

from __future__ import annotations

import re
from dataclasses import dataclass

_SHA256 = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
_NUMERIC = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")


@dataclass(frozen=True)
class Version:
    """A SemVer-ish label. Identity of a bundle is still the digest."""

    major: int
    minor: int = 0
    patch: int = 0
    prerelease: str = ""
    original: str = ""

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    def __str__(self) -> str:
        return self.original or f"{self.major}.{self.minor}.{self.patch}"

    def _key(self) -> tuple[int, int, int, int, str]:
        # A release (no prerelease) sorts after any prerelease of the same numbers.
        return (self.major, self.minor, self.patch, 1 if not self.prerelease else 0, self.prerelease)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() < other._key()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() <= other._key()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() > other._key()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() >= other._key()


def parse_version(text: str) -> Version | None:
    raw = str(text or "").strip()
    match = _NUMERIC.fullmatch(raw)
    if not match:
        return None
    major, minor, patch, pre, _build = match.groups()
    return Version(int(major), int(minor or 0), int(patch or 0), pre or "", raw)


@dataclass(frozen=True)
class Selector:
    """One of latest, exact, range, tag, or an immutable digest."""

    kind: str  # latest | exact | caret | tilde | tag | digest
    value: str = ""
    include_prerelease: bool = False

    @classmethod
    def latest(cls, *, include_prerelease: bool = False) -> Selector:
        return cls("latest", "latest", include_prerelease)

    @classmethod
    def parse(cls, text: str) -> Selector:
        raw = str(text or "").strip()
        if not raw:
            raise ValueError("selector is empty; write latest, a version, a range, a tag, or sha256:<hex>")
        if raw == "latest":
            return cls.latest()
        if raw == "latest-prerelease":
            return cls.latest(include_prerelease=True)
        digest = _SHA256.fullmatch(raw)
        if digest:
            return cls("digest", f"sha256:{digest.group(1).lower()}")
        if raw.startswith("^"):
            if parse_version(raw[1:]) is None:
                raise ValueError(f"selector {raw!r} is not a version range; write ^1.2")
            return cls("caret", raw[1:])
        if raw.startswith("~"):
            if parse_version(raw[1:]) is None:
                raise ValueError(f"selector {raw!r} is not a version range; write ~1.2")
            return cls("tilde", raw[1:])
        if parse_version(raw) is not None:
            return cls("exact", raw)
        if raw.startswith("@") or "/" in raw or " " in raw:
            raise ValueError(f"selector {raw!r} is not a version, range, tag, or sha256:<hex>")
        return cls("tag", raw)

    def __str__(self) -> str:
        if self.kind == "caret":
            return f"^{self.value}"
        if self.kind == "tilde":
            return f"~{self.value}"
        if self.kind == "latest" and self.include_prerelease:
            return "latest-prerelease"
        return self.value or self.kind


def pick_version(versions: tuple[str, ...] | list[str], selector: Selector) -> str | None:
    """The version string *selector* picks, or None when nothing matches."""
    labels = [str(item) for item in versions if str(item).strip()]
    if selector.kind == "digest":
        return None
    if selector.kind == "tag":
        return selector.value if selector.value in labels else None
    if selector.kind == "exact":
        return selector.value if selector.value in labels else None
    parsed = [(label, parse_version(label)) for label in labels]
    semver = [(label, ver) for label, ver in parsed if ver is not None]
    if selector.kind == "latest":
        return _latest(semver, labels, include_prerelease=selector.include_prerelease)
    floor = parse_version(selector.value)
    if floor is None:
        return None
    if selector.kind == "caret":
        ceiling = Version(floor.major + 1, 0, 0)
    elif selector.kind == "tilde":
        ceiling = Version(floor.major, floor.minor + 1, 0)
    else:
        return None
    matched = [(label, ver) for label, ver in semver if not ver.is_prerelease and floor <= ver < ceiling]
    if not matched:
        return None
    matched.sort(key=lambda item: item[1])
    return matched[-1][0]


def _latest(
    semver: list[tuple[str, Version]],
    labels: list[str],
    *,
    include_prerelease: bool,
) -> str | None:
    usable = [(label, ver) for label, ver in semver if include_prerelease or not ver.is_prerelease]
    if not usable and semver and not include_prerelease:
        usable = semver
    if usable:
        usable.sort(key=lambda item: item[1])
        return usable[-1][0]
    return labels[-1] if labels else None
