#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""JSON codec for plugin state maps. No pickle.

Encoding is unambiguous: a bare JSON object is always a ``dict`` with ``str`` keys
none of which starts with ``$``; every other shape is a one-key tagged object
(``$set``, ``$frozenset``, ``$tuple``, ``$pairs``, ``$float``). Decoding is driven by the
declared annotation, so a payload can never change the type of a field.

Decode never touches the live object: it validates the whole payload against the
annotations into temporaries (``decode_state``) and the caller applies them in place
(``apply_state``) only when every map decoded.
"""

from __future__ import annotations

import inspect
import math
import types
from dataclasses import MISSING, fields, is_dataclass
from typing import Any, Union, get_args, get_origin, get_type_hints

from mas.runtime.state.fields import PluginState, state_fields_of

_TAG_SET = "$set"
_TAG_FROZENSET = "$frozenset"
_TAG_TUPLE = "$tuple"
_TAG_PAIRS = "$pairs"
_TAG_FLOAT = "$float"

MAX_DEPTH = 32
MAX_NODES = 1_000_000

_checked: set[type] = set()
_SCALARS = (int, float, str, bool, type(None))


class UnsupportedStateTypeError(TypeError):
    """A ``state_field`` used a type or a rule the codec will not serialize."""


class StateCodecError(ValueError):
    """A checkpoint payload does not match the declared state types."""


# --- declaration ---------------------------------------------------------------------


def check_state_class(cls: type) -> None:
    """Raise at map declaration if a state field is not a supported type or rule."""
    if cls in _checked:
        return
    for klass in cls.__mro__:
        if (
            issubclass(klass, PluginState)
            and inspect.get_annotations(klass)
            and "__dataclass_fields__" not in vars(klass)
        ):
            raise UnsupportedStateTypeError(
                f"{klass.__name__} has fields but is not decorated with @dataclass: they would be ignored"
            )
    for fld in fields(cls):
        if fld.default is MISSING and fld.default_factory is MISSING:
            raise UnsupportedStateTypeError(
                f"{cls.__name__}.{fld.name} needs a default: a map is built bare to compare with its defaults"
            )
    _check_fields(cls, cls.__name__, set())
    _checked.add(cls)


def _check_fields(cls: type, label: str, visiting: set[type]) -> None:
    hints = get_type_hints(cls)
    owned = state_fields_of(cls) or fields(cls)
    for fld in owned:
        annotation = hints.get(fld.name)
        where = f"{label}.{fld.name}"
        if annotation is None or not _annotation_supported(annotation, where, visiting):
            raise UnsupportedStateTypeError(f"{where} has unsupported state type {annotation!r}")
        merge = fld.metadata.get("merge") or "replace"
        if merge == "union" and not _is_collection(annotation, (set, frozenset, dict)):
            raise UnsupportedStateTypeError(
                f"{where} merge='union' requires set, frozenset or dict, got {annotation!r}"
            )
        if merge == "max" and not _is_number(annotation):
            raise UnsupportedStateTypeError(f"{where} merge='max' requires int or float, got {annotation!r}")


def _is_collection(annotation: Any, origins: tuple[type, ...]) -> bool:
    return get_origin(annotation) in origins


def _is_number(annotation: Any) -> bool:
    if annotation in (int, float):
        return True
    if get_origin(annotation) in (Union, types.UnionType):
        members = [arg for arg in get_args(annotation) if arg is not type(None)]
        return bool(members) and all(arg in (int, float) for arg in members)
    return False


def _annotation_supported(annotation: Any, where: str, visiting: set[type]) -> bool:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, types.UnionType):
        return all(_annotation_supported(arg, where, visiting) for arg in args)
    if origin in (list, set, frozenset):
        return len(args) == 1 and _annotation_supported(args[0], where, visiting)
    if origin is tuple:
        if not args or args == ((),):
            return False
        if args[-1] is Ellipsis:
            return len(args) == 2 and _annotation_supported(args[0], where, visiting)
        return all(_annotation_supported(arg, where, visiting) for arg in args)
    if origin is dict:
        return (
            len(args) == 2
            and _hashable_annotation(args[0])
            and _annotation_supported(args[0], where, visiting)
            and _annotation_supported(args[1], where, visiting)
        )
    if origin is not None:
        return False
    if annotation in _SCALARS:
        return True
    if isinstance(annotation, type) and is_dataclass(annotation):
        if annotation in visiting:
            return False
        for fld in fields(annotation):
            if fld.default is MISSING and fld.default_factory is MISSING:
                raise UnsupportedStateTypeError(f"{where}: nested {annotation.__name__}.{fld.name} needs a default")
        _check_fields(annotation, f"{where}<{annotation.__name__}>", visiting | {annotation})
        return True
    return False


def _hashable_annotation(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        return all(_hashable_annotation(arg) for arg in get_args(annotation))
    if origin in (list, set, dict):
        return False
    return not (isinstance(annotation, type) and is_dataclass(annotation))


# --- encode --------------------------------------------------------------------------


def encode_state(obj: Any) -> dict[str, Any]:
    """The JSON-ready payload of the state fields of *obj*. Pure: same state, same bytes.

    Refuses (``StateCodecError``) what ``decode_state`` would refuse for size or depth, so a
    payload that cannot be loaded is never written.
    """
    ctx = _Ctx()
    return {fld.name: _encode(getattr(obj, fld.name), ctx, 0) for fld in state_fields_of(obj)}


def is_default_state(obj: Any) -> bool:
    """True when every state field equals a fresh instance of the same class."""
    blank = type(obj)()
    return all(getattr(obj, fld.name) == getattr(blank, fld.name) for fld in state_fields_of(obj))


def _encode(value: Any, ctx: _Ctx, depth: int) -> Any:
    # One node per value, children one level deeper: the same count ``_decode`` keeps.
    ctx.nodes += 1
    if depth > MAX_DEPTH:
        raise StateCodecError(f"nesting deeper than {MAX_DEPTH}")
    if ctx.nodes > MAX_NODES:
        raise StateCodecError(f"more than {MAX_NODES} values")
    kind = type(value)
    if value is None or kind in (bool, str, int):
        return value
    if kind is float:
        if math.isfinite(value):
            return value
        return {_TAG_FLOAT: "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")}
    # Each collection is read through one builtin copy: a writer thread cannot make the
    # iteration fail half way (consistency is per collection, not across collections).
    if isinstance(value, (set, frozenset)):
        tag = _TAG_FROZENSET if isinstance(value, frozenset) else _TAG_SET
        return {tag: _sorted([_encode(item, ctx, depth + 1) for item in list(value)])}
    if isinstance(value, tuple):
        return {_TAG_TUPLE: [_encode(item, ctx, depth + 1) for item in value]}
    if isinstance(value, list):
        return [_encode(item, ctx, depth + 1) for item in list(value)]
    if isinstance(value, dict):
        items = list(value.items())
        if all(isinstance(key, str) and not key.startswith("$") for key, _ in items):
            out: dict[str, Any] = {}
            for key, item in items:
                ctx.nodes += 1  # the key is a node of its own when decoding
                out[key] = _encode(item, ctx, depth + 1)
            return out
        return {
            _TAG_PAIRS: _sorted([[_encode(key, ctx, depth + 1), _encode(item, ctx, depth + 1)] for key, item in items])
        }
    if is_dataclass(value) and not isinstance(value, type):
        owned = state_fields_of(value) or fields(value)
        return {fld.name: _encode(getattr(value, fld.name), ctx, depth + 1) for fld in owned}
    raise UnsupportedStateTypeError(f"cannot encode state value of type {kind.__name__}")


def _sorted(items: list[Any]) -> list[Any]:
    return sorted(items, key=repr)


# --- decode (into temporaries) -------------------------------------------------------


class _Ctx:
    __slots__ = ("nodes", "unknown")

    def __init__(self) -> None:
        self.nodes = 0
        self.unknown: list[str] = []


def decode_state(obj: Any, payload: Any, *, in_process: bool) -> tuple[dict[str, Any], list[str]]:
    """Validate *payload* against the state fields of *obj*; return ``(values, unknown)``.

    ``values`` maps a field name to its decoded value (after the load merge rule); the
    live object is not modified. A field absent from the payload is left as the owner
    has it. Cumulative fields are skipped on an in-process backtrack. ``unknown`` lists
    payload keys (nested ones as ``field.key``) that are not state fields (not applied).
    """
    if not isinstance(payload, dict):
        raise StateCodecError(f"expected an object, got {type(payload).__name__}")
    hints = get_type_hints(type(obj))
    ctx = _Ctx()
    declared = {fld.name: fld for fld in state_fields_of(obj)}
    values: dict[str, Any] = {}
    for name, fld in declared.items():
        if name not in payload:
            continue
        if in_process and fld.metadata.get("cumulative"):
            continue
        incoming = _decode(payload[name], hints[name], ctx, 0, name)
        if not in_process:
            incoming = _merge(fld.metadata.get("merge") or "replace", getattr(obj, name), incoming, name)
        values[name] = incoming
    return values, [key for key in payload if key not in declared] + ctx.unknown


def apply_state(obj: Any, values: dict[str, Any]) -> None:
    """Write decoded values onto *obj*. Collection identity is kept."""
    for name, incoming in values.items():
        _assign_in_place(obj, name, incoming)


def restore_state(obj: Any, payload: Any, *, in_process: bool) -> list[str]:
    """Decode then apply one map. Returns the unknown payload keys."""
    values, unknown = decode_state(obj, payload, in_process=in_process)
    apply_state(obj, values)
    return unknown


def _err(path: str, message: str) -> StateCodecError:
    return StateCodecError(f"{path}: {message}")


def _tagged(payload: Any, tag: str, path: str) -> Any:
    if not isinstance(payload, dict) or len(payload) != 1 or tag not in payload:
        raise _err(path, f"expected {{{tag!r}: ...}}, got {type(payload).__name__}")
    return payload[tag]


def _decode(payload: Any, annotation: Any, ctx: _Ctx, depth: int, path: str) -> Any:
    if depth > MAX_DEPTH:
        raise _err(path, f"nesting deeper than {MAX_DEPTH}")
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, types.UnionType):
        reasons: list[str] = []
        for member in args:
            nodes, unknown = ctx.nodes, len(ctx.unknown)
            try:
                return _decode(payload, member, ctx, depth, path)
            except StateCodecError as exc:
                ctx.nodes = nodes  # a member that did not match does not count
                del ctx.unknown[unknown:]
                reasons.append(str(exc))
        raise _err(path, f"matches no member of {annotation!r} ({'; '.join(reasons)})")
    ctx.nodes += 1
    if ctx.nodes > MAX_NODES:
        raise _err(path, f"more than {MAX_NODES} values")
    if annotation is type(None):
        if payload is not None:
            raise _err(path, f"expected null, got {type(payload).__name__}")
        return None
    if annotation is bool:
        if type(payload) is not bool:
            raise _err(path, f"expected bool, got {type(payload).__name__}")
        return payload
    if annotation is int:
        if type(payload) is not int:
            raise _err(path, f"expected int, got {type(payload).__name__}")
        return payload
    if annotation is float:
        return _decode_float(payload, path)
    if annotation is str:
        if not isinstance(payload, str):
            raise _err(path, f"expected str, got {type(payload).__name__}")
        return payload
    if origin is list:
        if not isinstance(payload, list):
            raise _err(path, f"expected list, got {type(payload).__name__}")
        return [_decode(item, args[0], ctx, depth + 1, f"{path}[{i}]") for i, item in enumerate(payload)]
    if origin in (set, frozenset):
        tag = _TAG_FROZENSET if origin is frozenset else _TAG_SET
        raw = _list_of(_tagged(payload, tag, path), path)
        return origin(
            _hashable(_decode(item, args[0], ctx, depth + 1, f"{path}[{i}]"), path) for i, item in enumerate(raw)
        )
    if origin is tuple:
        raw = _list_of(_tagged(payload, _TAG_TUPLE, path), path)
        if args[-1] is Ellipsis:
            return tuple(_decode(item, args[0], ctx, depth + 1, f"{path}[{i}]") for i, item in enumerate(raw))
        if len(raw) != len(args):
            raise _err(path, f"expected {len(args)} items, got {len(raw)}")
        return tuple(
            _decode(item, arg, ctx, depth + 1, f"{path}[{i}]")
            for i, (item, arg) in enumerate(zip(raw, args, strict=True))
        )
    if origin is dict:
        return _decode_dict(payload, args[0], args[1], ctx, depth, path)
    if isinstance(annotation, type) and is_dataclass(annotation):
        return _decode_dataclass(payload, annotation, ctx, depth, path)
    raise _err(path, f"unsupported annotation {annotation!r}")


def _list_of(raw: Any, path: str) -> list[Any]:
    if not isinstance(raw, list):
        raise _err(path, f"expected a list, got {type(raw).__name__}")
    return raw


def _hashable(value: Any, path: str) -> Any:
    try:
        hash(value)
    except TypeError:
        raise _err(path, "unhashable value") from None
    return value


def _decode_float(payload: Any, path: str) -> float:
    if isinstance(payload, dict):
        word = _tagged(payload, _TAG_FLOAT, path)
        if word not in ("nan", "inf", "-inf"):
            raise _err(path, f"bad {_TAG_FLOAT} value {word!r}")
        return float(word)
    if type(payload) not in (int, float):
        raise _err(path, f"expected float, got {type(payload).__name__}")
    try:
        value = float(payload)
    except OverflowError:
        raise _err(path, "number too large for a float") from None
    if not math.isfinite(value):
        raise _err(path, "non-finite float must use the tagged form")
    return value


def _decode_dict(payload: Any, key_t: Any, val_t: Any, ctx: _Ctx, depth: int, path: str) -> dict[Any, Any]:
    if not isinstance(payload, dict):
        raise _err(path, f"expected object, got {type(payload).__name__}")
    if len(payload) == 1 and _TAG_PAIRS in payload:
        pairs = _list_of(payload[_TAG_PAIRS], path)
        out: dict[Any, Any] = {}
        for i, pair in enumerate(pairs):
            if not isinstance(pair, list) or len(pair) != 2:
                raise _err(f"{path}[{i}]", "expected a [key, value] pair")
            key = _hashable(_decode(pair[0], key_t, ctx, depth + 1, f"{path}[{i}].key"), f"{path}[{i}].key")
            out[key] = _decode(pair[1], val_t, ctx, depth + 1, f"{path}[{i}].value")
        return out
    out = {}
    for key, item in payload.items():
        if key.startswith("$"):
            raise _err(path, f"key {key!r} is a reserved tag, not data")
        decoded_key = _decode(key, key_t, ctx, depth + 1, f"{path}.{key}")
        out[decoded_key] = _decode(item, val_t, ctx, depth + 1, f"{path}.{key}")
    return out


def _decode_dataclass(payload: Any, cls: type, ctx: _Ctx, depth: int, path: str) -> Any:
    if not isinstance(payload, dict):
        raise _err(path, f"expected object, got {type(payload).__name__}")
    hints = get_type_hints(cls)
    owned = {fld.name for fld in (state_fields_of(cls) or fields(cls))}
    # A field a newer version added is dropped with a warning, like one on the map itself.
    ctx.unknown.extend(f"{path}.{key}" for key in sorted(key for key in payload if key not in owned))
    inst = cls()
    for name in owned:
        if name in payload:
            setattr(inst, name, _decode(payload[name], hints[name], ctx, depth + 1, f"{path}.{name}"))
    return inst


def _merge(rule: str, host: Any, loaded: Any, path: str) -> Any:
    if rule == "union":
        if isinstance(host, (set, frozenset)):
            return type(host)(host | loaded)
        merged = dict(host)
        merged.update(loaded)  # the checkpoint's value wins on a shared key
        return merged
    if rule == "max":
        if host is None:
            return loaded
        if loaded is None or math.isnan(loaded):
            return host  # NaN is the lowest: it never replaces a number (a NaN host loses to any loaded number below)
        return host if host >= loaded else loaded
    return loaded


def _assign_in_place(obj: Any, name: str, incoming: Any) -> None:
    current = getattr(obj, name)
    if isinstance(current, dict) and isinstance(incoming, dict):
        current.clear()
        current.update(incoming)
        return
    if isinstance(current, set) and isinstance(incoming, set):
        current.clear()
        current.update(incoming)
        return
    if isinstance(current, list) and isinstance(incoming, list):
        current[:] = incoming
        return
    if is_dataclass(current) and is_dataclass(incoming) and type(current) is type(incoming):
        for fld in state_fields_of(current) or fields(type(current)):
            _assign_in_place(current, fld.name, getattr(incoming, fld.name))
        return
    setattr(obj, name, incoming)
