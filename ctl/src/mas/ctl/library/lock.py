#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Workspace ``mas.lock.yaml``. Atomic write. No secrets."""

from __future__ import annotations

import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml
from mas.runtime.catalog.digest import parse_digest
from mas.runtime.spec.yaml_errors import safe_yaml_load

LOCK_NAME = "mas.lock.yaml"


@dataclass(frozen=True)
class LockEntry:
    source: str
    kind: str
    name: str
    selector: str
    version: str
    digest: str
    fetched_at: str = ""

    def key(self) -> tuple[str, str, str, str]:
        return (self.source, self.kind, self.name, self.selector)


@dataclass
class ArtifactLock:
    artifacts: list[LockEntry]

    def find(self, source: str, kind: str, name: str, selector: str) -> LockEntry | None:
        for item in self.artifacts:
            if (item.source, item.kind, item.name, item.selector) == (source, kind, name, selector):
                return item
        return None

    def upsert(self, entry: LockEntry) -> None:
        parse_digest(entry.digest)
        rest = [item for item in self.artifacts if item.key() != entry.key()]
        rest.append(entry)
        rest.sort(key=lambda item: item.key())
        self.artifacts = rest

    def digests(self) -> tuple[str, ...]:
        return tuple(item.digest for item in self.artifacts)


def lock_path(workspace: Path) -> Path:
    return Path(workspace) / LOCK_NAME


def read_lock(path: Path) -> ArtifactLock:
    if not path.is_file():
        return ArtifactLock(artifacts=[])
    data = safe_yaml_load(path.read_text(encoding="utf-8"), source=str(path)) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: lock file is not a mapping")
    rows = data.get("artifacts") or []
    artifacts: list[LockEntry] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        artifacts.append(
            LockEntry(
                source=str(row.get("source") or ""),
                kind=str(row.get("kind") or "skill"),
                name=str(row.get("name") or ""),
                selector=str(row.get("selector") or "latest"),
                version=str(row.get("version") or ""),
                digest=parse_digest(str(row.get("digest") or "")),
                fetched_at=str(row.get("fetched_at") or ""),
            )
        )
    return ArtifactLock(artifacts=artifacts)


def write_lock(path: Path, lock: ArtifactLock) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document: dict[str, Any] = {
        "apiVersion": "mas/v1",
        "kind": "ArtifactLock",
        "artifacts": [asdict(item) for item in lock.artifacts],
    }
    payload = yaml.safe_dump(document, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".lock-", suffix=".yaml", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
