#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which agents a Control row attaches to."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mas.ctl.session.flavour_control.error import ControlError
from mas.runtime.spec.path_parser import parse_agent_target

_AGENT_ALIASES = frozenset({"$all", "$entry"})
_REMOVED_ALIASES = {
    "$delegates": "name the peers by group (a topology publishes groups such as leaves) or by id",
    "$not-entry": "name the agents by group (a topology publishes groups such as leaves) or by id",
}
_PATH_PREFIXES = ("agent.", "mas.", "app.", "workflow.", "agent:", "mas:", "app:", "workflow:")


def split_selector_parts(text: str) -> list[str]:
    """Comma-split a selector, ignoring commas inside ``[]`` (``.mas.agent[a],.mas.agent[b]``)."""
    parts: list[str] = []
    start = 0
    depth = 0
    for index, char in enumerate(text):
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
        elif char == "," and depth == 0:
            part = text[start:index].strip()
            if part:
                parts.append(part)
            start = index + 1
    part = text[start:].strip()
    if part:
        parts.append(part)
    return parts


def looks_like_agent_path(text: str) -> bool:
    """True when *text* is an ``--override`` agent path, not a bare id or ``$`` alias."""
    stripped = text.strip()
    if stripped.startswith(".") or "[" in stripped:
        return True
    lowered = stripped.lower()
    return lowered.startswith(_PATH_PREFIXES)


def parse_selector_path(text: str) -> tuple[bool, str | None]:
    try:
        return parse_agent_target(text)
    except ValueError as exc:
        raise ControlError(str(exc)) from exc


def path_picks_agent(selector: str, agent_id: str) -> bool | None:
    """True/False when *selector* is an ``--override`` agent path; None when it is a bare id."""
    text = selector.strip()
    if not looks_like_agent_path(text):
        return None
    wildcard, name = parse_selector_path(text)
    return True if wildcard else agent_id == name


def _outside(inner: Any, *, agent_id: str, entry_id: str, groups: Mapping[str, Sequence[str]] | None) -> bool:
    """``{not: inner}``: ``inner`` is ``$entry`` or group ids; a name that is neither is an error, not "everyone".

    ``{not: $entry}`` with no entry matches nobody, like ``$entry`` itself: an unknown entry is not a reason to
    attach a Control to every agent.
    """
    items = inner if isinstance(inner, list) else [inner]
    for item in items:
        if item == "$entry":
            if not entry_id:
                return False
        elif not (isinstance(item, str) and item in (groups or {})):
            raise ControlError(f"{{not: {item!r}}}: name $entry or a group id (a group of this MAS), not {item!r}")
    return not any(agent_matches(item, agent_id=agent_id, entry_id=entry_id, groups=groups) for item in items)


def agent_matches(
    selector: Any,
    *,
    agent_id: str,
    entry_id: str = "",
    groups: Mapping[str, Sequence[str]] | None = None,
) -> bool:
    """Whether ``selector`` includes ``agent_id``.

    Aliases: ``$all`` (default) and ``$entry``, the agent that receives the user request.
    Ids: one name or a list. Agent path: the same targeting as ``--override``
    (``.mas.agent[id]`` / ``.mas.agent[*]``). A count group id matches every copy.
    ``{not: $entry}`` / ``{not: <group id>}`` (or a list of them) is everyone the inner selector does not match.
    """
    if selector is None or (isinstance(selector, str) and selector == "$all"):
        return True
    if isinstance(selector, Mapping):
        if set(selector) != {"not"}:
            raise ControlError(f"a selector mapping is {{not: <selector>}}, got keys {sorted(selector)}")
        return _outside(selector["not"], agent_id=agent_id, entry_id=entry_id, groups=groups)
    if selector == "$entry":
        return bool(entry_id) and agent_id == entry_id
    if isinstance(selector, list):
        return any(agent_matches(item, agent_id=agent_id, entry_id=entry_id, groups=groups) for item in selector)
    text = str(selector)
    if text in _REMOVED_ALIASES:
        raise ControlError(f"{text} is removed: {_REMOVED_ALIASES[text]}")
    if text == "*":
        raise ControlError("Control agents '*' is not a selector; use $all or .mas.agent[*]")
    picked = path_picks_agent(text, agent_id)
    if picked is not None:
        if picked:
            return True
        _, name = parse_selector_path(text)
        return bool(name and groups and agent_id in list(groups.get(name) or ()))
    if groups and agent_id in list(groups.get(text) or ()):
        return True
    return agent_id == text


def parse_control_option(text: str) -> tuple[str, Any]:
    """``--control REF[@SELECTOR]`` as ``(ref, agents)``.

    SELECTOR is ``$all``, ``$entry``, agent ids, group ids,
    or the same agent path as ``--override`` (``.mas.agent[id]`` / ``.mas.agent[*]``).
    """
    ref, sep, selector = text.strip().rpartition("@")
    if not sep or not ref or "/" in selector or "\\" in selector or selector.endswith((".yaml", ".yml")):
        return text.strip(), None
    ids = split_selector_parts(selector)
    if not ids:
        raise ControlError(f"--control {text!r}: the selector after @ is empty")
    if any(item == "*" for item in ids):
        raise ControlError(f"--control {text!r}: '*' is not a selector; use $all or .mas.agent[*]")
    if len(ids) == 1 and ids[0] in _AGENT_ALIASES:
        return ref, ids[0]
    for item in ids:
        if item in _REMOVED_ALIASES:
            raise ControlError(f"--control {text!r}: {item} is removed: {_REMOVED_ALIASES[item]}")
    if any(item.startswith("$") for item in ids):
        raise ControlError(
            f"--control {text!r}: a selector is $all, $entry, "
            "agent ids, group ids, or the same agent path as --override (.mas.agent[id] / .mas.agent[*])"
        )
    for item in ids:
        if looks_like_agent_path(item):
            parse_selector_path(item)
    return ref, ids if len(ids) > 1 else ids[0]
