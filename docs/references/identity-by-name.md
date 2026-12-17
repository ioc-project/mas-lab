# Identity by name

You say which identity solution to use and who may call whom, by name. `mas-ctl` makes the keys and writes the rows.

## A small example

```yaml
apiVersion: flavour/v1
kind: Flavour
metadata: {name: signed}
spec:
  bind:
    agent_comm: [desk]            # the chain every agent rides (your own infra row)
    identity: did-key             # the solution, by name
    authorize:
      committee:                  # the agent or group that is called
        allow: [chair, members]   # the agents or groups that may call it
```

`chair` and `members` are agent ids or groups of your MAS (`members` can be `count: 1000`). Nothing else is written: no
key, no did, no list, no `Identity` or `Authorization` file.

To use `agentbridge` instead, change `did-key` to `agentbridge`. Nothing else changes.

## What mas-ctl does

When it binds the Flavour to the infra:

1. It writes one `Identity` record, `by-name`, for the scheme. Its key is `{per_agent_secret: identity-key}`
   ([Identity](identity.md#one-key-for-each-agent-of-a-group)): each agent gets its own key.
2. It makes each missing key with the `ed25519-seed` secret generator, in the file secret store. The key stays in the
   store. No agent, row, policy, event or log holds it.
3. It asks the scheme to `issue` for each agent: the subject (the did) that agent will show. It knows it because it
   made the key.
4. It writes one `static` policy for each `authorize` entry, `authorize-<called>`, that admits the subjects of the
   allowed names. A group is one name, so `count: 1000` is one policy and one list that every layer shares.
5. It puts an `identity` layer on top of the chain of every agent, and `authorize: authorize-<called>` on the layers of
   the agents that entry names.

`mas-ctl compile` shows it in its header, with the counts:

```text
# Identity by name (Flavour bind.identity, bind.authorize), expanded into plain rows:
#   Identity row 'by-name': scheme did-key, key {per_agent_secret: identity-key}: one key per agent (4 agents), made by ed25519-seed when missing, kept in the secret store
#   Authorization row 'authorize-chair' (static): the subjects ctl issued to member (3 agents), one shared list
#   identity layer (record 'by-name') on top of the chain of each agent that has one
#   authorize: authorize-chair on the identity layer of 1 agents (chair)
```

Compile does not make keys. The dids exist only when the keys do, at bind.

## Rules

- A name is an agent id or a group. An unknown name is refused, and the message lists what is known.
- An agent is named once as a called side. `committee` (a group) and `chair` (a member of it) together are refused.
- An agent that no `authorize` entry names has no policy. `did-key` and `agentbridge` do not serve without one, so it
  is not reachable by others (it can still call). Fail closed.
- `identity` alone, with no `authorize`, gives every agent an identity layer and no policy: nobody is served.
- `authorize` without `identity` is refused.
- `allow: []` allows nobody.
- A chain that already has its own `identity` row keeps it: your row wins for that agent.
- An allowed agent must be on a chain, since only then does it have an identity. Otherwise the bind says so.
- The scheme must be installed and declare the `issue` capability. A scheme that issues one subject to two agents is refused.
- The names `by-name` and `authorize-*` are taken: an infra file that declares them is refused.
- The object form `identity: {scheme: agentbridge, params: {audience: tools}}` sets other scheme params. `key` is not
  one of them.

## Where keys come from

The file secret store. With a store set up (`secrets.store: file`), the keys are made at the first bind and kept after
that. A name the operator lists in `secrets.generate` as `identity-key` keeps the operator's generator. With another
store (environment), nothing is made: put `identity-key-<agent id, lower case>` in it yourself, or the bind stops with
the missing secret named.

## Not covered

- `mas-ctl serve` binds one agent and the peers its own spec declares, so a name that is not among those is refused
  there. Name only those agents, or bind the whole MAS.
- Input chains (`bind.agents.<id>.input`, where a human talks to an agent) get no identity layer.
- Schemes that need more than a key (an issuer service, a badge) are not covered: write the `Identity` row yourself.
- The keys are made once and are not rotated.
