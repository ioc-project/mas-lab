#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Sandbox around envelope execute — the body of ALLOW, not a new σ.

Governance ALLOW is a verdict. Adapters wrap ``execute_engine_tool``.
The kernel owns the protocol and the no-op. Workdir / bubblewrap /
landlock plugins register as ``type: execute_sandbox``.

Which sandbox a deployment uses is infrastructure, not agent logic: a ``kind: Sandbox`` infra row names the plugin, the
root and, if the deployment has one, a policy file with its format (``type: sandbox_policy`` plugins), and a Flavour's
``bind.sandbox`` links agents to it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

from mas.runtime.spec.schema_bindings_generated import SANDBOX_POLICY_KEYS, SANDBOX_ROW_KEYS

T = TypeVar("T")


class ExecuteSandbox(Protocol):
    """Run a tool body after authorize. Must not skip the envelope."""

    name: str
    # True only for a sandbox that stops a body from writing outside its place (by an absolute path, or by climbing
    # out with ``..``). One that only sets the working directory and the environment (``workdir``) does not, and
    # must not say it does. A plugin written before this attribute existed has none: read it with
    # ``getattr(sandbox, "confines_writes", False)``.
    confines_writes: bool
    # A further promise is declared the same way and read with ``getattr(sandbox, flag, False)``: ``confines_network``,
    # ``confines_processes`` (signals to other processes) and ``confines_reads`` (with ``denied_reads``, the paths).
    # ``mas-ctl verify`` holds a sandbox to the promises it declares and to none it does not.
    # Optional attribute, True when absent: the sandbox gives the body a place of its own (a working directory it
    # keeps apart from the host's). ``False`` for a sandbox that runs the body where it stands.
    # isolates: bool

    def run(self, fn: Callable[[], T], *, tool_name: str = "") -> T: ...

    async def arun(self, fn: Callable[[], Any], *, tool_name: str = "") -> Any: ...


class PassthroughSandbox:
    """No isolation. Default when the spec omits a sandbox plugin."""

    name = "none"
    isolates = False  # the body runs where it stands
    confines_writes = False

    def run(self, fn: Callable[[], T], *, tool_name: str = "") -> T:
        return fn()

    async def arun(self, fn: Callable[[], Any], *, tool_name: str = "") -> Any:
        return await fn()


@dataclass(frozen=True)
class SandboxPolicy:
    """What a policy file asks of a sandbox, in the terms a sandbox can enforce.

    ``unsupported`` lists what the file asks for that no sandbox of this lab enforces (a domain allow-list, a syscall
    filter). It is never dropped: a sandbox row with a policy that has any is refused when it is built.
    """

    deny_network: bool = False
    deny_signals: bool = False
    deny_read: tuple[str, ...] = ()
    timeout_s: float | None = None
    max_memory_bytes: int | None = None
    unsupported: tuple[str, ...] = ()

    def options(self) -> dict[str, Any]:
        """The sandbox plugin's options this policy sets (an option left at its default is not named)."""
        out: dict[str, Any] = {}
        if self.deny_network:
            out["deny_network"] = True
        if self.deny_signals:
            out["deny_signals"] = True
        if self.deny_read:
            out["deny_read"] = list(self.deny_read)
        if self.timeout_s is not None:
            out["timeout_s"] = self.timeout_s
        if self.max_memory_bytes is not None:
            out["max_memory_bytes"] = self.max_memory_bytes
        return out


class SandboxPolicyFormat(Protocol):
    """Read a policy file of one format (``type: sandbox_policy`` plugin). Pure: the same file gives the same policy."""

    name: str

    def load(self, path: Path) -> SandboxPolicy: ...


def sandbox_from_name(
    name: str, *, root: str | Path | None = None, params: dict[str, Any] | None = None
) -> ExecuteSandbox:
    """Resolve ``none`` locally; every other name is a library plugin."""
    key = (name or "none").strip().lower()
    if key in {"none", "passthrough", ""}:
        return PassthroughSandbox()
    from mas.runtime.registry import get_registry

    variant = get_registry().resolve_by_type("execute_sandbox", key)
    if variant is None:
        raise KeyError(f"unknown execute sandbox {name!r}")
    plugin_cls = variant.load_class()
    options = dict(params or {})
    try:
        return plugin_cls(**options) if root is None else plugin_cls(root, **options)
    except TypeError as exc:
        if not options:
            raise
        raise ValueError(f"sandbox {name!r} does not take {sorted(options)} ({exc})") from None


_ROW_KEYS = SANDBOX_ROW_KEYS
_POLICY_KEYS = SANDBOX_POLICY_KEYS


def parse_sandbox_row(raw: Any, *, where: str = "sandbox") -> dict[str, Any]:
    """Check the ``spec`` of a ``kind: Sandbox`` infra row and return it as a dict.

    ``plugin`` (an ``execute_sandbox`` plugin) is required; ``root``, ``params`` (its options) and ``policy``
    (``{type, ref}``: the format of a policy file and the file) are optional. Anything else is an error: a sandbox
    the author asked for must not silently not apply.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: a sandbox row is a mapping with a plugin, got {raw!r}")
    unknown = sorted(set(raw) - _ROW_KEYS)
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {unknown}; allowed: {sorted(_ROW_KEYS)}")
    name = raw.get("plugin")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{where}: needs a plugin name, got {name!r}")
    root = raw.get("root")
    if root is not None and (not isinstance(root, str) or not root.strip()):
        raise ValueError(f"{where}.root must be a non-empty string, got {root!r}")
    if raw.get("params") is not None and not isinstance(raw["params"], dict):
        raise ValueError(f"{where}.params must be a mapping, got {raw['params']!r}")
    policy = raw.get("policy")
    if policy is not None:
        if not isinstance(policy, dict) or set(policy) != _POLICY_KEYS:
            raise ValueError(f"{where}.policy must be {{type, ref}}, got {policy!r}")
        if not all(isinstance(policy[k], str) and policy[k].strip() for k in _POLICY_KEYS):
            raise ValueError(f"{where}.policy.type and .ref must be non-empty strings, got {policy!r}")
    return dict(raw)


def load_sandbox_policy(policy: dict[str, str], *, base_dir: str | Path | None = None) -> SandboxPolicy:
    """Read the policy file a row points at with the ``sandbox_policy`` plugin of its ``type``."""
    from mas.runtime.registry import get_registry

    base = Path(base_dir).expanduser() if base_dir is not None else Path.cwd()
    variant = get_registry().resolve_by_type("sandbox_policy", policy["type"].strip().lower())
    if variant is None:
        known = sorted(
            e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e.get("category") == "sandbox_policy"
        )
        raise ValueError(f"sandbox policy: unknown type {policy['type']!r}; installed: {known or 'none'}")
    path = (base / Path(policy["ref"]).expanduser()).resolve()
    return variant.load_class()().load(path)


def sandbox_from_row(raw: Any, *, base_dir: str | Path | None = None, where: str = "sandbox") -> ExecuteSandbox:
    """The sandbox a ``kind: Sandbox`` infra row describes.

    ``root`` defaults to ``sandbox`` under *base_dir* (the current directory when not given); a relative ``root`` and
    a relative path of ``deny_read`` or of the policy file are taken from *base_dir* too, and ``~`` is the home
    directory. The options of a policy file and the row's ``params`` must not name the same option. A policy that asks
    for what the plugin cannot enforce is refused here, never ignored. ``none`` selects no isolation.
    """
    row = parse_sandbox_row(raw, where=where)
    name = row["plugin"].strip().lower()
    if name in {"none", "passthrough"}:
        if row.get("policy") or row.get("params"):
            raise ValueError(f"{where}: plugin 'none' takes no policy and no params")
        return PassthroughSandbox()
    base = Path(base_dir).expanduser() if base_dir is not None else Path.cwd()
    path = (base / Path(row.get("root") or "sandbox").expanduser()).resolve()  # an absolute root replaces *base*
    params = dict(row.get("params") or {})
    if row.get("policy"):
        policy = load_sandbox_policy(row["policy"], base_dir=base)
        if policy.unsupported:
            ref = row["policy"]
            raise ValueError(
                f"{where}: policy {ref['ref']!r} ({ref['type']}) asks for what a sandbox here cannot enforce: "
                f"{'; '.join(policy.unsupported)}"
            )
        clash = sorted(set(policy.options()) & set(params))
        if clash:
            raise ValueError(f"{where}: {clash} are set by both the policy file and params; set each in one place")
        params.update(policy.options())
    denied = params.get("deny_read")
    if isinstance(denied, (list, tuple)) and all(isinstance(p, str) and p.strip() for p in denied):
        params["deny_read"] = [str(base / Path(p).expanduser()) for p in denied]  # from the manifest, like ``root``
    try:
        return sandbox_from_name(name, root=path, params=params)
    except KeyError:
        from mas.runtime.registry import get_registry

        known = sorted(
            e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e.get("category") == "execute_sandbox"
        )
        raise ValueError(f"{where}: unknown plugin {name!r}; installed: {known or 'none'}") from None
