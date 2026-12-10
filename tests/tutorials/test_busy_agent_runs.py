#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A message to an agent busy with its own user turn waits and runs after that turn, in a real ``mas-ctl run-mas`` run.

Offline: the model is a fake. ``a`` tells ``b`` something; ``b``'s turn, while ``a``'s user turn still waits for that
send, tells ``a`` something back, in the same (default) context.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fake_openai import FakeOpenAI, text, tool_call
from test_turn_end_runs import _write
from tutorial_support import run_cli

MESH = "  communication:\n    peers: [{{id: {peer}, delegate: false}}]\n    send_api: [{{type: send}}]\n"


def test_a_message_to_an_agent_busy_with_its_user_turn_runs_after_it(tmp_path: Path) -> None:
    """Kills: the message started a second turn on the busy agent, which answered nothing, and the sender read
    "[send] agent 'a' failed: ... Agent returned no answer" (mesh arms with a peer that informs the entry)."""
    _write(tmp_path, {"a": MESH.format(peer="b"), "b": MESH.format(peer="a")})
    turns: list[tuple[str, str]] = []  # (agent, what started its turn)
    told: dict[str, list[str]] = {}  # what each agent's tools answered

    def script(body: dict[str, Any]) -> dict[str, Any]:
        messages = body["messages"]
        who = re.search(r"You are the (\w+)", str(messages[0].get("content"))).group(1)  # type: ignore[union-attr]
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        tools = [str(m.get("content")) for m in messages[last_user:] if m["role"] == "tool"]
        start = str(messages[last_user].get("content"))
        if not tools:
            turns.append((who, start))
        else:
            told.setdefault(who, []).append(tools[-1])
        if who == "a" and start.endswith("go") and not tools:
            return tool_call("send", {"to": "b", "message": "look at this", "intent": "inform"}, call_id="a-0")
        if who == "b" and not tools:
            return tool_call("send", {"to": "a", "message": "fyi from b", "intent": "inform"}, call_id="b-0")
        return text(f"{who} done")

    with FakeOpenAI(script) as fake:
        done = run_cli(["mas-ctl", "run-mas", "mas.yaml", "-q", "go"], cwd=tmp_path, timeout=120, extra_env=fake.env())
    assert done.returncode == 0, done.stderr
    assert not any("failed" in r or "no answer" in r for r in told.get("b", [])), told
    assert [who for who, _ in turns] == ["a", "b", "a"]  # b's message runs a turn of a once its user turn is over
    assert "fyi from b" in turns[-1][1]
