# Lifecycle hooks

A **lifecycle hook** is a plugin that mas-ctl calls when an agent or a run opens, closes or fails. An agent **opens**
when it starts accepting calls (it is served at an address) and **closes** when it stops. A **run** is one execution of
the whole MAS. A hook is a plain constructor and destructor for something outside the process: a directory record, a
network route, a badge, a webhook. Its plugin type is `lifecycle_hook`.

- **Optional.** Nothing runs unless the infra lists a hook. No row, no hook code is loaded.
- **ctl only.** Only `mas-ctl` calls a hook. The agent runtime never imports one.
- **No state, no command.** The events are the trigger. There is no state file and no `mas-ctl` verb.
- **Not for high-rate events.** A turn, a tool call or a message is not a hook event: those belong to observability and
  governance. A hook is about the life of an agent or a run.

A tiny example: register every agent of the MAS in a directory when it opens, and remove it when it closes.

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: directory}
spec:
  hooks:
    - id: register
      plugin: directory-register
      where: {agent_id: ["chair", "worker-*"]}   # only these agents
```

## 1. Events

| Event | When it fires | Fired by | Carries |
| --- | --- | --- | --- |
| `agent.opened` | An A2A listener of the run accepts connections. `serve` fires it just before it binds. | `serve`, `chat`, `tui`, `run-mas` | the agent and the run |
| `agent.closed` | That listener is closed. | same | the agent and the run |
| `agent.failed` | The listener could not start, or `serve` stopped with an error. Ctrl-C, TERM and a plain exit are not failures. | same | the agent and the run |
| `run.started` | Every agent is open and the session is about to start. | `run-mas` | the run |
| `run.ended` | The session loop returned, before the agents close. | `run-mas` | the run |
| `run.failed` | The run did not succeed (a non-zero exit, a hook that refused the start, or an error). Fires just before `run.ended`. | `run-mas` | the run |

Pairs and order: an open event is undone by its close event (`agent.opened` by `agent.closed`, `run.started` by
`run.ended`). The two failure events are told once, after the fact. Nothing undoes them, and a hook that fails on one
never stops anything: what failed has already failed.

`serve` blocks while it listens, so its `agent.opened` fires just before the bind; the agent card is computed from the
manifest and the bound url, so it is already there. A hook that fails with `on_error: fail` stops `serve` before it
listens.

## 2. Attributes

An event carries attributes. A hook reads them from its context (section 7), and a row filters on them with `where`
(section 4). The attributes are plain text, never secret.

**Agent attributes**, on `agent.*` events:

| Attribute | Meaning | Example |
| --- | --- | --- |
| `agent_id` | The agent id in the MAS | `chair`, `workers-3` |
| `a2a_url` | The URL the A2A exposure is bound to; before it opens, the `url` of the agent's A2A Application row | `http://127.0.0.1:9001` |
| `mcp_url` | The `url` of the agent's MCP Application row | `http://127.0.0.1:9101/mcp` |
| `address` | The name the bottom layer of the agent's chain gives it, when that layer names agents (SLIM: `<identity>/<agent_id>`) | `agntcy/demo/chair` |
| `did` | The `did` of the agent's Application row (a string; the link ignores it) | `did:key:z6Mk...` |
| `card.<path>` | A value inside the agent card the exposure serves, by dotted path. A flag reads `true` or `false`. A list or a mapping is not an attribute. | `card.name`, `card.capabilities.streaming` |

**Run attributes**, on every event (`agent.*` and `run.*`):

| Attribute | Meaning |
| --- | --- |
| `run.name` | The MAS name (the agent's own name when there is no MAS document) |
| `run.version` | The MAS version |
| `run.description` | The MAS description |
| `run.entry_agent` | The entry agent id of the MAS workflow |

An attribute the event does not carry (a `did` on `run.started`, an `mcp_url` for an agent that has no MCP row), or
that is empty, reads as absent. Absent matches nothing in a filter.

The hook also receives the full `Binding` of the agent and the `RunBinding` (section 7), which hold the same data as
objects, plus `RunBinding.agents`, the bindings of every agent of the run.

## 3. The infra kind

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
      where: {agent_id: [chair, "worker-*"]} # optional: fire only for events whose attributes match
      on_error: log             # log (default) or fail (a blocking hook only)
      blocking: true            # optional: wait for it (true) or queue it and go on (false); default: the plugin's
      timeout_s: 30             # default 30, at most 300
      enabled: true             # default
```

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Unique id of the row. `bind.hooks` picks rows by id |
| `plugin` | yes | An installed `lifecycle_hook` plugin, by shortcut |
| `params` | no | The plugin's parameters, checked against its `PARAMS_SCHEMA`. A secret parameter is a `{secret: NAME}` reference; a plain value in its place is refused |
| `events` | no | Narrow the events the plugin supports. A row may narrow them and may not add one. Default: all the plugin supports |
| `where` | no | Filter by attributes (section 4). Default: every event the row listens to |
| `on_error` | no | `log` (default): report the failure and go on. `fail`: abort the start. A blocking hook only |
| `blocking` | no | Wait for the hook (true) or queue it on its own worker (false). Default: what the plugin says, else true |
| `timeout_s` | no | Bound of one call. Default 30, at most 300 |
| `enabled` | no | `false` turns the row off. Default true |

Rows of several `LifecycleHook` infra refs are merged by id. The Flavour picks rows with `bind.hooks`:

```yaml
spec:
  bind:
    hooks: [register]           # ids, in call order
```

Without `bind.hooks`, every enabled row of the infra refs runs, in the order listed. A listed id must be a hook row.

## 4. Filtering with `where`

`where` is a map from an attribute (section 2) to a glob or a list of globs.

- **Every key must match** (and). **Any glob of a key will do** (or). `*` and `?` match; there is no other syntax.
- Matching is exact in case, on the whole value.
- **An event that does not carry the attribute does not match.** So a row with `where: {agent_id: chair}` fires for the
  `agent.*` events of `chair` and never for a `run.*` event (a run has no `agent_id`). To also hear the run, add a
  second row without that filter, or filter on a run attribute.
- A close goes to the rows that opened: a filtered row opens and closes for its own agents only.
- `mas-ctl validate` refuses a `where` that names an unknown attribute, and an agent attribute on a row that listens to
  no `agent.*` event. With a MAS, it also refuses an `agent_id` glob that matches no agent of the MAS (zero matches is
  an error, as in an overlay).

Examples:

```yaml
where: {agent_id: "worker-*"}                       # every worker
where: {agent_id: [chair, scribe], run.name: "desk-*"}
where: {did: "did:key:*"}                           # only agents that have a did
where: {address: "agntcy/demo/*"}                   # only agents on that SLIM name space
where: {card.capabilities.streaming: "true"}        # only agents whose card says they stream
where: {run.entry_agent: chair}                     # on run.* events: runs whose entry agent is chair
```

## 5. Behaviour

- **Order.** Open events call the rows in order. Close events call them in reverse.
- **A close for every open.** A close runs for each hook whose open was attempted, including one whose open failed.
- **Once per scope.** The same event for the same agent (or for the run) runs once.
- **Blocking or not.** A blocking hook is waited for: the listener does not open, and the run does not start, before it
  returns, and `on_error: fail` can stop them. A non-blocking hook is queued on its own worker and the caller goes on
  at once; the events of one hook still run one after another, in order, so its open is never overtaken by its close.
  Nobody waits for it, so it cannot stop anything: its failure is only logged, and `on_error: fail` on it is refused by
  `validate`. When the process exits, `mas-ctl` waits up to 30 s for what is still queued, then abandons it. Register
  something other code needs (a route, an identity) with a blocking hook; notify, log or sync with a non-blocking one.
- **Signals.** A TERM or HUP first sends the closing event for every opening one that has not been closed, drains the
  queues, then ends the process as the signal would. KILL and a power cut cannot be caught: a hook that creates remote
  state must tolerate leftovers (on open, look for what an earlier run left and reuse or replace it).
- **Bounded.** Each call has a timeout. A hook that exceeds it counts as failed; its thread is abandoned, so a hook must
  not hold a lock the next call needs.
- **Failure policy.** `on_error: log` reports the failure and goes on. `on_error: fail` aborts the start: the run or
  the listener does not start, and what already opened is closed. A failing close and a failing failure-event are
  always logged and never stop anything.
- **No leaks.** A failure is reported as the hook id, the event and the error type, never the hook's own text. The
  logger a hook receives masks every secret `ctx.reveal` returned and prints no traceback.
- **Idempotent.** A hook must tolerate the same event twice and leftovers from an earlier run.

## 6. Built-in hooks

| Hook | Package | Blocking | Events | Params |
| --- | --- | --- | --- | --- |
| `log` | `library-standard` | no | all six | `level`: `debug`, `info` (default), `warning`, `error` |
| `command` | `library-standard` | yes | all six | `argv` (required, a list), `cwd`, `env`, `token` + `token_var`, `timeout_s` |
| `identity-service-badge` | `library-ioa` | yes | `agent.opened` | `prefix`, `python` (see its plugin card) |
| `slim-channels` | `library-ioa` | yes | `agent.opened`, `agent.closed`, `run.started`, `run.ended` | `server`, `owner_key`, `audience` (required), `channel`, `participants`, `slimctl`, `config` (see [its plugin card](https://github.com/ioc-project/mas-lab/blob/main/library-ioa/src/library_ioa/plugins/slim/slim.md#groups-on-the-channel-manager-the-slim-channels-hook)) |
| `remote-hook` | `library-ioa` | yes | all six | `url` (required), `headers`, `timeout` (section 9) |

`log` writes one line per event. `command` runs a program with no shell; these placeholders in `argv` are replaced with
the value of the event (empty on a `run.*` event, and for an agent attribute the agent does not have): `{event}`,
`{agent_id}`, `{address}`, `{did}`, `{a2a_url}`, and `{name}`, which is the MAS name. A non-zero exit fails the hook. `token` is revealed into the variable named by `token_var`; nothing is put
on the command line. For `identity-service-badge` and `slim-channels`, read their plugin cards.

## 7. Writing a hook: the contract

A library registers a class under `type: lifecycle_hook` (`types: [lifecycle_hook]` and a plugin row in its
`library.yaml`). It is built without arguments and implements `mas.ctl.hooks.LifecycleHook`:

| Member | Role |
| --- | --- |
| `kind`, `PARAMS_SCHEMA` | The name and the JSON schema of `params`. A property marked `x-secret: true` must be a `SecretRef` |
| `events` | The events it supports, as a set. A hook is never called for an event it does not list |
| `blocking` | Optional, `True` or `False` (default `True`): whether the caller waits for it. A row can override it |
| `check(run, params)` | Problems that make this MAS unfit for this hook, as text. No side effect, no network. A hook with nothing to check returns `[]` |
| `on(event, ctx)` | Handle one event. Raise to fail |
| `commit(event, ctx)`, `abort(event, ctx)` | Optional. The second step of a blocking hook on an opening event (section 9). A hook that has neither is not called for them |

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
| `blocking` | Whether the caller waits for this hook: the row's choice, else the plugin's |

A hook never reads the process environment.

`Binding` (one per agent, frozen, nothing secret): `agent_id`; `name`, `version`, `description` (the MAS's, or the
agent's own manifest when there is no MAS document); `a2a_url`; `mcp_url`; `address`; `did`; `card` (the agent card as
plain data on `agent.*` events, else `None`). `RunBinding`: `name`, `version`, `description`, `entry_agent` and
`agents`, the `Binding` of each agent in agency order, as exposures open.

The filter of section 4 is applied before `on` is called: a hook is never called for an event its row filtered out.

## 8. What validate checks

`mas-ctl validate MAS.yaml` (with the infra refs of the workspace config) and `mas-ctl run-mas` also call
`check(run, params)` of every active hook and print each problem with the hook id; `run-mas` stops before it starts
anything. `validate` has no Flavour, so it checks every enabled row. `mas-ctl compile` reads no infra and does not run
the check.

`mas-ctl validate infra.yaml` checks that ids are unique, each `plugin` is an installed hook, `events` stay within what
the plugin supports, `where` uses known attributes (and agent attributes only where an `agent.*` event is listened to),
`params` fit `PARAMS_SCHEMA`, and a secret is a reference. The shape rules (id, `on_error`, `timeout_s`, the values of
`events` and `where`) are checked by the infra schema, `docs/schemas/runtime/infra.schema.yaml`.

## 9. Remote hooks

`remote-hook` (`library-ioa`) runs a hook on another process or host. The hook contract does not change and does not
know the transport: one call is one JSON request and one JSON answer, sent by the `remote-call` protocol layer over a
transport that the scheme of `url` picks.

```yaml
- id: approve
  plugin: remote-hook
  params:
    url: https://hooks.example/lifecycle   # or local://name
    headers:
      authorization: {secret: hook-token}  # a credential header is a secret reference, sent only to that origin
    timeout: 10                            # seconds, default 30, at most 300
  on_error: fail
```

| `url` | Transport | Notes |
| --- | --- | --- |
| `https://host/path` | One POST; the answer is the body | Plain `http://` only on `127.0.0.1`, `localhost` or `::1` |
| `local://name` | A handler registered in the same process (`register_local(name, handler)`, `unregister_local(name)`) | No infra. For tests and for a remote in the same process. `local://echo` is built in and answers ok to everything |

**Wire (version 1).** A request is `{"v":1, "id", "contract":"lifecycle_hook", "method", "params", "deadline"}`; an
answer is `{"v":1, "id", "ok":true, "result"?}` or `{"v":1, "id", "ok":false, "error":{"code","message"}}`. `deadline` is
in seconds since the epoch: after it the sender no longer waits and the remote end may drop what it holds. A document
over 64 KiB, a repeated or unknown key, or a wrong type is refused. The request is sent once and never again; an answer
for another id is ignored (at most 32 of them), and one answer settles the request. `params` carries `event`, `hook`
(the row id), `run` (name, version, description, entry agent) and `agent` (the binding, `null` on a `run.*` event).

**Methods.**

| Method | Sent when | The remote answers |
| --- | --- | --- |
| `prepare` | A blocking row hears `agent.opened` or `run.started` | ok, or a refusal (`ok: false`) |
| `commit` | Every blocking hook of that event has passed **and** the agent is really open: the listener accepts connections (`serve` included), or the run has started (`run-mas`) | ok |
| `abort` | The open did not happen: a hook failed and the start is stopped (`on_error: fail`), the listener could not bind, or the run failed or ended before it started. Sent to each hook already asked (and to the one that failed) | ok |
| `notify` | Every other case: a non-blocking row, a closing event, a failure event | nothing is read |

`prepare`, `commit` and `abort` of one open carry the same `txn`. A remote must hold what it did for `prepare` no longer
than `deadline`: if neither `commit` nor `abort` comes (the runner died), it drops the instance itself. A failing
`commit` or `abort` is only logged.

**Failure.** A refusal, no answer by `timeout`, or a transport error makes the call fail like any hook: the row's
`on_error` says whether the start goes on or stops. The row's `timeout_s` also bounds every call: a blocking hook, a
`notify` included, never holds the run past it (set `timeout` below `timeout_s`, so the hook reports the error). A
non-blocking row sends in the background with the same bound and only logs.

**Transports.** `slim://` is added with the SLIM substrate; the transport is chosen by scheme, so it needs no change in
the hook or the layer.

**Runner seam.** The runner calls `commit` or `abort` only on a blocking row, only for `agent.opened` and `run.started`
and only for a hook that has the method. After the blocking hooks of the event have passed they are waiting; the entry
point then calls `LifecycleSession.commit_opened(agent_id)` (no argument for the run): `serve` once the port accepts
connections, the background listener of `chat`, `tui` and `run-mas` once it listens, `run-mas` once the run has started.
A `agent.failed`, `run.failed` or closing event that comes first sends `abort` to the hooks still waiting, so a remote
never sees `commit` followed by a failure.
