#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The state codec on hostile and awkward input. Every payload goes through json."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.runtime.state import PluginState, StateCodecError, StateRegistry, UnsupportedStateTypeError, codec, state_field


@dataclass
class Leaf:
    tags: set[str] = field(default_factory=set)
    when: float = 0.0


@dataclass
class Toy(PluginState):
    d: dict[str, int] = state_field(default_factory=dict)
    lst: list[str] = state_field(default_factory=list)
    either: int | str = state_field(0)
    ratio: float = state_field(0.0)
    fixed: tuple[str, int] = state_field(default_factory=lambda: ("", 0))
    leaf: Leaf = state_field(default_factory=Leaf)
    keyed: dict[tuple[str, str], int] = state_field(default_factory=dict)
    deep: list[Any] = field(default_factory=list)


@dataclass
class Other(PluginState):
    n: int = state_field(0)


def _wire(blob: Any) -> Any:
    """What a checkpoint file does to a payload (strict JSON: no NaN)."""
    return json.loads(json.dumps(blob, allow_nan=False))


def _registry() -> tuple[StateRegistry, Toy, Other]:
    registry = StateRegistry()
    toy, other = Toy(d={"a": 1}, lst=["x"]), Other(n=5)
    registry.declare("toy", toy, owner="t", kind="governance")
    registry.declare("other", other, owner="t", kind="governance")
    return registry, toy, other


def test_keys_that_look_like_tags_round_trip_as_data() -> None:
    registry, toy, _ = _registry()
    toy.d.update({"$set": 1, "$tuple": 2, "$pairs": 3, "$float": 4})
    toy.leaf.tags.add("$frozenset")
    blob = _wire(registry.snapshot())
    toy.d.clear()
    toy.leaf.tags.clear()
    registry.restore(blob, in_process=False)
    assert toy.d == {"a": 1, "$set": 1, "$tuple": 2, "$pairs": 3, "$float": 4}
    assert toy.leaf.tags == {"$frozenset"}


@pytest.mark.parametrize(
    ("field_name", "bad", "needle"),
    [
        ("d", [1, 2], "expected object"),
        ("d", None, "expected object"),
        ("d", {"$set": [1]}, "reserved tag"),
        ("d", {"k": "v"}, "expected int"),
        ("lst", "abc", "expected list"),
        ("lst", 5, "expected list"),
        ("lst", [1], "expected str"),
        ("either", [1], "matches no member"),
        ("ratio", True, "expected float"),
        ("ratio", {"$float": "wat"}, "bad $float"),
        ("fixed", {"$tuple": ["a"]}, "expected 2 items"),
        ("leaf", "garbage", "expected object"),
        ("keyed", {"$pairs": [[{"$tuple": ["a", "b"]}, 1], [{"$tuple": ["a"]}, 2]]}, "expected 2 items"),
    ],
)
def test_a_hostile_blob_is_refused_naming_map_and_field_and_nothing_is_applied(
    field_name: str, bad: Any, needle: str
) -> None:
    registry, toy, other = _registry()
    valid_first = {"other": {"n": 99}}  # decodes fine; must not be applied when a later map fails
    held = toy.d
    with pytest.raises(StateCodecError, match=rf"map 'toy': {field_name}") as err:
        registry.restore(_wire({**valid_first, "toy": {"d": {"z": 9}, field_name: bad}}), in_process=False)
    assert needle in str(err.value)
    assert other.n == 5 and toy.d == {"a": 1} and toy.d is held


def test_a_non_object_map_blob_is_refused_not_reset_to_defaults() -> None:
    registry, toy, _ = _registry()
    with pytest.raises(StateCodecError, match="map 'toy'"):
        registry.restore({"toy": "garbage"}, in_process=False)
    assert toy.d == {"a": 1}


def test_a_map_or_field_absent_from_the_payload_is_left_as_the_owner_has_it() -> None:
    registry, toy, other = _registry()
    registry.restore({"other": {"n": 8}}, in_process=False)
    assert other.n == 8 and toy.lst == ["x"]
    registry.restore({"toy": {"lst": ["y"]}}, in_process=False)
    assert toy.lst == ["y"] and toy.d == {"a": 1} and other.n == 8


def test_an_unknown_field_is_warned_once_and_not_applied(caplog: pytest.LogCaptureFixture) -> None:
    registry, toy, _ = _registry()
    with caplog.at_level(logging.WARNING, logger="mas.runtime.state"):
        registry.restore({"toy": {"lst": ["y"], "ghost": 1}}, in_process=False)
        registry.restore({"toy": {"ghost": 2}}, in_process=False)
    assert toy.lst == ["y"] and "ghost" not in vars(toy)
    assert caplog.text.count("ghost") == 1


def test_union_floats_tuples_and_nested_types_round_trip_through_strict_json() -> None:
    registry, toy, _ = _registry()
    toy.either = "text"
    toy.ratio = math.inf
    toy.fixed = ("k", 3)
    toy.leaf = Leaf(tags={"a", "b"}, when=1.7e9)
    toy.keyed = {("a", "b"): 1}
    blob = _wire(registry.snapshot())
    assert registry.snapshot() == registry.snapshot()  # no clock in the bytes
    fresh_registry, fresh, _ = _registry()
    fresh_registry.restore(blob, in_process=False)
    assert (fresh.either, fresh.ratio, fresh.fixed, fresh.keyed) == ("text", math.inf, ("k", 3), {("a", "b"): 1})
    assert fresh.leaf == Leaf(tags={"a", "b"}, when=1.7e9)
    toy.either, toy.ratio = 7, math.nan
    fresh_registry.restore(_wire(registry.snapshot()), in_process=False)
    assert fresh.either == 7 and math.isnan(fresh.ratio)


def test_a_payload_over_the_depth_or_size_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    @dataclass
    class Nest(PluginState):
        tree: list[list[list[int]]] = state_field(default_factory=list)

    registry = StateRegistry()
    registry.declare("nest", Nest(), owner="t", kind="governance")
    monkeypatch.setattr(codec, "MAX_DEPTH", 3)
    registry.restore({"nest": {"tree": [[[1]]]}}, in_process=False)
    monkeypatch.setattr(codec, "MAX_DEPTH", 2)
    with pytest.raises(StateCodecError, match="map 'nest': tree.*nesting deeper"):
        registry.restore({"nest": {"tree": [[[1]]]}}, in_process=False)
    monkeypatch.setattr(codec, "MAX_DEPTH", 32)
    monkeypatch.setattr(codec, "MAX_NODES", 3)
    with pytest.raises(StateCodecError, match="more than 3 values"):
        registry.restore({"nest": {"tree": [[[1, 2, 3, 4]]]}}, in_process=False)


def test_a_merge_rule_the_annotation_cannot_honour_is_refused_at_declaration() -> None:
    @dataclass
    class UnionOnList(PluginState):
        items: list[int] = state_field(default_factory=list, merge="union")

    @dataclass
    class MaxOnDict(PluginState):
        seen: dict[str, int] = state_field(default_factory=dict, merge="max")

    @dataclass
    class BadNested(PluginState):
        leaf: BadLeaf = state_field(default_factory=lambda: BadLeaf())

    registry = StateRegistry()
    with pytest.raises(UnsupportedStateTypeError, match="UnionOnList.items merge='union'"):
        registry.declare("a", UnionOnList(), owner="t", kind="governance")
    with pytest.raises(UnsupportedStateTypeError, match="MaxOnDict.seen merge='max'"):
        registry.declare("b", MaxOnDict(), owner="t", kind="governance")
    with pytest.raises(UnsupportedStateTypeError, match=r"BadNested\.leaf<BadLeaf>\.blob"):
        registry.declare("c", BadNested(), owner="t", kind="governance")


@dataclass
class BadLeaf:
    blob: bytes = b""


def test_a_view_cannot_reach_a_mutable_value_of_the_owner() -> None:
    registry, toy, _ = _registry()
    toy.leaf.tags.add("a")
    view = registry.view("toy")
    with pytest.raises(AttributeError):
        view.leaf.tags.add("b")
    with pytest.raises(AttributeError):
        view.leaf.when = 1.0
    with pytest.raises(TypeError):
        view.d["a"] = 2
    assert toy.leaf.tags == {"a"} and toy.d == {"a": 1}
    assert view.leaf.tags == {"a"} and view.d["a"] == 1 and list(view.lst) == ["x"]


def test_the_encoder_refuses_what_the_decoder_would_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    registry, toy, _ = _registry()
    toy.d = {f"k{i}": i for i in range(5)}
    monkeypatch.setattr(codec, "MAX_NODES", 4)
    with pytest.raises(StateCodecError, match=r"map 'toy': more than 4 values"):
        registry.snapshot()
    monkeypatch.setattr(codec, "MAX_NODES", 1_000_000)
    monkeypatch.setattr(codec, "MAX_DEPTH", 1)
    toy.d = {}
    registry.snapshot()  # shallow enough
    toy.keyed = {("a", "b"): 1}
    with pytest.raises(StateCodecError, match=r"map 'toy': nesting deeper than 1"):
        registry.snapshot()


def test_a_number_too_large_for_a_float_is_a_codec_error() -> None:
    registry, toy, _ = _registry()
    with pytest.raises(StateCodecError, match=r"map 'toy': ratio"):
        registry.restore(_wire({"toy": {"ratio": 10**400}}), in_process=False)
    assert toy.ratio == 0.0


def test_a_checkpoint_that_was_written_can_be_loaded_at_every_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    for cap in range(1, 60):
        registry, toy, _ = _registry()
        toy.d = {"a": 1, "b": 2}
        toy.lst = ["x", "y"]
        toy.keyed = {("p", "q"): 1}
        toy.leaf.tags = {"t"}
        toy.fixed = ("s", 3)
        monkeypatch.setattr(codec, "MAX_NODES", cap)
        try:
            blob = _wire(registry.snapshot())
        except StateCodecError:
            continue
        registry.restore(blob, in_process=False)  # a payload the encoder wrote must load


def test_a_field_a_newer_version_added_to_a_nested_dataclass_is_dropped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry, toy, _ = _registry()
    registry.restore({"toy": {"leaf": {"tags": {"$set": ["t"]}, "extra": 1}}}, in_process=False)
    assert toy.leaf.tags == {"t"}
    assert "leaf.extra" in caplog.text


def test_a_union_member_that_does_not_match_does_not_use_up_the_size_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry, toy, _ = _registry()
    monkeypatch.setattr(codec, "MAX_NODES", 1)
    registry.restore({"toy": {"either": "text"}}, in_process=False)  # int fails, str matches: one value
    assert toy.either == "text"


@dataclass
class _Required(PluginState):
    n: int = state_field()


def test_a_map_with_a_required_field_is_refused_at_declaration() -> None:
    with pytest.raises(UnsupportedStateTypeError, match=r"_Required\.n needs a default"):
        StateRegistry().declare("r", _Required(n=1), owner="t", kind="governance")


class _Undecorated(Other):
    extra: int = state_field(0)


def test_a_subclass_without_dataclass_is_refused_not_silently_dropped() -> None:
    with pytest.raises(UnsupportedStateTypeError, match="_Undecorated.*not decorated with @dataclass"):
        StateRegistry().declare("u", _Undecorated(), owner="t", kind="governance")


@dataclass
class _Merge(PluginState):
    by_key: dict[str, int] = state_field(default_factory=dict, merge="union")
    high: float = state_field(0.0, merge="max")


def test_union_on_a_dict_takes_the_checkpoint_value_on_a_shared_key() -> None:
    registry = StateRegistry()
    host = _Merge(by_key={"a": 1, "b": 2})
    registry.declare("m", host, owner="t", kind="governance")
    registry.restore({"m": {"by_key": {"b": 20, "c": 30}}}, in_process=False)
    assert host.by_key == {"a": 1, "b": 20, "c": 30}


@pytest.mark.parametrize(
    ("host_value", "loaded", "expected"),
    [(5.0, "nan", 5.0), (math.nan, 3.0, 3.0), (2.0, 3.0, 3.0), (7.0, 3.0, 7.0)],
)
def test_max_merge_treats_nan_as_the_lowest(host_value: float, loaded: str | float, expected: float) -> None:
    registry = StateRegistry()
    host = _Merge(high=host_value)
    registry.declare("m", host, owner="t", kind="governance")
    blob = {"high": {"$float": "nan"} if loaded == "nan" else loaded}
    registry.restore({"m": blob}, in_process=False)
    assert host.high == expected
