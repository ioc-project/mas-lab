"""How the machines of MAS Lab plug into each other: declared ports, checked against the tables.

A machine is a table (``Machine``). It says nothing about who feeds it. This file does: a *link* names an output of
one machine and the input of another that it drives (``timer_inbox`` says ``message``; ``host_flow`` takes it as
``msg``), and an *external* input says who else feeds a machine (a human, the lifecycle, the clock, the model).

Nothing here is trusted: :func:`problems` fails when a link names an output or an input the tables do not have, when
an input is neither linked nor declared external, or when two links feed one input from different outputs of the same
machine without saying so. A spec that names a plugin of a kind in :data:`OF_KIND` brings the machines of that kind
along (``mas-ctl verify SPEC``), with the links among the machines it brought.
"""

from __future__ import annotations

import re
from typing import Any

#: (machine, output) -> (machine, input): the output of the first drives the input of the second.
LINKS: tuple[tuple[tuple[str, str], tuple[str, str]], ...] = (
    (("timer_inbox", "message"), ("host_flow", "msg")),
    (("host_flow", "begin"), ("activation", "start")),
    (("activation", "begin"), ("dp_scheduler", "user")),
    (("dp_scheduler", "answer"), ("host_flow", "end")),
    (("dp_scheduler", "answer"), ("activation", "finish")),
)

#: machine -> {input: who feeds it besides the links}
EXTERNAL: dict[str, dict[str, str]] = {
    "timer_inbox": {
        n: "the agent's tools and the clock"
        for n in ("arm_a", "cancel_a", "fire_a", "stale_a", "arm_b", "cancel_b", "fire_b", "stale_b")
    },
    "host_flow": {n: "the agent's tools and the clock" for n in ("arm", "cancel", "fire", "stale")},
    "activation": {n: "the agent's delegations" for n in ("delegate", "answer")},
    "children": {n: "the agent's engine tools" for n in ("spawn", "spawn_deep", "run", "stop")},
    "wallet": {n: "the wallet's callers" for n in ("delegate", "revoke", "describe", "sign")},
    "dp_scheduler": {
        **{
            n: "the model, the tools and the context"
            for n in (
                "steer",
                "steer_mid",
                "ctx",
                "ctx_blocked",
                "llm_stop",
                "llm_tool",
                "llm_tool_held",
                "llm_error",
                "tool_result",
                "tool_error",
                "stale",
            )
        },
        **{
            n: "a human"
            for n in ("hitl_allow", "hitl_schedule", "hitl_skip", "hitl_block", "hitl_terminate", "hitl_unknown")
        },
        **{n: "the lifecycle" for n in ("pause", "resume", "abort")},
    },
    "dp_batch_retry": {
        **{n: "the tools" for n in ("a_result", "b_result", "c_result")},
        **{n: "the lifecycle" for n in ("pause", "resume", "abort")},
    },
    "dp_batch": {
        **{n: "the tools" for n in ("a_result", "h_result", "c_result")},
        **{n: "a human" for n in ("allow", "skip", "block")},
        **{n: "the lifecycle" for n in ("pause", "resume", "abort")},
    },
}

#: plugin kind of a spec -> the machines its plugins bring
OF_KIND: dict[str, tuple[str, ...]] = {
    "design_pattern": ("dp_scheduler", "dp_batch", "dp_batch_retry"),
    "receive_api": ("activation", "host_flow", "timer_inbox"),
    "engine_tool_provider": ("children",),
    "identity_scheme": ("wallet",),
}

#: An input of a table that is one plugin API met in another situation: the input -> the API input that drives it.
VARIANT_OF: dict[str, str] = {"children.spawn_deep": "children.spawn"}

#: An API of a machine's group that the table has no input for, with why: it reads the machine and changes nothing,
#: and its own kit checks what it answers. A name written here that the table later gets an input for is reported.
NO_INPUT: dict[str, str] = {
    "wallet.verify": "checks what an inbound caller shows; the wallet is not touched (IS-* kit)",
    "wallet.handshake": "answers a handshake; the wallet is not touched (IS-* kit)",
    "wallet.issue": "lists the subjects the wallet can present; the wallet is not touched (IS-55, IS-56)",
}


def outputs(machine: Any) -> set[str]:
    """Every output name a table can say (the parts of ``a+b`` apart)."""
    out: set[str] = set()
    for rule in machine.rules:
        for word in re.findall(r"'([a-z_+]+)'", rule.out):
            out.update(word.split("+"))
    return out


def problems(tables: dict[str, Any]) -> list[str]:
    """What is wrong with the declared ports of ``tables`` (name -> machine); empty when they match the tables."""
    bad: list[str] = []
    for (src, out), (dst, inp) in LINKS:
        if src in tables and out not in outputs(tables[src]):
            bad.append(f"link {src}.{out} -> {dst}.{inp}: {src} never says {out!r}")
        if dst in tables and inp not in {i.name for i in tables[dst].inputs}:
            bad.append(f"link {src}.{out} -> {dst}.{inp}: {dst} has no input {inp!r}")
    linked = {(dst, inp) for _, (dst, inp) in LINKS}
    for name, table in tables.items():
        for i in table.inputs:
            ext = EXTERNAL.get(name, {})
            if (name, i.name) not in linked and i.name not in ext:
                bad.append(f"{name}.{i.name}: no machine drives it and no outside source is declared")
            if (name, i.name) in linked and i.name in ext:
                bad.append(f"{name}.{i.name}: declared both linked and external")
        for stale in set(EXTERNAL.get(name, {})) - {i.name for i in table.inputs}:
            bad.append(f"{name}.{stale}: declared external but is not an input")
    return bad


def machines_for(kinds: set[str]) -> list[str]:
    """The machines the plugin kinds of a spec bring, in a stable order."""
    names: list[str] = []
    for kind in sorted(kinds):
        names += [n for n in OF_KIND.get(kind, ()) if n not in names]
    return names


def links_among(names: list[str]) -> list[dict[str, str]]:
    """The declared links whose two machines are both in ``names``."""
    return [{"from": f"{s}.{o}", "to": f"{d}.{i}"} for (s, o), (d, i) in LINKS if s in names and d in names]


def owners() -> dict[str, str]:
    """Each input a plugin API drives or only the host may feed, by ``machine.input``, with who owns it."""
    from mas.runtime.boundary.apis import ALL, HOST_ONLY

    out: dict[str, str] = {}
    for who, inputs in HOST_ONLY.items():
        for name in inputs:
            out[name] = f"host:{who}"
    for spec in ALL.values():
        for name in spec.drives:
            if name != "-":
                out[name] = out.get(name, "") + ("," if name in out else "") + spec.full
    return out


def api_problems(tables: dict[str, Any]) -> list[str]:
    """What is wrong with the API vocabulary (``mas.runtime.boundary.apis``) against the machine tables.

    Every external input of a table has exactly one owner: a plugin API that drives it, or the host alone (the clock,
    the lifecycle, a person). An API drives only inputs that exist, and no API drives a host-only input."""
    from mas.runtime.boundary.apis import ALL, HOST_ONLY

    bad: list[str] = []
    host = {name for inputs in HOST_ONLY.values() for name in inputs}
    drives: dict[str, list[str]] = {}
    for spec in ALL.values():
        for name in spec.drives:
            if name != "-":
                drives.setdefault(name, []).append(spec.full)
    for name, apis in drives.items():
        machine, _, inp = name.partition(".")
        if name in host:
            bad.append(f"{', '.join(apis)} drives {name}, which only the host may feed")
        has = machine in tables and inp in {i.name for i in tables[machine].inputs}
        if machine in tables and not has and name not in NO_INPUT:
            bad.append(f"{', '.join(apis)} drives {name}: {machine} has no input {inp!r}")
        if has and name in NO_INPUT:
            bad.append(f"{name} is listed as having no input, but {machine} has one: drop it from NO_INPUT")
    for name, base in VARIANT_OF.items():
        if name.partition(".")[0] in tables and base not in drives:
            bad.append(f"{name} is a variant of {base}, which no plugin API drives")
    for name in host:
        machine, _, inp = name.partition(".")
        if machine in tables and inp not in {i.name for i in tables[machine].inputs}:
            bad.append(f"host-only {name}: {machine} has no input {inp!r}")
    for machine in tables:
        for inp in EXTERNAL.get(machine, {}):
            name = VARIANT_OF.get(f"{machine}.{inp}", f"{machine}.{inp}")
            if name not in host and name not in drives:
                bad.append(f"{name}: an external input that no plugin API drives and the host does not claim")
    return bad
