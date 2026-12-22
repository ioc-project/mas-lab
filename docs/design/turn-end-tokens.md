# How a turn ends

An agent works on a request while it holds the request's token. Its turn ends when it hands the token on. This note
says how a turn ends, and what happens when the agent does not end it itself.

## A tiny example

Agent `a` gets the user's question and has `turn_end: {params: {end: {call: send, with: {to: b, end: true}}}}`.

- If `a` calls `send(to: c, message: ..., end: true)` (the `end` option is offered only to an agent with a
  `turn_end`), that send ends the turn: `c` gets the token, `b` gets nothing.
- If `a` calls `reply(...)`, the reply ends the turn: the user gets the answer, `b` gets nothing.
- If `a` just writes its answer and stops, it ended nothing itself. Its `turn_end` call runs: the answer goes to
  `b`, once, as if `a` had called `send(to: b, end: true)` itself.

## Termination

A turn ends in one of two explicit ways, by a tool call:

- A call that ends the turn by nature. `reply` answers the user or the sender. The answer of a delegation goes back
  to the agent that delegated (`task`, `ask`): that is how a delegated turn always ends.
- A `send` with the end flag (`end: true`, the header `x-mas-end` on the message). It can go to an agent or to the
  user, and its message may be empty; a turn end call of an agent that reaches no one ends the turn naming no one (the
  token is dropped). A send with the flag that cannot be addressed is refused with its `[send]` error and sends
  nothing. A `send` without the flag only
  informs: the turn goes on. The send plugin's `mode` is `marker` (the default: the model sets the flag) or `pass`
  (the flag is always set, so every send ends the turn; a `task` is a delegation, not a termination).

A turn has at most one termination. A second one is refused, and so is any send after it: the agent no longer holds
the token. A delegated turn cannot end by a send: its answer to its caller is its termination.

The model loop itself is not stopped by a termination: the model may still think or call other tools, but it cannot
send anything more.

## The turn end call

`turn_end` is a plugin slot over one contract (`mas.runtime.contracts.turn_end`), bound like `receive_api`:
`{type, params}` or a name, `default` when `type` is left out. When a turn finished with no termination, the inbox
asks the plugin `end(ctx)` for the call to make, once; `ctx` holds facts the inbox owns (the outcome, the sender,
the error). The plugin returns a call or nothing. `stop(done, elapsed_s)` says whether a request has reached its
bound, and `check(agent, reach, spec)` refuses a setting that cannot run, in one line. The built-in `default`
plugin returns the call written in its params, as below. A turn finishes in one of two ways: a
regular end (`end`), or an error (`error`: the model call or a tool failed). Each points to an operation that already
exists, a tool of the agent's send APIs, and its arguments:

```yaml
spec:
  turn_end:
    params:
      end: {call: send, with: {to: reviewer, end: true}}
      error: {call: reply}
```

There is no other vocabulary: `call` is a tool name the send tool runs (`send`, `reply`, `send_to_<id>`, ...) and
`with` its arguments. The inbox adds `message` (the turn's answer; on an error `<agent> failed: <error>`, with the
header `x-mas-turn-error`) unless `with` sets it. The inbox makes the call through the same send tool the model's
call goes through, inside the turn: the address checks, the turn's id, the one-termination rule and the events are
the same. The model is not offered the call. It does not pass through kernel governance, but everything inside the
send tool applies. In a turn the user started, a call that answers the user is not made: the turn's result already
is that answer. An agent with a `turn_end` and no receive API of its own gets the `inbox` receive API, one turn per
message. The call must end the turn (`reply`, or `send` with `end: true`); a
call that is refused fails the turn. With no call, nothing is sent and an error goes up as it does with no
`turn_end`.

The call's message has the turn's id, made from the request's trace id, the agent and the turn number, like any
termination. A turn replayed after a checkpoint restore makes the same id, and the message is sent once; it counts
once against the bound. The terminations, turn numbers, request rounds and the time each request has spent at the
agent (not a clock reading) are in the inbox checkpoint. The sender records its termination when its send succeeds,
whatever the transport, so the turn end call never adds a second one. A limit of fixed ids: a what-if branch resumed
from a checkpoint inside the turn makes the same id even when its answer differs, so a receiver that already took
the first answer drops the branch's.

A turn started by an error call (header `x-mas-turn-error`) makes no error call of its own: when it fails, or its
request is past the bound, the failure is raised. An error never starts another error.

The entry is checked by `mas-ctl validate` against the agent's view (who it can reach): the call must be a tool of
the send APIs the agent's spec names (or `reply`, which a turn end may call without the model being offered it) and
end the turn; a `to` must be `user` or an address of the agent's view, never the agent itself; a `send` with no `to`
must reach at most one address; and when the address leads round back to the agent (a named `to` is the first hop)
the entry needs a bound. This is the `default` plugin's `check`; mas-ctl only
builds the plugin the agent names and passes the reach of every agent of the MAS (at compile).

A third party that must choose at the end of the turn writes a `turn_end` plugin whose `end` computes the call, and
registers it under type `turn_end` in its `library.yaml`. The inbox makes whatever call it returns the same way.

## Bounds

A cycle needs a bound that needs no model. `max_turns` is the number of turns one request may run at one agent;
`max_s` the seconds since the request reached that agent. `max_turns` is an integer of at least 1, `max_s` a positive
number. Both are read when the request reaches the agent again,
before a turn starts. Past the bound no turn runs: the agent fails with an error that holds the last message,
and the `error` call makes it known (to the user, for example). With no `error` call the failure is raised. This holds
whether the agents end their turns themselves or by default. Delegations are not cut by the bound: they are bounded by
their caller's turn.

## Topologies

The call does not depend on the topology. The topology only gives each agent its view: a `send` with no `to` goes to
the one address the agent can reach, as the tool does for the model. Each agent writes its own `spec.turn_end`. A ring that passes a message round is one topology in the MAS and the same
entry in each agent:

```yaml
# MAS: topology: {kind: ring, params: {directed: true}}
# each agent
spec:
  turn_end:
    params:
      end: {call: send, with: {end: true}}
      error: {call: send, with: {to: user, end: true}}
      max_turns: 4
```

An agent that reaches no agent (the end of a pipeline) ends its turn naming no one. One that reaches several (a
two-way ring of three, the hub of a star) is refused: name `to`, or make the topology directed. A cycle with no bound
is refused. In a pipeline whose last agent answers the user, that agent's entry names it:

```yaml
# the last agent
spec:
  turn_end:
    params: {end: {call: send, with: {to: user, end: true}}}
```

An agent that tells the agent that asked on an error (its own `spec`, whatever the topology):

```yaml
spec:
  turn_end: {params: {error: {call: reply}}}
```

## Where the user's input enters

The user's input is a new request with its own trace id, made from the session, the agent and the user turn number,
so a replay of the same user turn sends nothing twice. In `mas-ctl run-mas` and `mas-lab benchmark run` the entry
agent's input runs as a turn of its inbox, so its turn ends like any other. A failed user turn takes the `error`
path; with no `error` call it is shown as failed, as before.

## A turn that waits for a human

A turn that stops to wait for a human is not over: it makes no turn end call. It ends when the operator's answer
carries it on (the controller's HITL resume): the rest of the turn runs in its agent's inbox with the same id, for the
message that started it, and the turn end call is made then, once. A turn of another agent than the entry is listed
in the session's held turns (`ChainHandles.held`); the run's controller asks the operator its question once its own
turn waits for none, and sends the answer to that agent's controller. With no operator, every agent answers a hold
itself (`hitl_mode`), so no turn is left waiting. `mas-ctl chat` and `mas-ctl tui` run one
agent with no inbox and no peers: the answer goes back to the user and `turn_end` is not read. A request to an agent
that a run serves over A2A does not go through its inbox yet, so its `turn_end` does not apply to that request.

## Several tokens

Fan-out to different agents is allowed and not capped: each message that starts a turn at another agent is a token
there. One agent runs one turn at a time in one session. A message that arrives while the agent is busy follows the receive API's `when_busy` (`queue`, `inject`, `busy`, `drop`). A second
input from the user to the entry agent waits for the running turn. A steer is not a request: it has no token and is
injected into the running turn.

Not built: an agent that starts a turn by itself (a timer or an event source), and a join (a turn that starts when N
branches have arrived).
