#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from library_ioa.plugins.http_index.server import serve_directory, server_url
from mas.ctl.library.lock import ArtifactLock, LockEntry, write_lock
from mas.ctl.library.pull import materialise_refs, pull_entry, resolve_entry
from mas.ctl.library.store import ArtifactStore
from mas.library.skills.plugins.sk_catalog import attach_skill_catalog_plugin
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, RefreshPolicy, TrustPolicy
from mas.runtime.contracts.session_handles import SessionHandles


def _skill(root: Path, name: str) -> None:
    folder = root / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: a skill\n---\n# {name}\n",
        encoding="utf-8",
    )


def test_http_index_skill_attaches_after_ctl_pull(tmp_path: Path) -> None:
    skills = tmp_path / "hosted"
    skills.mkdir()
    _skill(skills, "pdf-tools")
    server = serve_directory(skills, port=0)
    try:
        url = server_url(server)
        config = LibraryConfig(
            id="team",
            protocol="http-index",
            url=url,
            kinds=("skill",),
            trust=TrustPolicy(local=True, require_digest=False, allow_scripts=False),
        )
        pulled = materialise_refs(
            ["@team/pdf-tools"],
            [config],
            cache_dir=tmp_path / "cache",
            workspace=tmp_path,
        )
        plugin = attach_skill_catalog_plugin(
            type("Ctx", (), {"handles": SessionHandles()})(),
            {"spec": {"skills": ["@team/pdf-tools"]}},
            tmp_path,
            pulled=pulled,
        )
        assert plugin is not None
        assert plugin.registry.get("pdf-tools") is not None
        assert plugin.registry.get("pdf-tools").source_scope == "remote"
    finally:
        server.shutdown()


def test_locked_skill_runs_offline_from_cache(tmp_path: Path) -> None:
    skills = tmp_path / "hosted"
    skills.mkdir()
    _skill(skills, "pdf-tools")
    server = serve_directory(skills, port=0)
    cache = tmp_path / "cache" / "artifacts"
    try:
        url = server_url(server)
        config = LibraryConfig(
            id="team",
            protocol="http-index",
            url=url,
            kinds=("skill",),
            trust=TrustPolicy(local=True, require_digest=False, allow_scripts=False),
        )
        resolved = resolve_entry(config, "skill", "pdf-tools", Selector.parse("latest"))
        store = ArtifactStore(cache, max_bytes=config.cache_max_bytes)
        pull_entry(config, resolved, store)
        write_lock(
            tmp_path / "mas.lock.yaml",
            ArtifactLock(
                artifacts=[
                    LockEntry("team", "skill", "pdf-tools", "latest", resolved.version, resolved.digest),
                ]
            ),
        )
    finally:
        server.shutdown()
    dead = LibraryConfig(
        id="team",
        protocol="http-index",
        url="http://127.0.0.1:1/",
        kinds=("skill",),
        trust=TrustPolicy(local=True, require_digest=False, allow_scripts=False),
        refresh=RefreshPolicy(mode="never"),
    )
    pulled = materialise_refs(
        ["@team/pdf-tools"],
        [dead],
        cache_dir=tmp_path / "cache",
        workspace=tmp_path,
    )
    plugin = attach_skill_catalog_plugin(
        type("Ctx", (), {"handles": SessionHandles()})(),
        {"spec": {"skills": ["@team/pdf-tools"]}},
        tmp_path,
        pulled=pulled,
    )
    assert plugin is not None
    assert plugin.registry.get("pdf-tools") is not None
