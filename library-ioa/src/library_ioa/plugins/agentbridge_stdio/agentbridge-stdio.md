<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# agentbridge-stdio (agent_expose) — an agent behind the agentbridge `generic-stdio` tool

| Field | Value |
|-------|--------|
| **ID** | `agentbridge-stdio` |
| **Kind** | `agent_expose` |
| **URN** | `mas.agent_expose.agentbridge-stdio` |
| **Implementation** | `AgentbridgeStdioExposure` in `library_ioa.plugins.agentbridge_stdio.exposure` |
| **Manifest keys** | an Application row named by the agent: `{protocol: agentbridge-stdio, usage: listen}`; no `url`; optional `max_request_bytes`, `max_response_bytes`; `mas-ctl serve agent.yaml --infra-ref stdio.yaml` |

The agentbridge starts a program and talks to it over pipes. This plugin makes `mas-ctl serve` that program, so a real
MAS Lab agent (real model, one session per conversation) sits behind `agentbridge register --tool generic-stdio`.

A tiny example. The agentbridge writes a line, the agent answers with a line:

```text
{"cmd":"execute","prompt":"hello"}
{"ok":true,"data":"Hello! How can I help?"}
```

## Compatibility

It speaks the agentbridge `generic-stdio` subprocess protocol of
[AGNTCY agentbridge](https://github.com/agntcy/agentbridge). One JSON object per line on stdin, one JSON answer per
line on stdout. The agent's logs go to stderr.

| Request | Answer |
|---------|--------|
| `{"cmd":"snapshot"}` | `{"ok":true,"data":<context packet>}`: `id`, `source_agent` (the agent's name), `created_at`, empty `conversation`, `code_context`, `artifacts` |
| `{"cmd":"inject","context":{...}}` | `{"ok":true}`. The context must be an object. It is accepted and not used. |
| `{"cmd":"execute","prompt":"..."}` | `{"ok":true,"data":"<the agent's answer>"}` |
| anything that fails | `{"ok":false,"error":"<short message>"}` |

Details:

- `execute` takes an optional `context_id`. Each context id is one conversation (one session of the agent). Without it
  all requests of the process are one conversation. A context id that starts with `own.` is refused.
- `execute` takes an optional `message_id`. A message id run again in the same conversation is not run again: the caller
  gets the first answer. The agentbridge does not send one.
- An error holds none of the failure's text or paths: a failing agent is `the agent failed`. The detail goes to stderr.
- A line that is not JSON is `request is not JSON`. An unknown command shows at most 40 characters of it.
- A request line over `max_request_bytes` is dropped up to its newline and answered `request line too long`.
- A response line is at most `max_response_bytes`: a longer answer is cut and ends with ` [truncated]`.
- One bad request does not stop serving. End of input on stdin ends it.
- Protocol lines are the only thing on the real stdout. While serving, file descriptor 1 and `sys.stdout` point at
  stderr, so a `print` from the agent or a library cannot corrupt a line. A closed pipe ends serving quietly.

## Limits

Both limits are settings of the Application row, next to `protocol` and `usage`. The schema checks them, so a bad
value is refused at validate.

| Setting | Default | Minimum | Maximum | Why |
|---------|---------|---------|---------|-----|
| `max_request_bytes` | 1048576 (1 MiB) | 1024 | none | Room for a large prompt; a longer line is dropped, not read into memory. |
| `max_response_bytes` | 65535 | 1024 | 65535 | The agentbridge refuses a response line of 64 KiB (65536 bytes) or more, so a larger value could never be delivered. |

## Use

Infra file `stdio.yaml` (the row is named by the agent; it has no address):

```yaml
apiVersion: infra/v1
kind: Application
metadata: {name: stdio}
spec:
  endpoints:
    my-agent:
      protocol: agentbridge-stdio
      usage: listen
      # max_request_bytes: 1048576   # optional, at least 1024
      # max_response_bytes: 65535    # optional, 1024 to 65535
```

```bash
mas-ctl serve agent.yaml --infra-ref stdio.yaml                   # try it by typing the lines
agentbridge register --tool generic-stdio --command mas-ctl --arg serve --arg agent.yaml --arg --infra-ref --arg stdio.yaml
```

The row name is the agent's `metadata.name`. Add the model infra with another `--infra-ref`.

Only `mas-ctl serve` serves it: chat, tui and run-mas keep stdin and stdout for themselves.

Not here: the agentbridge identity binding (wire headers, SLIM), and `inject` does not change the agent.
