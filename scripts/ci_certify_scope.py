#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which plugins a pull request has to certify.

``certify-all --changed FILE`` certifies the plugins whose own folder, kernel code or kit a listed file belongs to. A
plugin also depends on the modules it imports (library helpers, the runtime), which a certificate does not hash. This
script lists, next to the changed files, the files of every plugin whose imports reach a changed module, so a change to
a helper certifies the plugins that use it and a change to one plugin certifies that plugin alone. A change it cannot
place (a package's ``pyproject.toml``, a new or deleted source file) certifies everything.

``python scripts/ci_certify_scope.py --base SHA`` rewrites ``changed-files.txt`` and prints ``scope=`` (everything) or
``scope=CHANGED=changed-files.txt`` for the workflow. The files the workflow is started by are listed in
``.github/workflows/plugin-certificates.yml``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_paths  # noqa: E402
import ci_testkit_tests as selector  # noqa: E402

REPO_ROOT = ci_paths.REPO_ROOT


def plugin_files(files: dict[str, Path]) -> dict[str, Path]:
    """``{module: file}`` of every plugin the libraries declare."""
    found: dict[str, Path] = {}
    for modules in selector.plugin_modules().values():
        for module in modules:
            if module in files:
                found[module] = files[module]
    return found


def modules_reached(module: str, files: dict[str, Path], memo: dict[str, set[str]]) -> set[str]:
    """Every module of the repository that ``module`` imports, directly or through the modules those import."""
    seen: set[str] = set()
    todo = [module]
    while todo:
        current = todo.pop()
        if current in seen or current not in files:
            continue
        seen.add(current)
        if current not in memo:
            file = files[current]
            memo[current] = selector.imported_modules(
                file.read_text(encoding="utf-8"), current, file.name == "__init__.py"
            )
        todo.extend(memo[current])
    return seen


def scope(paths: list[str]) -> list[str] | None:
    """The paths to give ``certify-all --changed``: the changed ones and the files of the plugins that reach them;
    ``None`` to certify every plugin."""
    out = list(paths)
    files: dict[str, Path] | None = None
    reaching: dict[str, set[str]] | None = None
    for path in paths:
        if selector.PACKAGING.match(path) and not path.startswith("testkit/"):
            return None
        if not selector.PACKAGE_SOURCE.match(path):
            continue
        if files is None:
            files = selector.module_files()
            memo: dict[str, set[str]] = {}
            reaching = {m: modules_reached(m, files, memo) for m in plugin_files(files)}
        target = (REPO_ROOT / path).resolve()
        if path.endswith(".py"):
            modules = {m for m, f in files.items() if f.resolve() == target}
        else:
            modules = {m for m, f in files.items() if f.resolve().parent == target.parent}
        if not modules:
            return None  # a file the map cannot place: a new one, a deleted one, or data no module sits beside
        assert reaching is not None
        out.extend(
            files[plugin].relative_to(REPO_ROOT).as_posix() for plugin, seen in reaching.items() if seen & modules
        )
    return sorted(set(out))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=None)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--out", default="changed-files.txt")
    args = parser.parse_args(argv)
    paths = ci_paths.changed_files(args.base or ci_paths.default_base(), args.head)
    chosen = scope(paths)
    if chosen is None:
        sys.stdout.write("scope=\n")
        return 0
    Path(args.out).write_text("".join(f"{p}\n" for p in chosen), encoding="utf-8")
    sys.stdout.write(f"scope=CHANGED={args.out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
