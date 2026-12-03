<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Tutorial 18 — One `send` Tool, and What the Receiver Does With It

> **Packages:** `ctl/`, `runtime/`, `library-standard/`
> **Time:** about 15 minutes
> **Prerequisite:** [Tutorial 0](../00-environment-setup/README.md). Run every command from the repository root.

## Goal

By default an agent gets one `delegate_to_<id>` tool per peer. Here the editor gets a single `send` tool
instead, and the writer decides how a message that arrives while it is busy is queued. The files are in
`docs/tutorials/18-send-and-receive/`:

| File | Purpose |
| --- | --- |
| `mas.yaml` | Two agents, a star topology with the editor as hub, and `spec.send_api`: `send` for the editor with intents `task` and `publish` |
| `agents/writer/agent.yaml` | `receive_api: priority`, a queue ordered by `x.priority` |

## Step 1 — Choose the tools the model sees

```yaml
spec:
  topology: {kind: star, params: {hub: editor}}
  send_api:
    - {type: send, agents: [editor], intents: [task, publish]}
```

The row is the MAS's; mas-ctl writes it into the editor's `communication.send_api`. An agent that lists its own
`send_api` replaces it, or keeps it with `"$add"`.

The editor is offered `send(to, message, intent)`. `to` is one of the addresses it can see: its peers and the
groups it belongs to. `task` hands over work and returns the answer; `publish` delivers without waiting. An
address outside that list is refused, whatever the model writes.

```bash
mas-ctl validate docs/tutorials/18-send-and-receive/mas.yaml
mas-ctl run-mas docs/tutorials/18-send-and-receive/mas.yaml -q "Cover the launch."
```

Drop the row and the editor gets the default of a MAS with a topology: `send` (`intents`: `task`, `inform`,
`publish`). Without a topology the default is `delegate_to_writer`.

## Step 2 — Choose what the receiver does

The receive API is the other half of the pair: a plugin that answers every incoming message with one action (drop, decline, queue, start, resume, steer or forward).

The writer's `communication.receive_api: priority` is the inbox with a priority queue. A message that has to wait goes ahead of
the ones with a lower `x.priority` field (the `field` param renames it); messages of equal priority keep their
arrival order. See [Inbox](../../references/inbox.md) and [Send API](../../manifests/agent.md#send-api).
