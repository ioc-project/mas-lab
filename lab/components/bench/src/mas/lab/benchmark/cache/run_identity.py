#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a run executes, for its run hash: the compiled manifest and the skills and plugins it names.

The run hash (:func:`~mas.lab.benchmark.cache.trace_store.compute_run_hash`) covers these, so a changed
overlay field, a plugin's code or a skill's text runs again instead of replaying an old entry.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import logging
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAX_NAME = 200  # longer strings (a role text, a prompt) never name a plugin


def compiled_manifest(
    manifest: Path,
    overlay_refs: Sequence[Any] = (),
    *,
    overlays_dir: Path | None = None,
    overlay_base_dir: Path | None = None,
    overrides: Sequence[str] = (),
) -> dict[str, Any] | None:
    """The compiled Agent or MAS (with each compiled agent), as ``mas-ctl compile`` gives it.

    ``overrides`` are the run's ``.mas`` / ``.agent`` overrides (``.infra`` ones are in the infra identity).
    ``None`` when the file does not compile as an Agent or a MAS: the run hash then keeps the loaded config only.
    """
    from mas.ctl.compile import CompileError, compile_manifest
    from mas.ctl.paths import resolve_overlay_ref_entries
    from mas.ctl.session.flavour_control import control_files_from_paths, is_control_document
    from mas.ctl.session.flavour_control.refs import read_mapping
    from mas.runtime.spec.path_parser import parse_override

    manifest = Path(manifest)
    try:
        overlay_paths = list(
            resolve_overlay_ref_entries(
                list(overlay_refs),
                manifest_dir=manifest.parent,
                overlays_dir=overlays_dir,
                base_dir=overlay_base_dir,
            )
        )
        logic = tuple(o for o in overrides if parse_override(o).path.root != "infra")
        controls = control_files_from_paths(overlay_paths)
        overlay_paths = [
            path for path in overlay_paths if not is_control_document(read_mapping(path, what="overlay file"))
        ]
        compiled = compile_manifest(manifest, overlay_paths, overrides=logic, validate=False, control_rows=controls)
    except (CompileError, LookupError, OSError, ValueError) as exc:
        logger.warning("run hash: %s does not compile (%s); hashing the loaded config only", manifest, exc)
        return None
    if compiled.agent is not None:
        return {"agent": compiled.agent}
    if compiled.mas is not None:
        return {"mas": compiled.mas, "agents": compiled.agents}
    return None


def _agent_docs(compiled: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The compiled agent documents of ``compiled`` by id: the one agent, or each agent of a MAS."""
    if not compiled:
        return {}
    if isinstance(compiled.get("agent"), dict):
        return {"agent": compiled["agent"]}
    return {str(aid): doc for aid, doc in (compiled.get("agents") or {}).items() if isinstance(doc, dict)}


def model_data_of(compiled: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The ``model_data`` records of a compiled manifest, as ``{agent: {model row id: record}}``.

    What a run decided its cache markers on (written by ``mas-ctl compile``). A run records it in its ``run.json``."""
    from mas.ctl.run_record import model_data_of_agents

    return model_data_of_agents({aid: doc.get("spec") or {} for aid, doc in _agent_docs(compiled).items()})


def without_model_data(compiled: dict[str, Any] | None) -> dict[str, Any] | None:
    """``compiled`` with the ``model_data`` records left out: they decide cost and latency, never an answer, so a
    refreshed data file must not change the run hash (it would drop every cached trace)."""
    if not compiled:
        return compiled
    out = copy.deepcopy(compiled)
    for doc in _agent_docs(out).values():
        for row in (doc.get("spec") or {}).get("models") or []:
            if isinstance(row, dict):
                row.pop("model_data", None)
    return out


def agent_dirs(manifest: Path, compiled: dict[str, Any] | None) -> list[Path]:
    """The folders the agents of a compiled manifest are read from (where their skills are looked up)."""
    from mas.runtime.spec.source import resolve_yaml_path

    manifest = Path(manifest)
    dirs = [manifest.parent]
    spec = ((compiled or {}).get("mas") or {}).get("spec") or {}
    for entry in (spec.get("agency") or {}).get("agents") or []:
        ref = entry.get("ref") if isinstance(entry, dict) else None
        if isinstance(ref, str) and ref.strip():
            try:
                dirs.append(resolve_yaml_path(ref.strip(), manifest.parent).parent)
            except (FileNotFoundError, ValueError):
                continue
    return list(dict.fromkeys(d.resolve() for d in dirs))


def code_identity(sources: Iterable[Any], *, skill_dirs: Sequence[Path] = ()) -> dict[str, Any]:
    """The identity of every plugin and skill the documents name.

    A plugin with a version contributes ``urn@version``; one without, the digest of its module (its package,
    when the module is a package). A skill whose ``SKILL.md`` declares a ``version`` contributes
    ``name@version``; one without, the digest of its folder. A name that resolves to nothing contributes nothing.
    """
    names = sorted(set(_strings(list(sources))))
    plugins: dict[str, str] = {}
    try:
        from mas.runtime.registry import get_registry

        registry = get_registry()
    except Exception:  # no registry: plugins stay out of the key, as before
        logger.debug("run hash: plugin registry unavailable", exc_info=True)
        registry = None
    if registry is not None:
        for name in names:
            bare, _, tag = name.partition("@")
            for entry in registry.entries_named(bare):
                variant = entry.default
                if variant is None:
                    continue
                version = tag or variant.version
                plugins[entry.urn] = f"{entry.urn}@{version}" if version else _module_digest(variant.module)
    skills: dict[str, str] = {}
    for name in _skill_refs(list(sources)):
        found = _skill_folder(name, skill_dirs)
        if found is not None:
            skills[name] = _skill_identity(found)
    return {"plugins": plugins, "skills": skills}


def file_digest(path: Any) -> str:
    """SHA-256 of a file's bytes, or ``""`` when *path* is not a file (a checkpoint a run loads)."""
    try:
        p = Path(str(path))
        return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
    except (OSError, ValueError):
        return ""


def _strings(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        text = node.strip()
        if text and len(text) <= _MAX_NAME and not any(c.isspace() for c in text):
            yield text
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _strings(value)


def _skill_refs(node: Any) -> Iterable[str]:
    """Each entry of every ``skills`` list in the documents."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "skills" and isinstance(value, list):
                for item in value:
                    ref = item if isinstance(item, str) else (item.get("ref") or item.get("name") or "")
                    if isinstance(ref, str) and ref.strip():
                        yield ref.strip()
            else:
                yield from _skill_refs(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _skill_refs(value)


def _skill_folder(ref: str, roots: Sequence[Path]) -> Path | None:
    """The folder of skill *ref*: ``<root>/<name>`` or ``<root>/skills/<name>`` holding ``SKILL.md``."""
    if ":" in ref:
        try:
            from mas.runtime.package_refs import resolve_path_ref

            path = resolve_path_ref(ref, roots[0] if roots else Path("."))
            return path if path.is_dir() else (path.parent if path.is_file() else None)
        except Exception:
            return None
    leaf = ref.strip("/").removeprefix("skills/")
    for name in dict.fromkeys([leaf, leaf.replace("_", "-"), leaf.replace("-", "_")]):
        for root in roots:
            for base in (root, root / "skills", root / ".agents" / "skills"):
                if (base / name / "SKILL.md").is_file():
                    return base / name
    return None


def _skill_identity(folder: Path) -> str:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    text = (folder / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    if text.startswith("---"):
        head = text.split("---", 2)[1] if text.count("---") >= 2 else ""
        try:
            meta = safe_yaml_load(head) or {}
        except Exception:
            meta = {}
        if isinstance(meta, dict):
            version = meta.get("version") or (meta.get("metadata") or {}).get("version")
            if version:
                return f"{meta.get('name') or folder.name}@{version}"
    return _tree_digest(folder)


def _module_digest(module: str) -> str:
    """Digest of a plugin's module file, or of every ``.py`` file of its package."""
    try:
        spec = importlib.util.find_spec(module)
    except (ImportError, ValueError):
        return ""
    origin = Path(spec.origin) if spec is not None and spec.origin else None
    if origin is None or not origin.is_file():
        return ""
    if origin.name == "__init__.py":
        return _tree_digest(origin.parent, pattern="*.py")
    return hashlib.sha256(origin.read_bytes()).hexdigest()


def _tree_digest(folder: Path, *, pattern: str = "*") -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob(pattern) if p.is_file() and "__pycache__" not in p.parts):
        digest.update(str(path.relative_to(folder)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()
