#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Sandbox policy files: read a policy written in someone else's format as what a sandbox here can enforce.

A ``kind: Sandbox`` infra row points at a policy file and names its ``type``; the plugin of that type reads the file:

* ``native``: this lab's own small file (``timeout_s``, ``max_memory_bytes``, ``deny_network``, ``deny_signals``,
  ``deny_read``);
* ``srt``: the settings file of Anthropic's sandbox-runtime (``network`` and ``filesystem``);
* ``oci``: the ``config.json`` of an OCI runtime bundle (``linux``, ``process``, ``root``).

A format says more than ``confined`` can enforce (a domain allow-list, extra writable folders, a syscall filter). That
is never dropped: it comes back in ``SandboxPolicy.unsupported`` and the sandbox row is refused. A value of the wrong
type, or a document that is not a mapping, is a ``ValueError`` that names the file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.runtime.contracts.sandbox import SandboxPolicy
from mas.runtime.spec.yaml_errors import safe_yaml_load


def _read(path: Path, label: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FileNotFoundError(f"{label} policy file not found: {path}") from None
    try:
        doc = safe_yaml_load(text)  # JSON is YAML
    except Exception as exc:
        raise ValueError(f"{path}: not a {label} policy file ({exc})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: a {label} policy file is a mapping, got {type(doc).__name__}")
    return doc


def _strings(value: Any, where: str, path: Path) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(p, str) and p.strip() for p in value):
        raise ValueError(f"{path}: {where} must be a list of non-empty strings, got {value!r}")
    return tuple(value)


def _bool(value: Any, where: str, path: Path) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f"{path}: {where} must be true or false, got {value!r}")
    return value


def _positive(value: Any, where: str, path: Path, *, integer: bool = False) -> float | int | None:
    if value is None:
        return None
    ok = isinstance(value, int) if integer else isinstance(value, (int, float))
    if not ok or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{path}: {where} must be a positive {'integer' if integer else 'number'}, got {value!r}")
    return value


class NativePolicy:
    """The lab's own policy file: exactly the options ``confined`` takes."""

    name = "native"
    _KEYS = frozenset({"timeout_s", "max_memory_bytes", "deny_network", "deny_signals", "deny_read"})

    def load(self, path: Path) -> SandboxPolicy:
        doc = _read(Path(path), "native")
        unknown = sorted(set(doc) - self._KEYS)
        if unknown:
            raise ValueError(f"{path}: unknown key(s) {unknown}; a native policy takes {sorted(self._KEYS)}")
        timeout = _positive(doc.get("timeout_s"), "timeout_s", path)
        return SandboxPolicy(
            deny_network=_bool(doc.get("deny_network"), "deny_network", path),
            deny_signals=_bool(doc.get("deny_signals"), "deny_signals", path),
            deny_read=_strings(doc.get("deny_read"), "deny_read", path),
            timeout_s=None if timeout is None else float(timeout),
            max_memory_bytes=_positive(doc.get("max_memory_bytes"), "max_memory_bytes", path, integer=True),
        )


class SrtPolicy:
    """The settings file of Anthropic's sandbox-runtime (``srt --settings FILE``).

    ``filesystem.denyRead`` is ``deny_read``. An empty or missing ``network.allowedDomains`` means no network in srt,
    so it is ``deny_network``; a list of domains is a filter that ``confined`` cannot do. ``filesystem.allowWrite``
    beyond the sandbox's own root, ``denyWrite`` and ``allowRead`` are refused, as are the other settings srt has
    (``ignoreViolations``, the weaker-sandbox switches, ``allowAppleEvents``...) when they are turned on.
    """

    name = "srt"
    _OWN_ROOT = {".", "./"}

    def load(self, path: Path) -> SandboxPolicy:
        doc = _read(Path(path), "srt")
        network = doc.get("network") or {}
        filesystem = doc.get("filesystem") or {}
        for label, part in (("network", network), ("filesystem", filesystem)):
            if not isinstance(part, dict):
                raise ValueError(f"{path}: {label} must be a mapping, got {part!r}")
        unsupported: list[str] = []
        allowed = _strings(network.get("allowedDomains"), "network.allowedDomains", path)
        if allowed:
            unsupported.append(
                f"network.allowedDomains {list(allowed)} "
                "(a sandbox here refuses the whole network, it cannot filter by domain)"
            )
        for key in ("allowUnixSockets", "allowAllUnixSockets", "allowLocalBinding"):
            if network.get(key):
                unsupported.append(f"network.{key}")
        raw_denied = filesystem.get("denyRead")
        if raw_denied is not None and not isinstance(raw_denied, list):
            raise ValueError(f"{path}: filesystem.denyRead must be a list, got {raw_denied!r}")
        denied = []
        for entry in raw_denied or []:
            item = entry.get("path") if isinstance(entry, dict) else entry
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{path}: filesystem.denyRead holds a path or {{path, literal}}, got {entry!r}")
            denied.append(item)
        extra_write = [
            p for p in _strings(filesystem.get("allowWrite"), "filesystem.allowWrite", path) if p not in self._OWN_ROOT
        ]
        if extra_write:
            unsupported.append(f"filesystem.allowWrite {extra_write} (a sandbox here writes in its own root only)")
        for key in ("denyWrite", "allowRead"):
            if filesystem.get(key):
                unsupported.append(f"filesystem.{key}")
        for key, value in doc.items():
            if key not in {"network", "filesystem"} and value:
                unsupported.append(key)
        return SandboxPolicy(deny_network=not allowed, deny_read=tuple(denied), unsupported=tuple(unsupported))


class OciPolicy:
    """The ``config.json`` of an OCI runtime bundle, read for what a process sandbox can enforce.

    A ``linux.namespaces`` entry of ``type: network`` without a ``path`` is a network of its own with nothing in it:
    ``deny_network``. ``linux.resources.memory.limit`` and an ``RLIMIT_AS`` ``soft`` limit are ``max_memory_bytes`` (the
    smaller one). ``linux.maskedPaths`` are ``deny_read``. Container settings no process sandbox here keeps (a
    seccomp profile, mounts, read-only paths, a read-only root, capabilities, other limits and namespaces) are
    refused when set, not ignored. Fields that only describe the container (``ociVersion``, ``hostname``,
    ``process.args``, ``process.env``, ``root.path``) are not policy and are left alone.
    """

    name = "oci"

    def load(self, path: Path) -> SandboxPolicy:
        doc = _read(Path(path), "oci")
        linux = doc.get("linux") or {}
        process = doc.get("process") or {}
        root = doc.get("root") or {}
        for label, part in (("linux", linux), ("process", process), ("root", root)):
            if not isinstance(part, dict):
                raise ValueError(f"{path}: {label} must be a mapping, got {part!r}")
        unsupported: list[str] = []
        deny_network = False
        for ns in linux.get("namespaces") or []:
            if not isinstance(ns, dict) or not isinstance(ns.get("type"), str):
                raise ValueError(f"{path}: linux.namespaces holds {{type, path}} entries, got {ns!r}")
            if ns["type"] == "network" and not ns.get("path"):
                deny_network = True
            else:
                unsupported.append(
                    f"linux.namespaces {ns['type']}" + (" (joining an existing one)" if ns.get("path") else "")
                )
        limits: list[int] = []
        resources = linux.get("resources") or {}
        if not isinstance(resources, dict) or not isinstance(resources.get("memory") or {}, dict):
            raise ValueError(f"{path}: linux.resources must be a mapping, with memory a mapping")
        memory = (resources.get("memory") or {}).get("limit")
        if memory is not None:
            if not isinstance(memory, int) or isinstance(memory, bool):
                raise ValueError(f"{path}: linux.resources.memory.limit must be an integer, got {memory!r}")
            if memory > 0:  # -1 is unlimited
                limits.append(memory)
        for key, value in resources.items():
            if key != "memory" and value:
                unsupported.append(f"linux.resources.{key}")
        if not isinstance(linux.get("namespaces") or [], list) or not isinstance(process.get("rlimits") or [], list):
            raise ValueError(f"{path}: linux.namespaces and process.rlimits are lists")
        for rl in process.get("rlimits") or []:
            if not isinstance(rl, dict) or not isinstance(rl.get("type"), str):
                raise ValueError(f"{path}: process.rlimits holds {{type, soft, hard}} entries, got {rl!r}")
            if rl["type"] == "RLIMIT_AS" and isinstance(rl.get("soft"), int) and not isinstance(rl["soft"], bool):
                limits.append(rl["soft"])
            else:
                unsupported.append(f"process.rlimits {rl['type']}")
        masked = _strings(linux.get("maskedPaths"), "linux.maskedPaths", path)
        for key in ("seccomp", "readonlyPaths", "devices", "sysctl", "apparmorProfile", "selinuxMountLabel"):
            if linux.get(key):
                unsupported.append(f"linux.{key}")
        for key in ("noNewPrivileges", "capabilities", "apparmorProfile", "selinuxLabel"):
            if process.get(key):
                unsupported.append(f"process.{key}")
        if root.get("readonly"):
            unsupported.append("root.readonly (the sandbox must write in its own root)")
        if doc.get("mounts"):
            unsupported.append("mounts")
        return SandboxPolicy(
            deny_network=deny_network,
            deny_read=masked,
            max_memory_bytes=min(limits) if limits else None,
            unsupported=tuple(unsupported),
        )
