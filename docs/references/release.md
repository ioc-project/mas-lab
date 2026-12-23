# Release

A release policy answers one question: **may this reply, or this message, leave this agent?** It is the check on the
way out, as [Authorization](authorization.md) is the check on the way in.

## A small example

An agent must never send a salary to anyone but the payroll team. The policy is a plugin; its attributes are in the
row. Who is on the payroll team is not written there: the row names an `Authorization` policy, the same one an identity
layer uses for who may call. The chain lists the `release` layer, and without that row nothing is checked.

```yaml
# an agent chain (an infra Application row bound by a Flavour)
- type: release
  params:
    authorize: payroll                      # an Authorization row: who may receive what the policy blocks
    policy:
      plugin: deny-pattern                  # a release_policy plugin
      params:                               # its attributes
        deny: ["salary"]
    timeout: 30                             # seconds for each decision
```

```yaml
# the Authorization row it names: a list, the keys the schemes issued, or a team kept somewhere else
spec:
  policies:
    - id: payroll
      provider: team                        # read at every decision: a new member counts at once
      params: {team: payroll, source: directory}
```

The keys of the payroll team are never in the release row. They can be a fixed list (`static`), the identities the host
issued when it bound the MAS (`issued`), or a team read from a directory at each decision (`team`), so a key provisioned
while the agent runs is authorized the moment the directory lists it.

On an A2A endpoint the same row goes in the `pipeline` of the listen row (`mas-ctl serve` builds it, starts it and stops
it with the listener):

```yaml
protocol: a2a
usage: listen
url: http://127.0.0.1:9100
pipeline:
  - layer: release
    params:
      authorize: payroll
      policy: {plugin: deny-pattern, params: {deny: ["salary"]}}
      timeout: 30
```

Bob asks about the weather: the reply goes out. Bob asks about the salary: the agent answers, the layer refuses the
reply, and Bob gets an A2A error with the code `denied` and none of the text. Alice, who the `payroll` policy allows, gets the answer.

## The rule behind it

A reply, a read of a task and a push are all exchanges: every message that crosses a protocol layer passes through the
layers above it. The release layer is one such layer: it acts on the reply of an `in` exchange (after the handler
returns) and on the payload of an `out` one (before the handler sends it). See
[Every message is an exchange](comm-stack.md#every-message-is-an-exchange) for the keys on the envelope and what the
A2A server sends.

## What the release layer does with each exchange

| Exchange | What it asks about |
| --- | --- |
| `in`, a reply (`task`, `get`, `list`, `cancel`, `manage`) | The reply, after the handler returned it |
| `out`, a push | The event, before it is posted |
| A stream | Nothing: it is refused before it starts (`streaming`) |
| A reply it cannot read (a framework's own object) | Nothing: it is refused (`unjudgeable`) |

The layer is on every door of an A2A endpoint: HTTP, gRPC and SLIM. See
[Every message is an exchange](comm-stack.md#every-message-is-an-exchange). On an A2A listen row the exposure turns the
streaming flag of the card off by itself.

## Providers (`release_policy` plugins)

| Provider | Params | Allows |
| --- | --- | --- |
| `deny-pattern` | `deny` (regular expressions searched in the text that leaves), `ignore_case` | Anything that matches no pattern, or goes to a recipient the layer's `authorize` policy allows (code `authorized`). A match is `denied` with the code `matched`. |

A policy of your own subclasses `ReleasePolicy` (`from_spec(params)` and `async decide(candidate)`) and is registered
under the type `release_policy` in a library manifest. The candidate is a frozen copy of what leaves: the agent, the
recipient, the destination, the operation and direction, the ids, the payload and the request's own metadata as bytes.

The policy can live outside MAS Lab. It imports only `mas.library.standard.lib.release_policy`, sits in a folder with a
`library.yaml` that lists `release_policy` under `types:` and the plugin under `plugins:`, and a lab or an app makes
that folder visible: a lab lists it under `lab.libraries`, an app keeps it at its root (see
[Library discovery](../library-discovery.md)). A row then names it like `deny-pattern`:
`policy: {plugin: <name>, params: {...}}`.

## What a policy is told afterwards

A policy may define `on_release(outcome)`. It is called once for each candidate with the final `status` (`allowed`,
`denied`, `timeout`, `cancelled`, `closed` or `error`) and the ids. Only an `allowed` outcome carries the content
(`payload`), so a consumer that shows what an agent said can read the outcomes instead of the raw events of the run,
which may hold what was refused. An outcome says the content was authorized, not that the network delivered it. A
failure inside `on_release` changes nothing about the decision.

## What it does when it cannot decide

A timeout, an exception, an answer that is not a `Decision`, a closed layer and a reply the layer cannot read are all a
refusal, with a short code (`timeout`, `error`, `closed`, `unjudgeable`). The policy's own error text is never kept: it
may hold the text it judged. A policy that ignores cancellation and answers ALLOW after its deadline releases nothing.
Every decision is one `release.decision` event with the actor, the operation, the direction, the outcome and the code,
and never the text, the recipient or a pattern.
