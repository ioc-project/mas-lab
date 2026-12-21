#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The resource probe conformance kit.

A resource probe says how much memory and CPU time the process, and the children it ran, have used. It answers a
flat dict of non-negative numbers under the four names of the contract, or ``{}`` where the host gives none; it never
raises for a missing number and never makes one up. A peak never goes down between two reads, the dict is the
caller's own, a capability it declares ``False`` is absent from it, and the ``sys_stats`` record of a run's end is
there exactly when the numbers are. Run the kit from the command line, ``mas-ctl verify --plugin resource_probe
standard``, or in pytest::

    class TestMyProbe(ResourceProbeConformance):
        plugin_class = MyProbe
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

import jsonschema
from mas.runtime.contracts.resource_probe import CAPABILITY_KEYS, CAPABILITY_NAMES, USAGE_KEYS
from mas.testkit.contracts.base import (
    Conformance,
    Kit,
    make_registry,
    params_examples,
    params_valid,
    refuses_unknown_param,
)

INVARIANTS, invariant = make_registry()

_PEAKS = ("rss_peak_mb", "children_rss_peak_mb", "cpu_s", "children_cpu_s")  # none of these goes down


@dataclass
class ResourceProbeSubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        return params_examples(self.schema(), self.params)

    def build(self, params: Mapping[str, Any]) -> Any:
        return self.cls().from_spec(dict(params))


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


@invariant(
    "RP-01", "It declares a valid JSON Schema for an object, its examples fit, and it declares its capabilities."
)
def _declares(s: ResourceProbeSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert params_valid(schema, params), f"its own example {params} is refused by its PARAMS_SCHEMA"
        caps = s.build(params).CAPABILITIES
        assert set(caps) == set(CAPABILITY_NAMES), f"CAPABILITIES names {sorted(caps)}, not {sorted(CAPABILITY_NAMES)}"
        assert all(isinstance(v, bool) for v in caps.values()), "a capability is not a plain bool"


invariant("RP-02", "The schema refuses a parameter the probe does not read, so a misspelled one is never ignored.")(
    refuses_unknown_param
)


@invariant(
    "RP-03",
    "usage() answers {} or a dict of the contract's names whose values are finite, non-negative numbers (JSON), "
    "and never raises.",
)
def _usage_shape(s: ResourceProbeSubject) -> None:
    for params in s.examples():
        probe = s.build(params)
        for _ in range(2):
            reading = probe.usage()
            assert isinstance(reading, dict), f"usage() answered {type(reading).__name__}, not a dict"
            assert set(reading) <= set(USAGE_KEYS), f"usage() names {sorted(set(reading) - set(USAGE_KEYS))}"
            bad = {k: v for k, v in reading.items() if not _number(v)}
            assert not bad, f"usage() holds values that are not finite non-negative numbers: {bad}"
            assert json.loads(json.dumps(reading)) == reading, "usage() is not JSON"


@invariant("RP-04", "A capability the probe declares False is absent from usage().")
def _capabilities_are_honest(s: ResourceProbeSubject) -> None:
    for params in s.examples():
        probe = s.build(params)
        reading = probe.usage()
        for name, held in probe.CAPABILITIES.items():
            if not held:
                present = sorted(set(CAPABILITY_KEYS[name]) & set(reading))
                assert not present, f"it declares {name} False and still reports {present}"


@invariant(
    "RP-05", "A peak does not go down between two reads (a process only has more memory and CPU time behind it)."
)
def _peaks_do_not_fall(s: ResourceProbeSubject) -> None:
    for params in s.examples():
        probe = s.build(params)
        first = probe.usage()
        _ = bytearray(1 << 20)  # something to count
        second = probe.usage()
        for key in _PEAKS:
            if key in first and key in second:
                assert second[key] >= first[key], f"{key} went down: {first[key]} then {second[key]}"


@invariant("RP-06", "The dict is the caller's own: changing it changes nothing in the next reading.")
def _own_copy(s: ResourceProbeSubject) -> None:
    for params in s.examples():
        probe = s.build(params)
        reading = probe.usage()
        if not reading:
            continue
        before = dict(reading)
        for key in list(reading):
            reading[key] = -1.0
        reading["__extra__"] = 1.0
        again = probe.usage()
        assert "__extra__" not in again and all(_number(v) for v in again.values()), "a reading is shared"
        assert set(again) == set(before), "the keys changed because the caller changed a reading"


@invariant(
    "RP-07",
    "sys_stats() is None exactly when usage() is empty, and else the record {kind: sys_stats, agent_id, ts, stats} "
    "with the agent id asked and the numbers of usage().",
)
def _sys_stats_record(s: ResourceProbeSubject) -> None:
    for params in s.examples():
        probe = s.build(params)
        record = probe.sys_stats("kit-agent")
        if not probe.usage():
            assert record is None, "a record is made up where there are no numbers"
            continue
        assert record is not None, "no record where the probe has numbers"
        assert record["kind"] == "sys_stats" and record["agent_id"] == "kit-agent", record
        assert isinstance(record["ts"], int) and record["ts"] > 0, f"ts is {record['ts']!r}, not epoch milliseconds"
        stats = record["stats"]
        assert stats and set(stats) <= set(USAGE_KEYS) and all(_number(v) for v in stats.values()), stats
        assert json.loads(json.dumps(record)) == record, "the record is not JSON"


class FixedResourceProbe:
    """The fake: it answers the numbers it was given (a mapping of the contract's names), or none at all."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"numbers": {"type": "object"}},
        "examples": [{}, {"numbers": {"rss_peak_mb": 12.5, "cpu_s": 1.0}}],
    }
    CAPABILITIES: ClassVar[Mapping[str, bool]] = {"memory": True, "cpu": True, "children": False}

    def __init__(self, numbers: Mapping[str, float] | None = None) -> None:
        self.numbers = dict(numbers or {})

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> FixedResourceProbe:
        return cls(params.get("numbers"))

    def usage(self) -> dict[str, float]:
        return dict(self.numbers)

    def sys_stats(self, agent_id: str = "mas") -> dict[str, Any] | None:
        return {"kind": "sys_stats", "agent_id": agent_id, "ts": 1, "stats": self.usage()} if self.numbers else None


def subject_for(cls: type, plugin_name: str, params: dict) -> ResourceProbeSubject:
    return ResourceProbeSubject(lambda: cls, plugin_name, params or None)


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class ResourceProbeConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> ResourceProbeSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return ResourceProbeSubject(lambda: cls, self.plugin_name or cls.__name__)
