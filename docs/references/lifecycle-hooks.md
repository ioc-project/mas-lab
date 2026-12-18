# Lifecycle hooks

A **lifecycle hook** is a plugin that mas-ctl calls when an agent or a run opens or closes. An agent opens when it starts accepting calls (is served at an address) and closes when it stops; a run is one execution of the whole MAS. It is a plain
constructor and destructor for something outside the process: a directory record, a network route, a webhook. Its type is
`lifecycle_hook`.

- **Optional.** Nothing runs unless the infra lists a hook. No row, no hook code is loaded.
- **ctl only.** Only `mas-ctl` calls a hook. The agent runtime never imports one.
- **No state, no command.** The events are the trigger. There is no state file and no `mas-ctl` verb.

## Events

| Event | When | `ctx.binding` |
| --- | --- | --- |
| `agent.opened` | An A2A listener of the run accepts connections. `serve` fires it just before it binds (see below). | the agent |
| `agent.closed` | That listener is closed. | the agent |
| `run.started` | `run-mas`: every agent is open, the session is about to start. | none |
| `run.ended` | `run-mas`: the session loop returned, before the agents close. | none |

`serve`, `chat`, `tui` and `run-mas` fire the agent events for each agent they serve. Only `run-mas` fires the run
events. `serve` blocks while it listens, so its `agent.opened` fires just before the bind (the card is computed from the manifest and the bound url, so it is there); a hook
that fails with `on_error: fail` stops `serve` before it listens.

## The infra kind

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: directory}
spec:
  hooks:
    - id: register              # unique
      plugin: my-hook           # an installed lifecycle_hook plugin, by shortcut
      params:                   # the plugin's own, checked against its PARAMS_SCHEMA
        url: https://directory.example
        token: {secret: directory-token}
      events: [agent.opened, agent.closed]   # optional: fewer than the plugin supports
      on_error: log             # log (default) or fail (a blocking hook only)
      blocking: true            # optional: wait for it (true) or queue it and go on (false); default: the plugin's
      timeout_s: 30             # default 30, at most 300
      enabled: true             # default
```

`log` (in `library-standard`) is the smallest hook: it writes one log line per event, with `params: {level: info}`.

A secret param is a `{secret: NAME}` reference; a plain value in its place is refused. Rows of several `LifecycleHook`
infra refs are merged by id.

The Flavour picks rows with `bind.hooks`:

```yaml
spec:
  bind:
    hooks: [register]           # ids, in call order
```

Without `bind.hooks`, every enabled row of the infra refs runs, in the order listed. A listed id must be a hook row.

## Behaviour

- **Order.** Open events call the rows in order. Close events call them in reverse.
- **A close for every open.** A close runs for each hook whose open was attempted, including one whose open failed.
- **Once per scope.** The same event for the same agent (or for the run) runs once.
- **Blocking or not.** A blocking hook is waited for: the listener does not open, and the run does not start,
  before it returns, and `on_error: fail` can stop them. A non-blocking hook is queued on its own worker and the
  caller goes on at once; the events of one hook still run one after another, in order, so its open is never
  overtaken by its close. Nobody waits for it, so it cannot stop anything: its failure is only logged, and
  `on_error: fail` on it is refused by `validate`. The plugin says which it is (`blocking`, default true); a row may
  override it. When the process exits, `mas-ctl` waits up to 30 s for what is still queued, then abandons it. A TERM or HUP does the same, and first sends the closing event for every opening one that has not been closed (KILL and a power cut cannot be caught).
  Register something other code needs (a route, an identity) with a blocking hook; notify, log or sync with a
  non-blocking one.
- **Bounded.** Each call has a timeout. A hook that exceeds it counts as failed; its thread is abandoned, so a hook
  must not hold a lock the next call needs.
- **Failure policy.** `on_error: log` reports the failure and goes on. `on_error: fail` aborts the start: the run or
  the listener does not start, and what already opened is closed. A failing close is always logged and never stops the
  other closes.
- **No leaks.** A failure is reported as the hook id, the event and the error type, never the hook's own text. The
  logger a hook receives masks every secret `ctx.reveal` returned and prints no traceback.
- **Idempotent.** A hook must tolerate the same event twice and leftovers from an earlier run.

A process that is killed (SIGKILL, power loss) cannot run its close. A hook that creates remote state must tolerate
leftovers: on open, look for what an earlier run left and reuse or replace it.

## The contract

A library registers a class under `type: lifecycle_hook` (`types: [lifecycle_hook]` and a plugin row in its
`library.yaml`). It is built without arguments and implements `mas.ctl.hooks.LifecycleHook`:

| Member | Role |
| --- | --- |
| `kind`, `PARAMS_SCHEMA` | The name and the JSON schema of `params`. A property marked `x-secret: true` must be a `SecretRef` |
| `events` | The events it supports, as a set. A row may narrow them and may not add one; a hook is never called for an event it does not list |
| `blocking` | Optional, `True` or `False` (default `True`): whether the caller waits for it. A row can override it |
| `check(run, params)` | Problems that make this MAS unfit for this hook, as text (`"MAS field metadata.description is required"`). No side effect, no network. A hook with nothing to check returns `[]`. Required, like `on` |
| `on(event, ctx)` | Handle one event. Raise to fail |

`ctx` is a `HookContext`:

| Field | Meaning |
| --- | --- |
| `event`, `hook_id`, `params` | The event, the row id and the row's params (a secret one is a `SecretRef`) |
| `binding` | The `Binding` of the agent for `agent.*`, else `None` |
| `run` | The `RunBinding`; `ctx.bindings` is `run.agents` |
| `infra` | The resolved infra (`ResolvedInfra`) the run is bound to |
| `reveal(ref)` | Reads a `SecretRef`. The only way to see a secret |
| `host_env` | The environment a child process of the hook may inherit (mas-ctl's child environment) |
| `log` | A logger that masks revealed secrets |

A hook never reads the process environment.

### Binding

One per agent of the run, frozen. Nothing in it is secret.

| Field | Meaning |
| --- | --- |
| `agent_id` | The agent id in the MAS |
| `name`, `version`, `description` | The MAS's (the agent's own manifest when there is no MAS document) |
| `a2a_url` | The URL the exposure is bound to; before it opens, the agent's A2A Application row `url` |
| `mcp_url` | The `url` of the agent's MCP Application row |
| `address` | The name the bottom layer of the agent's chain gives it, when that layer names agents (SLIM: `<identity>/<agent_id>`), else `None` |
| `did` | The optional `did` of the agent's Application row (a string; the link ignores it), else `None` |
| `card` | The agent card the exposure serves, as plain data, on `agent.*` events (`serve`, `chat`, `tui` and `run-mas`); else `None` |

`RunBinding` is the run: `name`, `version`, `description`, `entry_agent` and `agents` (the
`Binding` of each agent, in agency order, as exposures open).

## What validate checks

`mas-ctl validate MAS.yaml` (with the infra refs of the workspace config) and `mas-ctl run-mas` also call `check(run, params)` of every active hook
and print each problem with the hook id; `run-mas` stops before it starts anything. `validate` has no Flavour, so it
checks every enabled row. Shape rules (id, `on_error`, `timeout_s`, `events` values) are checked by the infra schema. `mas-ctl compile` reads no infra and does not run the check.

The infra-only checks:

`mas-ctl validate infra.yaml` checks that ids are unique, each `plugin` is an installed hook, `events` stay within what
the plugin supports, `params` fit `PARAMS_SCHEMA`, and a secret is a reference.
