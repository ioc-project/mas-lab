#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tutorial 18 — Send and receive: the editor's one ``send`` tool, a task answered by the writer.

Offline: the model is a loopback fake that plays both agents.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fake_openai import FakeOpenAI, last_role, offered_tools, text, tool_call
from tutorial_support import T18, run_cli, tutorial_copy


def test_the_manifests_validate() -> None:
    done = run_cli(["mas-ctl", "validate", "mas.yaml"], cwd=T18)
    assert done.returncode == 0, done.stderr


def _script(body: dict[str, Any]) -> dict[str, Any]:
    tools = offered_tools(body)
    if "send" in tools:  # the editor: one send tool, no delegate_to_<id>
        assert not any(name.startswith("delegate_to") for name in tools)
        if last_role(body) != "tool":
            return tool_call("send", {"to": "writer", "message": "Write the story.", "intent": "task"})
        return text("The writer says: " + str(body["messages"][-1]["content"]))
    return text("Story done.")  # the writer


def test_the_editor_sends_a_task_and_reports_the_writers_answer(tmp_path: Path) -> None:
    with FakeOpenAI(_script) as fake:
        done = run_cli(
            ["mas-ctl", "run-mas", "mas.yaml", "-q", "Cover the launch."],
            cwd=tutorial_copy(T18, tmp_path),
            timeout=120,
            extra_env=fake.env(),
        )
    assert done.returncode == 0, done.stderr
    assert "Story done." in done.stdout


def _roster_script(body: dict[str, Any]) -> dict[str, Any]:
    tools = offered_tools(body)
    if "send" not in tools:
        return text("Story done.")  # the writer
    assert "list_addresses" in tools
    assert (
        "enum"
        not in next(t for t in body["tools"] if t["function"]["name"] == "send")["function"]["parameters"][
            "properties"
        ]["to"]
    )  # roster: none keeps the addresses out of the send tool
    results = [str(m["content"]) for m in body["messages"] if m["role"] == "tool"]
    if not results:
        return tool_call("list_addresses", {})
    if len(results) == 1:
        assert "writer" in results[0]  # the roster answered through the real tool path
        return tool_call("send", {"to": "writer", "message": "Write the story.", "intent": "task"})
    return text("The writer says: " + results[-1])


def test_the_roster_tool_lists_the_addresses_when_send_does_not(tmp_path: Path) -> None:
    folder = tutorial_copy(T18, tmp_path)
    mas = folder / "mas.yaml"
    mas.write_text(
        mas.read_text().replace(
            "    - {type: send, agents: [editor], intents: [task, publish]}",
            "    - {type: send, agents: [editor], roster: none}\n    - {type: roster, agents: [editor]}",
        )
    )
    with FakeOpenAI(_roster_script) as fake:
        done = run_cli(
            ["mas-ctl", "run-mas", "mas.yaml", "-q", "Cover the launch."], cwd=folder, timeout=120, extra_env=fake.env()
        )
    assert done.returncode == 0, done.stderr
    assert "Story done." in done.stdout


def _reply_script(body: dict[str, Any]) -> dict[str, Any]:
    tools = offered_tools(body)
    results = [m for m in body["messages"] if m["role"] == "tool"]
    if "reply" in tools:  # the writer: a message started this turn, nobody waits for its answer
        if not results:
            return tool_call("reply", {"message": "The story is ready."})
        return text("done")
    if not results:  # the editor tells the writer, and does not wait
        return tool_call("send", {"to": "writer", "message": "Write the story.", "intent": "publish"})
    return text("Editor done.")


def test_a_turn_started_by_a_message_answers_the_user_with_reply(tmp_path: Path) -> None:
    folder = tutorial_copy(T18, tmp_path)
    mas = folder / "mas.yaml"
    mas.write_text(mas.read_text() + "    - {type: reply, agents: [writer]}\n")
    with FakeOpenAI(_reply_script) as fake:
        done = run_cli(
            ["mas-ctl", "run-mas", "mas.yaml", "-q", "Cover the launch."], cwd=folder, timeout=120, extra_env=fake.env()
        )
    assert done.returncode == 0, done.stderr
    assert "The story is ready." in done.stdout
