#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run imports the plugins its spec names, once, before its threads start; nothing at process start."""

from __future__ import annotations

import inspect
import subprocess
import sys
import textwrap

from mas.lab.benchmark.schedule.run_batch import execute, workers
from mas.lab.benchmark.schedule.run_batch.workers import iter_overlay_refs


def _run(code: str, timeout: int = 300) -> list[str]:
    prelude = f"import sys; sys.path[:0] = {sys.path!r}\n"  # -I drops PYTHONPATH; keep this checkout first
    out = subprocess.run(
        [sys.executable, "-I", "-c", prelude + textwrap.dedent(code)], capture_output=True, text=True, timeout=timeout
    )
    assert out.returncode == 0, out.stderr[-800:]
    return out.stdout.strip().splitlines()


def test_controller_start_imports_no_plugin_and_no_heavy_package():
    out = _run(
        """
        import asyncio, sys
        from mas.lab.controller.fastapi_app import create_app, lifespan
        app = create_app()
        async def go():
            async with lifespan(app):
                pass
        asyncio.run(go())
        # FastAPI itself imports the small opentelemetry API package; the SDK and the exporters are ours to keep out.
        heavy = [p for p in ("pandas", "numpy", "sqlalchemy", "rdflib", "opentelemetry.sdk") if p in sys.modules]
        # The controller lists the apps and datasets of the libraries: that is the library_catalog plugin's business.
        catalog = ("mas.library.standard.plugins", "mas.library.standard.plugins.catalog")
        plugins = [
            m for m in sys.modules
            if m.startswith("mas.library.standard.plugins") and m not in catalog and not m.startswith(catalog[1] + ".")
        ]
        print(heavy, plugins)
        """
    )
    assert out[-1] == "[] []"


def test_only_the_plugins_a_spec_names_are_imported():
    out = _run(
        """
        import sys
        from mas.ctl.run_imports import import_for_spec
        from mas.runtime.registry import get_registry
        reg = get_registry()
        light = next(v.module for e in reg.all_entries() for v in e.variants.values()
                     if v.module and not v.requires and e.shortcuts and v.module not in sys.modules)
        entry = next(e for e in reg.all_entries() if any(v.module == light for v in e.variants.values()))
        imported = import_for_spec({"spec": {"x": {"type": entry.shortcuts[0]}}})
        unnamed = [e.urn for e in reg.all_entries() for v in e.variants.values()
                   if v.module and v.module not in sys.modules and not v.missing_requires()]
        print(light in sys.modules, len(unnamed) > 10)
        """
    )
    assert out[-1] == "True True"


def test_threads_running_different_specs_at_once_do_not_deadlock():
    """Each thread sets up a run that names one plugin; all start together in a fresh process."""
    out = _run(
        """
        import threading
        from mas.ctl.run_imports import import_for_spec
        from mas.runtime.registry import get_registry
        entries = [e for e in get_registry().all_entries()
                   if e.shortcuts and any(v.module and not v.missing_requires() for v in e.variants.values())]
        barrier = threading.Barrier(len(entries))
        errors = []

        def go(entry):
            barrier.wait()
            try:
                import_for_spec({"spec": {"slot": {"type": entry.shortcuts[0]}}})
            except BaseException as exc:
                errors.append(f"{entry.urn}: {type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=go, args=(e,)) for e in entries]
        for t in threads:
            t.start()
        for t in threads:
            t.join(240)
        print("ALIVE" if any(t.is_alive() for t in threads) else "DONE")
        for line in errors:
            print(line)
        """,
        timeout=600,
    )
    assert out[0] == "DONE", out
    assert not [line for line in out[1:] if "deadlock" in line], out


def test_threads_first_reaching_unnamed_plugins_at_run_time_do_not_deadlock():
    """No spec names these plugins: each thread reaches one at run time through ``load_class``."""
    out = _run(
        """
        import threading
        from mas.ctl.run_imports import import_for_spec
        from mas.runtime.registry import get_registry
        import_for_spec({})
        variants = [v for e in get_registry().all_entries() for v in e.variants.values()
                    if v.module and not v.missing_requires()]
        barrier = threading.Barrier(len(variants))
        errors = []

        def go(v):
            barrier.wait()
            try:
                v.load_class()
            except ImportError as exc:
                if v.module in str(exc):
                    errors.append(f"{v.module}: {exc}")
            except BaseException as exc:
                errors.append(f"{v.module}: {type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=go, args=(v,)) for v in variants]
        for t in threads:
            t.start()
        for t in threads:
            t.join(240)
        print("ALIVE" if any(t.is_alive() for t in threads) else "DONE")
        for line in errors:
            print(line)
        """,
        timeout=600,
    )
    assert out[0] == "DONE", out
    assert not [line for line in out[1:] if "deadlock" in line], out


def test_execute_batch_imports_before_the_pool_and_runs():
    source = inspect.getsource(execute._execute_batch)
    spec_imports = source.index("import_for_spec")
    # The lab names only its own documents; a scenario's MAS and overlays are imported by the run that uses them.
    assert "import_for_spec, loaded.pipeline_specs, loaded.flavour)" in source
    assert "scenario_configs" not in source[spec_imports : spec_imports + 120]
    assert source.index("check_plugins_available(") < source.index("RunWorkerPool(")
    assert spec_imports < source.index("RunWorkerPool(")
    assert spec_imports < source.index("asyncio.create_task(_guarded")


def test_a_finished_run_prints_how_many_of_the_plan_have_ended():
    source = inspect.getsource(execute._execute_batch)
    assert "_finished[0] += 1" in source and "[{_finished[0]}/{len(_execution_plan)}]" in source


def test_spawn_worker_uses_iter_overlay_refs():
    assert 'iter_overlay_refs(job.get("overlay_refs"))' in inspect.getsource(workers._run_job)


def test_iter_overlay_refs_keeps_a_string_whole():
    assert iter_overlay_refs("extra.yml") == ["extra.yml"]
    assert iter_overlay_refs("") == []
    assert iter_overlay_refs({"ref": "x.yaml"}) == [{"ref": "x.yaml"}]
    assert iter_overlay_refs(["a.yml", "b.yml"]) == ["a.yml", "b.yml"]


def test_a_plugin_reached_from_a_module_import_does_not_wait_for_the_lock(tmp_path):
    """Thread A holds the lock and imports module M; thread B is inside M's import and reaches a plugin.

    B holds M's module lock and would wait for the lock A holds, while A waits for M: a deadlock the import
    system cannot see. B must go on without the lock.
    """
    (tmp_path / "late_plugin.py").write_text("class P: pass\n", encoding="utf-8")
    (tmp_path / "late_mod.py").write_text(
        "import time\n"
        "time.sleep(0.5)\n"
        "from mas.runtime.registry import VariantInfo\n"
        "VariantInfo(module='late_plugin', class_name='P').load_class()\n",
        encoding="utf-8",
    )
    out = _run(
        f"""
        import importlib, sys, threading, time
        sys.path.insert(0, {str(tmp_path)!r})
        from mas.runtime.registry import import_lock
        done = []

        def b():
            importlib.import_module("late_mod")
            done.append("b")

        def a():
            with import_lock:
                time.sleep(0.2)  # B is now inside late_mod
                importlib.import_module("late_mod")
            done.append("a")

        tb = threading.Thread(target=b); ta = threading.Thread(target=a)
        tb.start(); time.sleep(0.1); ta.start()
        tb.join(20); ta.join(20)
        print(sorted(done), tb.is_alive() or ta.is_alive())
        """
    )
    assert out[-1] == "['a', 'b'] False"


_RACE = """
    import importlib, pkgutil, random, sys, threading
    from mas.ctl.run_imports import import_for_spec
    from mas.runtime.registry import get_registry
    reg = get_registry()
    variants = [v for e in reg.all_entries() for v in e.variants.values() if v.module and not v.missing_requires()]
    shortcuts = [e.shortcuts[0] for e in reg.all_entries() if e.shortcuts]
    names = []
    for pk in ("mas.runtime", "mas.ctl"):
        pkg = importlib.import_module(pk)
        names += [m.name for m in pkgutil.walk_packages(pkg.__path__, pk + ".") if ".cli." not in m.name]
    rnd = random.Random({seed})
    rnd.shuffle(variants); rnd.shuffle(shortcuts); rnd.shuffle(names)
    errors = []

    def spec(i):
        import_for_spec({{"spec": {{"a": {{"type": shortcuts[i % len(shortcuts)]}}, "b": shortcuts[-i - 1]}}}})

    def load(i):
        variants[i % len(variants)].load_class()

    def plain(i):
        importlib.import_module(names[i % len(names)])

    def run(fn, i):
        try:
            fn(i)
        except ImportError as exc:
            if "deadlock" in str(exc):
                errors.append(f"{{fn.__name__}} {{i}}: {{exc}}")
        except KeyError as exc:  # a half-imported package seen by a racing thread is a different bug
            errors.append(f"{{fn.__name__}} {{i}}: {{type(exc).__name__}}: {{exc}}")
        except BaseException as exc:
            errors.append(f"{{fn.__name__}} {{i}}: {{type(exc).__name__}}: {{exc}}")

    jobs = [(spec, i) for i in range(12)] + [(load, i) for i in range(40)] + [(plain, i) for i in range(40)]
    rnd.shuffle(jobs)
    barrier = threading.Barrier(len(jobs))

    def go(fn, i):
        barrier.wait()
        run(fn, i)

    threads = [threading.Thread(target=go, args=j) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    print("ALIVE" if any(t.is_alive() for t in threads) else "DONE")
    for line in errors:
        print(line)
"""


def test_import_for_spec_load_class_and_plain_imports_race_without_deadlock():
    """A fresh process per round: specs, plugin loads and plain imports of mas.runtime / mas.ctl all at once."""
    for seed in range(6):
        out = _run(_RACE.format(seed=seed), timeout=400)
        assert out[0] == "DONE", (seed, out)
        assert not [line for line in out[1:] if "deadlock" in line], (seed, out)


def test_the_lab_cli_imports_neither_opentelemetry_nor_the_observe_sdk():
    out = _run(
        """
        import sys
        import mas.lab.cli
        print([p for p in ("opentelemetry", "ioa_observe") if p in sys.modules])
        """
    )
    assert out[-1] == "[]"
