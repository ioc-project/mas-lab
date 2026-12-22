#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Cassettes: the stream a kernel gives for the events it is fed, written down so another kernel can be held to it.

A cassette is one JSON line per ``RuntimeKernel.transition``. A line holds, in this order:

- ``event``: the ingress symbol fed (its type and its dump);
- ``commands``: every call the kernel made to the outside of its machines (governance, observability envelope,
  accounting, policy tables, the design pattern), in order, each with the answer it got (the inner edge);
- ``egress``: the symbols it returned;
- ``ledger``: the rows of the run ledger after the step;
- ``state``: the control tuple (phase, lifecycle, waits, holds, the data of the turn);
- ``mirrors``: the peer states (model, tool, ...) as the telemetry reads them;
- ``steps``: the ``machine_step`` events of the step taken from a spec (the rows of the kernel table, which are
  ``machine_step`` events of the machine ``kernel``, are kept apart in ``Tape.rows``: they are not part of the line).

Recording runs the OLD kernel under an existing test; checking runs the NEW kernel under the same test and compares
line by line. Executors are deterministic in the tests, so the new kernel runs them again instead of replaying their
answers (no plugin counter is run twice in one process). Nothing here changes the kernel: the recorder wraps the
functions of the inner edge from outside and unwraps them on exit.

Values that differ between two runs of the same test (object addresses, instance counters) are normalised.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Callable
from contextlib import ExitStack
from enum import Enum
from pathlib import Path
from typing import Any

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_ADDRESS = re.compile(r" at 0x[0-9a-fA-F]+")
MIRRORS = (
    "model",
    "tool",
    "ctx",
    "memory",
    "session",
    "transport",
    "control_phase",
    "inflight_kind",
    "obs_state",
    "gov_state",
)
#: Fields of the control tuple that stay in the kernel state whatever its layout (the peer states are ``MIRRORS``).
CORE = (
    "ctrl",
    "dp",
    "scheduled_egress",
    "hitl_gov_override",
    "call_cid",
    "cot_pass",
    "gov_retry_count",
    "tool_blacklist",
    "hitl_skip_committed",
    "hitl_block_committed",
    "hitl_tools_approved_turn",
    "hitl_results_approved_turn",
    "pending_engine_correlation_id",
    "pending_tool_name",
    "pending_tool_args",
    "pending_tools_by_cid",
    "call_slots",
    "pending_call_id",
    "parallel_tool_batch",
    "queued_tools",
    "offered_tools",
    "dp_data",
)


PARTS = ("event", "commands", "egress", "ledger", "state", "mirrors", "steps")


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:8]


def plain(value: Any) -> Any:
    """A JSON-safe, run-independent form of a value."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return _UUID.sub("<uuid>", value)
    if isinstance(value, float) and 1.5e9 < value < 2e10:
        return "<time>"  # a wall clock reading: two runs of one test never agree on it
    if isinstance(value, bool | int | float) or value is None:
        return value
    if hasattr(value, "model_dump"):
        return {"__type__": type(value).__name__, **plain(value.model_dump(mode="json"))}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            "__type__": type(value).__name__,
            **{f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)},
        }
    if isinstance(value, dict):
        return {str(plain(k)): plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, set | frozenset):
        return sorted((plain(v) for v in value), key=repr)
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    return _ADDRESS.sub("", repr(value))


def mirrors_of(q: Any, run: Any = None) -> dict[str, Any]:
    """The peer states as the telemetry reads them: read while the state keeps them, derived once it does not."""
    derive = None
    try:
        from mas.runtime.kernel import views  # type: ignore[attr-defined]

        derive = views.derived
    except ImportError:
        pass
    if derive is not None:
        return {k: plain(v) for k, v in derive(q, run).items() if k in MIRRORS}
    return {name: plain(getattr(q, name)) for name in MIRRORS if hasattr(q, name)}


def state_of(q: Any) -> dict[str, Any]:
    out = {name: plain(getattr(q, name)) for name in CORE if hasattr(q, name)}
    out["waits"] = (
        sorted([w.kind, w.correlation_id, str(w.op)] for w in getattr(q, "outbound_waits", ()))
        if hasattr(q, "outbound_waits")
        else None
    )
    out["holds"] = {str(rid): plain(hold) for rid, hold in sorted(q.hitl_holds.items())}
    return out


def ledger_of(run: Any) -> list[Any]:
    return [plain(row) for row in run.events]


class Cassette:
    """The lines of one recording, and the means to add to it and to compare with it."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def dump(self) -> str:
        return "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in self.lines) + "\n"

    @classmethod
    def load(cls, text: str) -> Cassette:
        c = cls()
        c.lines = [json.loads(line) for line in text.splitlines() if line.strip()]
        return c

    def hashed(self) -> Cassette:
        """The same cassette as a digest per part: small enough to keep in the repository, and as strict. A
        difference then names the part; recording the old kernel in a directory shows the values."""
        c = Cassette()
        c.lines = [
            {
                "kernel": line["kernel"],
                "event": line["event"].get("__type__", ""),
                "sha": "".join(_sha(line[part]) for part in PARTS),
            }
            for line in self.lines
        ]
        return c

    def differences(self, golden: Cassette) -> list[str]:
        """What differs from ``golden``, per line and per part (the first few)."""
        out: list[str] = []
        if len(self.lines) != len(golden.lines):
            out.append(f"{len(self.lines)} transitions, the cassette has {len(golden.lines)}")
        for number, (got, want) in enumerate(zip(self.lines, golden.lines, strict=False), start=1):
            if "sha" in want:
                for at, part in enumerate(PARTS):
                    if _sha(got[part]) != want["sha"][at * 8 : at * 8 + 8]:
                        out.append(
                            f"transition {number} ({want['event']}): {part} differs (record the old kernel to see it)"
                        )
            else:
                for part in PARTS:
                    if got[part] != want[part]:
                        kind = want["event"].get("__type__")
                        out.append(
                            f"transition {number} ({kind}): {part} differs\n  got:  {got[part]}\n  want: {want[part]}"
                        )
            if len(out) >= 5:
                break
        return out


class _Calls:
    """The calls of one transition to the inner edge, in order."""

    def __init__(self) -> None:
        self.items: list[list[Any]] = []

    def wrap(
        self, name: str, fn: Callable[..., Any], describe: Callable[..., Any], answer: Callable[[Any], Any]
    ) -> Callable[..., Any]:
        def recorded(*args: Any, **kwargs: Any) -> Any:
            entry: list[Any] = [name, plain(describe(*args, **kwargs)), "raised"]
            self.items.append(entry)
            result = fn(*args, **kwargs)
            entry[2] = plain(answer(result))
            return result

        recorded.__wrapped__ = fn  # type: ignore[attr-defined]
        return recorded


def _env(ctx: Any, *_a: Any, **_k: Any) -> dict[str, Any]:
    ev = ctx.ingress_event
    return {
        "op": ctx.scheduled_op,
        "cid": ctx.correlation_id,
        "tool": ctx.tool_name,
        "args": ctx.tool_arguments,
        "override": ctx.hitl_gov_override,
        "skip_hitl": ctx.skip_hitl,
        "destructive": ctx.destructive,
        "ingress": None if ev is None else {"kind": ev.response_kind, "next": ev.next_step, "text": ev.text},
    }


def _pattern_args(method: str) -> Callable[..., Any]:
    where = {"handle_event": slice(2, 3), "on_steer": slice(1, 2)}.get(method, slice(0, 0))
    return lambda *a, **k: [type(x).__name__ for x in a[where]]


class Tape:
    """Records every ``RuntimeKernel.transition`` of the process into ``cassette`` while it is entered.

    The class is patched (not an instance), so every kernel a test builds is on the same tape, told apart by the
    order it first stepped in (``kernel``). The inner edge is wrapped from outside and unwrapped on exit.
    """

    def __init__(self) -> None:
        self.cassette = Cassette()
        self._calls = _Calls()
        self._stack = ExitStack()
        self._kernels: dict[int, int] = {}
        self._instances: dict[str, str] = {}
        self._steps: list[dict[str, Any]] = []
        self._fired: list[dict[str, Any]] = []
        #: Per transition, in order: the rows of the kernel table that fired, as ``machine_step`` events said them.
        self.rows: list[list[dict[str, Any]]] = []

    def _sink(self, event: dict[str, Any]) -> None:
        event = dict(event)
        if event.get("machine") == "kernel":
            self._fired.append(event)
            return
        if event.get("instance"):
            event["instance"] = self._instances.setdefault(event["instance"], f"k{len(self._instances) + 1}")
        self._steps.append(event)

    def _patch(
        self, owner: Any, attr: str, name: str, describe: Callable[..., Any], answer: Callable[[Any], Any]
    ) -> None:
        if not hasattr(owner, attr):
            return
        original = getattr(owner, attr)
        setattr(owner, attr, self._calls.wrap(name, original, describe, answer))
        self._stack.callback(setattr, owner, attr, original)

    def __enter__(self) -> Tape:
        import mas.runtime.boundary.gov.plugin as gov_plugin
        import mas.runtime.state.accounting as accounting
        from mas.runtime.kernel import egress_gate, envelope, ingress_step
        from mas.runtime.kernel.orchestrator import RuntimeKernel
        from mas.runtime.machines.policy import PolicySet

        verdict = lambda r: getattr(r, "value", None) or getattr(getattr(r, "action", None), "value", r)  # noqa: E731
        closed = lambda ctx, **k: {"cid": ctx.correlation_id, "error": str(k.get("error"))}  # noqa: E731
        for mod in (egress_gate, ingress_step, envelope):
            self._patch(mod, "run_egress_authorize_envelope", "gov.judge_egress", _env, verdict)
            self._patch(mod, "run_ingress_validate_envelope", "gov.judge_ingress", _env, verdict)
            self._patch(mod, "close_envelope", "obs.close", closed, verdict)
        self._patch(ingress_step, "stop_if_passed", "pattern.passed", lambda *a, **k: {}, lambda r: r)
        self._patch(
            gov_plugin,
            "verify_hitl_resolve",
            "gov.verify_hitl",
            lambda plugin, req, ev: {"id": req.request_id, "res": ev.resolution},
            lambda r: r,
        )
        self._patch(
            PolicySet, "offer", "policy.offer", lambda self_, hook, facts: {"hook": hook, "facts": facts}, lambda r: r
        )
        self._patch(accounting, "start_turn_accounting", "account.turn", lambda config: {}, lambda r: r)
        self._patch(
            accounting,
            "record_usage",
            "account.usage",
            lambda config, usage, pricing, cid=0: {"usage": usage, "cid": cid},
            lambda r: r,
        )

        original = RuntimeKernel.transition
        tape = self

        def transition(kernel: Any, event: Any) -> Any:
            return tape._record(kernel, original, event)

        RuntimeKernel.transition = transition  # type: ignore[method-assign]
        self._stack.callback(setattr, RuntimeKernel, "transition", original)
        return self

    def __exit__(self, *exc: object) -> None:
        self._stack.close()

    def _wrap_pattern(self, kernel: Any) -> None:
        if getattr(kernel.plugin, "_cassette", False):
            return
        for method in ("handle_event", "on_steer", "evaluate_next"):
            if hasattr(kernel.plugin, method):
                self._patch(
                    kernel.plugin,
                    method,
                    f"pattern.{method}",
                    _pattern_args(method),
                    lambda r: [type(x).__name__ for x in r] if isinstance(r, list) else r,
                )
        kernel.plugin._cassette = True

    def _record(self, kernel: Any, original: Callable[[Any, Any], Any], event: Any) -> Any:
        from mas.runtime.machines import trace

        self._wrap_pattern(kernel)
        number = self._kernels.setdefault(id(kernel), len(self._kernels) + 1)
        self._calls.items.clear()
        self._steps.clear()
        self._fired = []
        own = not trace.enabled()
        old = trace.set_trace(True, sink=self._sink) if own else None
        error: BaseException | None = None
        result = None
        try:
            result = original(kernel, event)
        except BaseException as exc:  # noqa: BLE001  (recorded, then raised again)
            error = exc
        finally:
            if own:
                trace.set_trace(old)
        line = {
            "kernel": number,
            "event": plain(event),
            "commands": list(self._calls.items),
            "egress": [plain(s) for s in (result.egress if result is not None else [])],
            "raised": None if error is None else type(error).__name__,
            "ledger": ledger_of(kernel.run),
            "state": state_of(kernel.q),
            "mirrors": mirrors_of(kernel.q, kernel.run),
            "steps": list(self._steps),
        }
        self.cassette.lines.append(json.loads(json.dumps(line)))
        self.rows.append(self._fired)
        if error is not None:
            raise error
        return result


def path_for(directory: Path, nodeid: str) -> Path:
    """The file of the full cassette of one test (what ``record`` writes)."""
    return directory / (re.sub(r"[^A-Za-z0-9_.-]+", "_", nodeid) + ".jsonl")


def kept_file(directory: Path, nodeid: str) -> Path:
    """The file that keeps, as digests, the cassettes of every test of a module (what is committed)."""
    return directory / (nodeid.split("::", 1)[0].replace("/", "_").removesuffix(".py") + ".json")


def find(directory: Path, nodeid: str) -> Cassette | None:
    """The cassette of a test, whole or kept as digests; ``None`` when there is none."""
    whole = path_for(directory, nodeid)
    if whole.exists():
        return Cassette.load(whole.read_text(encoding="utf-8"))
    kept = kept_file(directory, nodeid)
    if kept.exists():
        lines = json.loads(kept.read_text(encoding="utf-8")).get(path_for(directory, nodeid).stem.split(".py_", 1)[-1])
        if lines is not None:
            cassette = Cassette()
            cassette.lines = lines
            return cassette
    return None


def main(argv: list[str] | None = None) -> int:
    """``python -m mas.testkit.machines.cassette DIR OUT [PATTERN...]``: keep, as digests, the cassettes of DIR whose
    test file name contains a pattern, one file per test module in OUT (what is committed; to see the values, record
    the old kernel in a directory and check against that)."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2:
        print(main.__doc__)
        return 2
    source, target, patterns = Path(args[0]), Path(args[1]), args[2:]
    target.mkdir(parents=True, exist_ok=True)
    modules: dict[str, dict[str, Any]] = {}
    for file in sorted(source.glob("*.jsonl")):
        if patterns and not any(p in file.name for p in patterns):
            continue
        module = file.name.split(".py_", 1)[0]
        test = file.name.split(".py_", 1)[1].removesuffix(".jsonl") if ".py_" in file.name else file.stem
        modules.setdefault(module, {})[test] = Cassette.load(file.read_text(encoding="utf-8")).hashed().lines
    for module, tests in modules.items():
        (target / f"{module}.json").write_text(
            json.dumps(tests, sort_keys=True, separators=(",", ":")), encoding="utf-8"
        )
    print(f"{sum(map(len, modules.values()))} cassettes of {len(modules)} modules kept in {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
