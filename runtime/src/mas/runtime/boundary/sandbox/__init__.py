#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Sandbox around envelope execute — the body of ALLOW, not a new σ.

Governance ALLOW is a verdict. Adapters wrap ``execute_engine_tool``.
The kernel owns the protocol and the no-op. Workdir / bubblewrap /
landlock plugins register as ``type: execute_sandbox``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar

T = TypeVar("T")


class ExecuteSandbox(Protocol):
    """Run a tool body after authorize. Must not skip the envelope."""

    name: str
    # True only for a sandbox that stops a body from writing outside its place (by an absolute path, or by climbing
    # out with ``..``). One that only sets the working directory and the environment (``workdir``) does not, and
    # must not say it does. A plugin written before this attribute existed has none: read it with
    # ``getattr(sandbox, "confines_writes", False)``.
    confines_writes: bool

    def run(self, fn: Callable[[], T], *, tool_name: str = "") -> T: ...

    async def arun(self, fn: Callable[[], Any], *, tool_name: str = "") -> Any: ...


class PassthroughSandbox:
    """No isolation. Default when the spec omits a sandbox plugin."""

    name = "none"
    confines_writes = False

    def run(self, fn: Callable[[], T], *, tool_name: str = "") -> T:
        return fn()

    async def arun(self, fn: Callable[[], Any], *, tool_name: str = "") -> Any:
        return await fn()


def sandbox_from_name(name: str, *, root: str | Path | None = None) -> ExecuteSandbox:
    """Resolve ``none`` locally; every other name is a library plugin."""
    key = (name or "none").strip().lower()
    if key in {"none", "passthrough", ""}:
        return PassthroughSandbox()
    from mas.runtime.registry import get_registry

    variant = get_registry().resolve_by_type("execute_sandbox", key)
    if variant is None:
        raise KeyError(f"unknown execute sandbox {name!r}")
    plugin_cls = variant.load_class()
    if root is None:
        return plugin_cls()
    return plugin_cls(root)


_SPEC_KEYS = frozenset({"plugin", "root"})


def parse_sandbox_spec(raw: Any) -> tuple[str, str | None] | None:
    """Check the ``execute_sandbox`` key of an agent spec and return ``(plugin name, root)``; ``None`` if unset.

    The key is a plugin name (``workdir``) or ``{plugin: workdir, root: ./sandbox}``. Anything else is an error:
    a sandbox the author asked for must not silently not apply.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        name, root = raw, None
    elif isinstance(raw, dict):
        unknown = sorted(set(raw) - _SPEC_KEYS)
        if unknown:
            raise ValueError(f"spec.execute_sandbox: unknown key(s) {unknown}; allowed: {sorted(_SPEC_KEYS)}")
        name, root = raw.get("plugin"), raw.get("root")
        if root is not None and (not isinstance(root, str) or not root.strip()):
            raise ValueError(f"spec.execute_sandbox.root must be a non-empty string, got {root!r}")
    else:
        raise ValueError(f"spec.execute_sandbox must be a plugin name or a {{plugin, root}} mapping, got {raw!r}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"spec.execute_sandbox needs a plugin name, got {name!r}")
    return name.strip(), root


def sandbox_from_spec(raw: Any, *, base_dir: str | Path | None = None) -> ExecuteSandbox | None:
    """The sandbox an agent spec selects with ``execute_sandbox``, or ``None`` (no key: nothing changes).

    ``root`` defaults to ``sandbox`` under *base_dir* (the current directory when not given); a relative ``root``
    is taken from *base_dir* too, and ``~`` is the home directory. A caller that wants the same root from any
    working directory passes *base_dir*. ``none`` selects no isolation, like leaving the key out.
    """
    parsed = parse_sandbox_spec(raw)
    if parsed is None:
        return None
    name, root = parsed
    name = name.lower()  # one spelling for the check below, the registry lookup and the error message
    if name in {"none", "passthrough"}:
        return PassthroughSandbox()
    base = Path(base_dir).expanduser() if base_dir is not None else Path.cwd()
    path = (base / Path(root or "sandbox").expanduser()).resolve()  # an absolute root replaces *base*
    try:
        return sandbox_from_name(name, root=path)
    except KeyError:
        from mas.runtime.registry import get_registry

        known = sorted(
            e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e.get("category") == "execute_sandbox"
        )
        raise ValueError(f"spec.execute_sandbox: unknown plugin {name!r}; installed: {known or 'none'}") from None
