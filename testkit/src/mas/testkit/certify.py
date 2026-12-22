#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Certificates: what the kit found when it checked a plugin, kept so a spec can rely on it.

A certificate is one JSON file in the MAS cache, ``certificates/<kind>/<name>-<params>.json``. It says:

* **who**: ``subject`` is the kind, the name, the registry urn when it has one, the class, the package and its version
  when the class comes from an installed one, whether it is a custom plugin (given by ``module:Class`` or a file), and
  the params it was made with;
* **what was found**: the verdict of every invariant, and whether they all hold;
* **what it holds for**: ``fingerprint`` is a hash of the plugin's source folder, of the kernel code its contract
  exercises, of the kit's checks, and of the params, with the versions of the runtime and the kit;
* **an identity**: ``id`` is the SHA-256 of the subject, the fingerprint and the verdicts.

It is valid while the hashes it holds equal the ones the code has now, and its ``id`` equals the hash of its content.
Otherwise it is ``stale`` or ``invalid`` and never trusted, only replaced by a new run. The hashes make it
tamper-evident, not signed: anyone who can write the cache can write a certificate that hashes itself, so it is evidence
for a developer and a CI job that run the checks, not an attestation for a third party.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mas.testkit.contracts import base as contract_base

SCHEMA = "mas-lab/certificate/1"


@dataclass(frozen=True)
class Kind:
    """A plugin kind the kit has a contract for.

    ``load(target)`` resolves a registered name, ``module:Class`` or ``file.py:Class`` to ``(class, name)``;
    ``run(cls, name, params, only=None)`` runs every invariant and returns ``(id, statement, verdict, detail)`` rows;
    ``kernel`` and ``checks`` are the source folders and files (relative to ``mas.runtime`` and ``mas.testkit``)
    the verdicts depend on.
    """

    name: str
    load: Callable[[str], tuple[type, str]]
    run: Callable[..., list[tuple[str, str, str, str]]]
    kernel: tuple[str, ...]
    checks: tuple[str, ...]


def _design_pattern() -> Kind:
    from mas.testkit.contracts.design_pattern import run_invariants
    from mas.testkit.contracts.design_pattern_world import Subject
    from mas.testkit.contracts.dp_model import MODELS
    from mas.testkit.validate import DEFAULT_SPEC, load_class

    def run(cls: type, name: str, params: dict, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
        from mas.testkit.contracts import design_pattern as contract

        if not params and (build := getattr(contract, "subject_for", None)):
            return run_invariants(build(cls, name, params), only)  # a registered pattern with the peers it needs
        spec = {**DEFAULT_SPEC, "design_pattern": {"type": name, "params": params}} if params else dict(DEFAULT_SPEC)
        subject = Subject(
            cls, name, spec, target=f"{cls.__module__}:{cls.__qualname__}", model=name if name in MODELS else None
        )
        return run_invariants(subject, only)

    return Kind(
        "design_pattern",
        load_class,
        run,
        (
            "kernel",
            "edge",
            "machines",
            "schema",
            "contracts/apis.py",
            "contracts/context_assembly.py",
            "contracts/delegation.py",
            "contracts/governance.py",
            "contracts/observability.py",
            "driver/executors/gov.py",
        ),
        (
            "contracts/base.py",
            "contracts/design_pattern.py",
            "contracts/design_pattern_world.py",
            "contracts/dp_model.py",
            "machines/__init__.py",
            "machines/model.py",
            "machines/dp_scheduler.py",
        ),
    )


def _plain(
    name: str, module: str, subject_cls: str, kernel: tuple[str, ...], category: str | None = None
) -> Callable[[], Kind]:
    """A kind whose subject is ``Subject(make, name)`` and whose plugin is made with ``cls(**params)``."""

    def build() -> Kind:
        contract = importlib.import_module(f"mas.testkit.contracts.{module}")

        def load(target: str) -> tuple[type, str]:
            if (resolve := getattr(contract, "load_target", None)) is not None:  # a kit whose subjects are not plugins
                return resolve(target)
            from mas.testkit.validate import load_class_of

            return load_class_of(target, category or name)

        def run(cls: type, plugin: str, params: dict, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
            # A kit that needs more than ``cls(**params)`` (a world, a mesh, a directory) says how in ``subject_for``.
            build = getattr(contract, "subject_for", None)
            if build is not None:
                subject = build(cls, plugin, params)
            else:
                make = lambda **kw: cls(**{**params, **kw})  # noqa: E731
                make.__wrapped__ = cls  # type: ignore[attr-defined]  # a check reads the features the class declares
                subject = getattr(contract, subject_cls)(make, plugin)
            return contract.run_invariants(subject, only)

        checks = ("contracts/base.py", f"contracts/{module}.py", *getattr(contract, "CHECKS", ()))
        return Kind(name, load, run, kernel, checks)

    return build


def _call_layer() -> Kind:
    from mas.testkit.contracts.call_layer import CallLayerSubject, run_invariants

    def load(target: str) -> tuple[type, str]:
        from mas.testkit.validate import load_class_of

        return load_class_of(target, "layer")

    def run(cls: type, name: str, params: dict, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
        return run_invariants(CallLayerSubject(cls, name, params), only)

    return Kind(
        "call_layer", load, run, ("layers", "contracts/engine.py"), ("contracts/base.py", "contracts/call_layer.py")
    )


_BUILDERS: dict[str, Callable[[], Kind]] = {
    "design_pattern": _design_pattern,
    "system_plugin": _plain("system_plugin", "system_plugin", "SystemPluginSubject", ("system_plugins",)),
    "receive_api": _plain("receive_api", "receive_api", "ReceiveApiSubject", ("contracts/receive_api.py",)),
    "governance": _plain(
        "governance",
        "governance",
        "GovernanceSubject",
        ("contracts/governance.py", "edge/gov_chain.py", "driver/executors/gov.py", "kernel/coupling.py"),
    ),
    "call_layer": _call_layer,
    "comm_pattern": _plain("comm_pattern", "comm_pattern", "CommPatternSubject", ()),
    "checkpoint_store": _plain("checkpoint_store", "checkpoint_store", "CheckpointStoreSubject", ("session",)),
    "context_manager": _plain("context_manager", "context_manager", "ContextManagerSubject", ("contracts",)),
}


def _from_catalogue(name: str) -> Callable[[], Kind] | None:
    """A kind the catalogue declares with ``kit: {module, subject, kernel}``, built as ``Subject(make, name)``."""
    from mas.testkit import catalog

    entry = catalog.kinds().get(name)
    kit = (entry or {}).get("kit")
    if not kit:
        return None
    return _plain(name, kit["module"], kit["subject"], tuple(kit.get("kernel") or ()), entry["category"])


def kinds() -> tuple[str, ...]:
    """The plugin kinds the kit has a contract for."""
    from mas.testkit import catalog

    return tuple(dict.fromkeys([*_BUILDERS, *(k for k, e in catalog.kinds().items() if e.get("kit"))]))


def kind(name: str) -> Kind | None:
    build = _BUILDERS.get(name) or _from_catalogue(name)
    return build() if build else None


# ---- fingerprint -----------------------------------------------------------------------------------------------------


def _tree(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return sorted(p for p in root.rglob("*") if _hashed(p, root))


def _hashed(path: Path, root: Path) -> bool:
    """A source of a kernel folder: Python, the machine specs and couplings the engine runs, and the machine files a
    module ships (``*.machine.yaml``, ``machine.yaml``): they are the code."""
    if "__pycache__" in path.parts or not path.is_file():
        return False
    if path.suffix == ".py" or path.name == "machine.yaml" or path.name.endswith(".machine.yaml"):
        return True
    rel = path.relative_to(root).parts
    return path.suffix == ".yaml" and ("machines" in rel or root.name == "machines") and "specs" in (root.name, *rel)


def _name(path: Path, base: Path | None) -> str:
    if base is None:
        return path.name
    try:
        return str(path.relative_to(base))
    except (
        ValueError
    ):  # a source outside the base (a library the kernel reaches): named by where it sits in its package
        return "/".join(path.parts[-3:])


def _digest(paths: list[Path], base: Path | None = None) -> str:
    h = hashlib.sha256()
    for path in paths:
        h.update(_name(path, base).encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def tree_of(part: str, runtime: Path) -> list[Path]:
    """The source files of one entry of a kind's ``kernel``: a path under ``mas.runtime`` (or of the repository), or
    ``pkg:<module>`` for a package or module of any distribution (a library the kernel of the kind reaches)."""
    if part.startswith("pkg:"):
        module = importlib.import_module(part[4:])
        file = Path(module.__file__ or "")
        return _tree(file.parent if file.name == "__init__.py" else file)
    for root in (runtime, runtime.parents[3]):  # a path under mas.runtime, else one of this repository
        if (root / part).exists():
            return _tree(root / part)
    raise FileNotFoundError(f"kernel entry {part!r} of a kind is not a path under mas.runtime or of this repository")


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def plugin_sources(cls: type) -> list[Path]:
    """The plugin's own source: its module and the package folder around it."""
    module = importlib.import_module(cls.__module__)
    file = Path(getattr(module, "__file__", "") or "")
    if not file.is_file():
        return []
    return _tree(file.parent)


def _package_of(cls: type) -> tuple[str | None, str | None]:
    """The installed distribution the class comes from and its version, when it comes from one."""
    top = cls.__module__.split(".")[0]
    names = importlib.metadata.packages_distributions().get(top) or []
    if not names:
        return None, None
    try:
        return names[0], importlib.metadata.version(names[0])
    except importlib.metadata.PackageNotFoundError:
        return names[0], None


def _version(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


_KIND_SPECIFIC = ("contracts", "mocks", "machines")  # folders whose modules belong to the kinds that import them


def _testkit_root() -> Path:
    import mas.testkit

    return Path(mas.testkit.__file__).parent.resolve()


def _shared(path: Path, root: Path) -> bool:
    """Whether a file of the kit changes the verdict of every plugin: anything under the kit's source except the
    modules of ``contracts/``, ``mocks/`` and ``machines/`` (a package's ``__init__`` is shared), and except the
    ``contracts.d`` and ``applies.d`` entries of a kind, which belong to that kind alone."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    if "__pycache__" in rel.parts:
        return False
    if len(rel.parts) == 3 and rel.parts[:2] in (("catalog", "contracts.d"), ("catalog", "applies.d")):
        return False
    return not (
        len(rel.parts) == 2 and rel.parts[0] in _KIND_SPECIFIC and rel.suffix == ".py" and rel.stem != "__init__"
    )


@functools.lru_cache(maxsize=None)
def _imports(path: str, mtime_ns: int) -> frozenset[str]:  # noqa: ARG001  (mtime_ns keys the cache on the file's state)
    """The ``mas.testkit`` modules a source file imports, anywhere in it (a lazy import counts)."""
    file = Path(path)
    tree = ast.parse(file.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = ["mas", "testkit", *file.relative_to(_testkit_root()).parent.parts]
                base = ".".join([*parts[: len(parts) - node.level + 1], *([base] if base else [])])
            found.add(base)
            found.update(f"{base}.{a.name}" for a in node.names)
    return frozenset(m for m in found if m == "mas.testkit" or m.startswith("mas.testkit."))


def _module_file(module: str, root: Path) -> Path | None:
    if len(parts := module.split(".")) < 3:  # ``mas.testkit`` itself: its ``__init__`` is shared, so always an input
        return None
    rel = Path(*parts[2:])
    for candidate in (root / rel.with_suffix(".py"), root / rel / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def kit_closure(roots: list[Path]) -> set[Path]:
    """The kit source files ``roots`` import, directly or not, with the roots themselves (and the ``__init__`` of every
    package on the way, which Python runs first)."""
    root = _testkit_root()
    todo = [p.resolve() for p in roots if p.is_file()]
    seen: set[Path] = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for module in _imports(str(path), path.stat().st_mtime_ns):
            if (file := _module_file(module, root)) is not None:
                todo.append(file.resolve())
    return seen


_RUN_MEMO: dict[tuple, Any] | None = None


@contextlib.contextmanager
def _run_scope() -> Iterator[None]:
    """Within one run of :func:`issue_all` the sources do not change, so what the plugins of a kind share (the kernel
    files, the kit's inputs and their digests) is read and hashed once per kind, not once per plugin. Outside a run
    nothing is kept: a test that edits a file between two calls sees the edit."""
    global _RUN_MEMO
    outer = _RUN_MEMO
    _RUN_MEMO = {} if outer is None else outer
    try:
        yield
    finally:
        _RUN_MEMO = outer


def _once(key: tuple, make: Callable[[], Any]) -> Any:
    if _RUN_MEMO is None:
        return make()
    if key not in _RUN_MEMO:
        _RUN_MEMO[key] = make()
    return _RUN_MEMO[key]


def _kit_inputs(k: Kind) -> list[Path]:
    return list(_once(("kit_inputs", k.name), lambda: _kit_inputs_read(k)))


def _kernel_files(k: Kind, runtime: Path) -> list[Path]:
    return list(_once(("kernel", k.name), lambda: [p for part in k.kernel for p in tree_of(part, runtime)]))


def _kit_inputs_read(k: Kind) -> list[Path]:
    """The kit's source a verdict of this kind depends on: everything shared (the machinery, the catalogue, the
    shared data), the kind's own ``contracts.d`` entry, and the contracts, mocks and machines its checks import,
    transitively. Another kind's contract and catalogue entry are not in it."""
    root = _testkit_root()
    shared = [p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts and _shared(p, root)]
    own = [root / "catalog" / d / f"{k.name}.yaml" for d in ("contracts.d", "applies.d")]
    closure = kit_closure([root / part for part in k.checks])
    return sorted({*(p.resolve() for p in shared), *(p.resolve() for p in own if p.is_file()), *closure})


def inputs(k: Kind, cls: type) -> set[Path]:
    """Every source file a verdict of this plugin depends on: the plugin's own, the kernel code its contract runs and
    the kit's (see :func:`_kit_inputs`). The same files :func:`fingerprint` hashes."""
    import mas.runtime

    runtime = Path(mas.runtime.__file__).parent
    kernel = _kernel_files(k, runtime)
    return {p.resolve() for p in [*plugin_sources(cls), *kernel, *_kit_inputs(k)]}


def affected(changed: set[Path], kind_name: str, k: Kind, cls: type) -> bool:
    """Whether a change to ``changed`` (resolved paths) can change the certificate of this plugin.

    True when a file its verdict depends on changed (:func:`inputs`), or a file of the kit changed that is not
    another kind's alone (a deleted file included): the machinery, the catalogue, the shared data. A change to the
    contract, mock or machine of another kind that this kind does not import affects it not."""
    root = _testkit_root()
    if changed & inputs(k, cls):
        return True
    own = {root / "catalog" / d / f"{kind_name}.yaml" for d in ("contracts.d", "applies.d")}
    return any(path in own or _shared(path, root) for path in changed)


def fingerprint(k: Kind, cls: type, params: dict) -> dict[str, str]:
    """Hashes of what a verdict depends on, one per part, so a report can say which part changed."""
    import mas.runtime

    runtime = Path(mas.runtime.__file__).parent
    return {
        "plugin": _digest(plugin_sources(cls)),
        "kernel": _once(("kernel_digest", k.name), lambda: _digest(_kernel_files(k, runtime), runtime)),
        "checks": _once(("checks_digest", k.name), lambda: _digest(_kit_inputs(k), _testkit_root())),
        "params": _sha(params),
    }


def _subject(k: Kind, cls: type, name: str, target: str, params: dict, custom: bool) -> dict[str, Any]:
    package, version = _package_of(cls)
    urn = None
    if not custom:
        from mas.runtime.registry import get_registry

        entries = get_registry().entries_named(name, _category(k.name))
        urn = entries[0].urn if len(entries) == 1 else None
    return {
        "kind": k.name,
        "name": name,
        "urn": urn,
        "class": f"{cls.__module__}:{cls.__qualname__}",
        "package": package,
        "version": version,
        "custom": custom,
        "target": target,
        "params": params,
    }


def _category(kind_name: str) -> str:
    from mas.testkit import catalog

    return catalog.kinds()[kind_name]["category"]


def _identity(cert: dict[str, Any]) -> str:
    core = {
        "schema": cert["schema"],
        "subject": cert["subject"],
        "fingerprint": cert["fingerprint"],
        "verdicts": {i["id"]: i["verdict"] for i in cert["invariants"]},
    }
    return "sha256:" + _sha(core)


# ---- store -----------------------------------------------------------------------------------------------------------


def store_dir() -> Path:
    """Where this machine keeps the certificates it issued (``MAS_CERTIFICATES_DIR`` overrides it)."""
    if env := os.environ.get("MAS_CERTIFICATES_DIR"):
        return Path(env)
    from mas.runtime.xdg import mas_cache_root

    return mas_cache_root() / "certificates"


def shipped_dir() -> Path | None:
    """The certificates a release ships (read only): ``MAS_SHIPPED_CERTIFICATES``, else the ``certificates`` folder of
    the installed ``mas.ctl`` package. A shipped certificate is trusted exactly as a local one: only while every hash it
    holds still equals the installed code."""
    if env := os.environ.get("MAS_SHIPPED_CERTIFICATES"):
        return Path(env)
    spec = importlib.util.find_spec("mas.ctl")
    if spec is None or not spec.submodule_search_locations:
        return None
    here = Path(next(iter(spec.submodule_search_locations))) / "certificates"
    return here if here.is_dir() else None


def _path(kind_name: str, name: str, params: dict, custom: bool = False) -> Path:
    key = _sha([name, params, custom])[:12]
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:60]
    return store_dir() / kind_name / f"{safe}-{key}.json"


def _summary(rows: list[tuple[str, str, str, str]]) -> dict[str, int]:
    out = {"ok": 0, "skip": 0, "fail": 0, "error": 0}
    for _, _, verdict, _ in rows:
        out[verdict] = out.get(verdict, 0) + 1
    return out


def _property_summary(kind_name: str, rows: list[tuple[str, str, str, str]], outside: dict[str, str]) -> dict[str, Any]:
    """The catalogue's properties of the kind by severity and tier, against these verdicts (empty: no catalogue)."""
    from mas.testkit import catalog, rating

    if kind_name not in catalog.kinds():
        return {}
    props = catalog.evaluate(kind_name, {i: (v, d) for i, _, v, d in rows}, outside)
    return rating.summary(props)


def issue(kind_name: str, target: str, params: dict | None = None, *, custom: bool | None = None) -> dict[str, Any]:
    """Run the contract and keep the certificate. A plugin that cannot be loaded gets no certificate."""
    k = kind(kind_name)
    if k is None:
        raise ValueError(f"no contract for {kind_name!r}; the kit has {', '.join(kinds())}")
    params = dict(params or {})
    custom = ":" in target if custom is None else custom
    cls, name = k.load(target)
    rows = k.run(cls, name, params)
    outside = dict(sorted(contract_base.OUTSIDE_CONTRACT.items()))
    cert: dict[str, Any] = {
        "schema": SCHEMA,
        "subject": _subject(k, cls, name, target, params, custom),
        "issued": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "fingerprint": fingerprint(k, cls, params),
        "versions": {"runtime": _version("mas-lab-runtime"), "testkit": _version("mas-lab-testkit")},
        "holds": all(v == "ok" for _, _, v, _ in rows),
        "summary": _summary(rows),
        "invariants": [{"id": i, "statement": st, "verdict": v, "detail": d} for i, st, v, d in rows],
        "outside_contract": outside,
    }
    cert["properties"] = _property_summary(kind_name, rows, outside)
    cert["id"] = _identity(cert)
    path = _path(kind_name, name, params, custom)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cert, indent=1, sort_keys=True), encoding="utf-8")
    return cert


def check(cert: dict[str, Any]) -> tuple[str, list[str]]:
    """``(state, changed parts)`` of a certificate read from the store: ``valid``, ``stale`` (a part it depends on
    changed) or ``invalid`` (it is not a certificate, or its id is not the hash of its content)."""
    try:
        if cert.get("schema") != SCHEMA or cert.get("id") != _identity(cert):
            return "invalid", []
        subject = cert["subject"]
        k = kind(subject["kind"])
        if k is None:
            return "invalid", []
        cls, _ = k.load(subject["target"])
    except (KeyError, TypeError, SystemExit, Exception):  # noqa: BLE001  (a plugin that no longer loads is stale)
        return "stale", ["plugin"]
    now = fingerprint(k, cls, subject["params"])
    changed = [part for part in now if cert["fingerprint"].get(part) != now[part]]
    return ("stale" if changed else "valid"), changed


def lookup(
    kind_name: str, target: str, params: dict | None = None, *, custom: bool | None = None
) -> tuple[str, dict | None, list[str]]:
    """``(state, certificate, changed parts)``; state is ``no_contract``, ``missing``, ``invalid``, ``stale`` or
    ``valid``."""
    k = kind(kind_name)
    if k is None:
        return "no_contract", None, []
    params = dict(params or {})
    custom = ":" in target if custom is None else custom
    cls, name = k.load(target)
    path = _path(kind_name, name, params, custom)
    result: tuple[str, dict | None, list[str]] = ("missing", None, [])
    shipped = shipped_dir()
    for candidate in (path, shipped / path.relative_to(store_dir()) if shipped else None):
        if candidate is None or not candidate.is_file():
            continue
        try:
            cert = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = ("invalid", None, [])
            continue
        state, changed = check(cert)
        if state == "valid":
            return state, cert, changed
        if result[0] == "missing" or candidate == path:
            result = (state, cert, changed)
    return result


def listing() -> list[dict[str, Any]]:
    """Every certificate in the store with its state: what ``mas-ctl plugin certificates`` shows."""
    out = []
    shipped = shipped_dir()
    roots = [(store_dir(), False)] + ([(shipped, True)] if shipped else [])
    paths = [(p, ship) for root, ship in roots for p in sorted(root.rglob("*.json")) if p.name != "index.json"]
    for path, ship in paths:
        try:
            cert = json.loads(path.read_text(encoding="utf-8"))
            state, changed = check(cert)
            subject = cert["subject"]
        except (OSError, ValueError, KeyError, TypeError):
            out.append({"path": str(path), "state": "invalid"})
            continue
        out.append(
            {
                "path": str(path),
                "shipped": ship,
                "id": cert.get("id"),
                "kind": subject["kind"],
                "name": subject["name"],
                "class": subject["class"],
                "package": subject.get("package"),
                "version": subject.get("version"),
                "custom": subject.get("custom"),
                "params": subject["params"],
                "issued": cert.get("issued"),
                "holds": cert.get("holds"),
                "state": state,
                "changed": changed,
            }
        )
    return out


# ---- every registered plugin ----------------------------------------------------------------------------------------


def registered(kind_name: str) -> list[str]:
    """Names of the registered plugins a kind covers, then its reference plugins (``module:Class``), which declare the
    optional features no registered plugin does."""
    from mas.runtime.registry import get_registry
    from mas.testkit import catalog

    entry = catalog.kinds()[kind_name]
    module = (entry.get("kit") or {}).get("module")
    if module and (register := getattr(importlib.import_module(f"mas.testkit.contracts.{module}"), "register", None)):
        register()  # a kit whose plugins are not in a library (the service providers of ctl) registers them first
    if entry.get("plugins"):  # a kind that covers some plugins of a category (the timer among the system plugins)
        named = sorted(entry["plugins"])
    else:
        named = sorted(
            {e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == entry["category"]}
        )
    return named + list(entry.get("references") or [])  # the kit's reference plugins (``module:Class``) come last


def reference_note(target: str) -> str:
    """What a reference plugin says about the one that ran on this machine (``reference_note`` on its class), or an
    empty string for a plugin that has nothing to say: a reference that stands in for another, by platform, is named."""
    import importlib

    module, _, attr = target.partition(":")
    if not attr or not module.startswith("mas.testkit.reference."):
        return ""
    try:
        return str(getattr(getattr(importlib.import_module(module), attr), "reference_note", "") or "")
    except Exception:  # noqa: BLE001  (a note is information: it never fails a certification)
        return ""


def vacuous(kind_name: str, certs: list[dict[str, Any]]) -> list[str]:
    """The invariants of a kind that no certificate of its registered plugins gives a verdict that ran (ok, fail or
    error): each is skipped, or outside the contract, on every plugin, so it checks nothing and a broken plugin
    could never turn it red."""
    ran = {i["id"] for c in certs for i in c["invariants"] if i["verdict"] in ("ok", "fail", "error")}
    from mas.testkit import catalog

    return [i for i in catalog.invariants_of(kind_name) if i not in ran]


def _is_affected(changed: set[Path], kind_name: str, name: str) -> bool:
    """Whether a change can alter the certificate of this registered plugin (a plugin that cannot be loaded is
    always certified, so that it is reported)."""
    k = kind(kind_name)
    if k is None:
        return True
    try:
        cls, _ = k.load(name)
        return affected(changed, kind_name, k, cls)
    except (SystemExit, Exception):  # noqa: BLE001
        return True


def _issue_kind_worker(args: tuple) -> dict[str, Any]:
    """One kind in its own process (``issue_all(jobs=N)``): the report of that kind."""
    kind_name, out, changed, vacuity = args
    return issue_all([kind_name], out=out, changed=changed, jobs=1, vacuity=vacuity)


KIND_TIMEOUT = 1800.0  # seconds a kind may take in its process before it is reported as not certified


def _plugins_of(kind_name: str) -> list[str]:
    """The plugins to blame when a whole kind failed: its registered ones, or ``*`` when even that cannot be read."""
    try:
        return registered(kind_name) or ["*"]
    except (SystemExit, Exception):  # noqa: BLE001
        return ["*"]


def _issue_parallel(
    names: list[str],
    out: Path | None,
    changed: list[Path] | None,
    jobs: int,
    kind_timeout: float | None,
    vacuity: bool = True,
) -> dict[str, list]:
    """``issue_all`` with the kinds spread over ``jobs`` processes. Each kind gets a fresh process (no state leaks from
    one kind to the next); a kind whose process raised, died or ran past ``kind_timeout`` is reported as
    ``uncertifiable`` on its own, and the kinds that finished keep their results."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures import TimeoutError as FutureTimeout
    from concurrent.futures.process import BrokenProcessPool

    merged: dict[str, list] = {
        "certified": [],
        "failed": [],
        "unchecked": [],
        "uncertifiable": [],
        "skipped": [],
        "vacuous": [],
        "notes": [],
    }
    pool = ProcessPoolExecutor(max_workers=jobs, mp_context=multiprocessing.get_context("spawn"), max_tasks_per_child=1)
    timed_out = False
    try:
        futures = {k: pool.submit(_issue_kind_worker, (k, out, changed, vacuity)) for k in names}
        for kind_name, future in futures.items():
            why = None
            try:
                part = future.result(timeout=kind_timeout)
            except FutureTimeout:
                timed_out = True
                why = f"the process certifying this kind did not finish within {kind_timeout:g} seconds"
            except BrokenProcessPool:
                why = (
                    "a certifying process died (BrokenProcessPool) while this kind was running or queued: "
                    "this kind did not finish, and it may not be the one that killed the process"
                )
            except Exception as exc:  # noqa: BLE001  (a kind that raised: it is reported, the others are kept)
                why = f"certifying this kind raised {type(exc).__name__}: {exc}".rstrip(": ")
            if why is not None:
                part = {"uncertifiable": [{"kind": kind_name, "plugin": n, "why": why} for n in _plugins_of(kind_name)]}
            for key in merged:
                merged[key].extend(part.get(key, []))
    finally:
        if timed_out:  # a process still running a kind that timed out would hold the exit of the pool
            for process in list((getattr(pool, "_processes", None) or {}).values()):
                process.terminate()
        pool.shutdown(wait=not timed_out, cancel_futures=True)
    return merged


def issue_all(
    only_kinds: list[str] | None = None,
    *,
    out: Path | None = None,
    changed: list[Path] | None = None,
    jobs: int = 1,
    kind_timeout: float | None = KIND_TIMEOUT,
    vacuity: bool = True,
) -> dict[str, Any]:
    """Certify every registered plugin of every kind the kit covers, with its default params.

    With ``changed`` (paths, from the folder the command runs in) only the plugins those files can affect are
    certified (see :func:`affected`); the rest are listed as ``skipped``.

    Returns ``{"certified", "failed", "unchecked", "uncertifiable", "skipped", "vacuous", "notes"}`` (``notes``: which
    reference plugin ran, where that depends on the machine). With ``vacuity`` (on: the kit's reference plugins
    declare every optional feature, so each invariant runs on one), ``vacuous`` lists each
    invariant that no registered plugin of its kind runs, judged only when every plugin of the kind was certified
    here.
    ``failed`` is every violated invariant: there is no list of failures to tolerate. ``unchecked`` is an invariant
    of the plugin's contract that did not run (an invariant about a feature the plugin lacks is not in its contract
    and is never listed).
    ``uncertifiable`` is a plugin the kit could not build, a kind that has no registered plugin, or a kind whose
    process did not finish. A plugin is compliant when the first three are empty for it. With ``out`` the
    certificates go there. With ``jobs`` above one, the kinds are certified in that many processes at once, each kind
    in a process of its own: the plugins of a kind share nothing with those of another, so the report is the same. A
    kind that is not one of :func:`kinds` is an error (``ValueError``)."""
    if jobs < 1:
        raise ValueError(f"jobs must be at least 1, not {jobs}")
    names = list(only_kinds or kinds())
    if unknown := [n for n in names if n not in kinds()]:
        raise ValueError(f"no contract for {', '.join(map(repr, unknown))}; the kit has {', '.join(kinds())}")
    if jobs > 1:
        return _issue_parallel(names, out, changed, jobs, kind_timeout, vacuity)
    previous = os.environ.get("MAS_CERTIFICATES_DIR")
    if out is not None:
        os.environ["MAS_CERTIFICATES_DIR"] = str(out)
    report: dict[str, list] = {
        "certified": [],
        "failed": [],
        "unchecked": [],
        "uncertifiable": [],
        "skipped": [],
        "vacuous": [],
        "notes": [],
    }
    changed_paths = None if changed is None else {Path(p).resolve() for p in changed}
    try:
        with _run_scope():
            for kind_name in names:
                plugins = registered(kind_name)
                if not plugins:
                    report["uncertifiable"].append(
                        {"kind": kind_name, "plugin": "*", "why": "the kind has no registered plugin to certify"}
                    )
                certs: list[dict[str, Any]] = []
                whole = vacuity and bool(
                    plugins
                )  # every plugin of the kind was certified here: only then can a vacuity be told
                for name in plugins:
                    if changed_paths is not None and not _is_affected(changed_paths, kind_name, name):
                        report["skipped"].append({"kind": kind_name, "plugin": name})
                        whole = False
                        continue
                    try:
                        cert = issue(kind_name, name)
                    except (SystemExit, Exception) as exc:  # noqa: BLE001  (a plugin the kit cannot build is reported)
                        report["uncertifiable"].append(
                            {"kind": kind_name, "plugin": name, "why": str(exc) or type(exc).__name__}
                        )
                        whole = False
                        continue
                    certs.append(cert)
                    note = reference_note(name)
                    if note:
                        report["notes"].append({"kind": kind_name, "plugin": name, "note": note})
                    for inv in cert["invariants"]:
                        if inv["verdict"] != "ok":
                            row = {"kind": kind_name, "plugin": name, "invariant": inv["id"], "detail": inv["detail"]}
                            report["unchecked" if inv["verdict"] == "skip" else "failed"].append(row)
                    if cert["holds"]:
                        report["certified"].append({"kind": kind_name, "plugin": name, "id": cert["id"]})
                if whole:
                    report["vacuous"] += [
                        {
                            "kind": kind_name,
                            "plugin": "*",
                            "invariant": i,
                            "detail": (
                                "no registered plugin runs it: it is skipped or outside the contract on every one"
                            ),
                        }
                        for i in vacuous(kind_name, certs)
                    ]
    finally:
        if out is not None:
            if previous is None:
                os.environ.pop("MAS_CERTIFICATES_DIR", None)
            else:
                os.environ["MAS_CERTIFICATES_DIR"] = previous
    return report
