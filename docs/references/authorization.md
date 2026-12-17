# Authorization

An identity scheme says who a caller is. Authorization says whether that caller may talk to you. They are two
settings, in two places:

- **Authentication**: an `Identity` row names a scheme. The scheme checks a credential (a signature, a token).
- **Authorization**: an `Authorization` row holds policies. A policy answers one question: may this verified caller in?

A scheme that only proves a key (`did-key`, `agentbridge`) has no list of its own. Without a policy it refuses to
serve.

## A small example

```yaml
apiVersion: infra/v1
kind: Authorization
metadata: {name: who-may-call}
spec:
  policies:
    - id: team
      provider: static
      params: {allow: [did:key:z6Mk...alice, did:key:z6Mk...bob]}
```

A chain row names the policy:

```yaml
- id: node
  protocol: slim
  auth_mode: scheme
  scheme: agentbridge
  scheme_params: {key: {secret: agent-key}}
  authorize: team        # must be an id above; mas-ctl refuses an unknown id
```

Alice's key opens a message. Eve has a valid key that is not on the list: her token verifies, then the policy refuses
her, and the caller gets `refused:not_authorized`.

## Where it runs

1. The scheme verifies the credential (`identity.verify`).
2. Only then the policy decides (`identity.authorize`, `outcome` `ok` or `denied`, with a short `code` such as
   `listed` or `not_listed`). Every decision is one event. The event never holds a subject, a claim or a list.
3. On a SLIM link with `auth_mode: scheme`, the connection check uses the same policy, so there is one list. It
   admits a key when the policy is a finite list that holds it. A policy that is not a list (`humans`, a `team` whose
   source fails) admits every key that authenticates at connect and decides on each message. At connect the link
   emits no event (SLIM calls the check several times per token).

A policy that cannot answer (an error, a timeout) denies with code `unavailable`.

## No policy

A scheme that admits any holder of a valid key (`did-key`, `agentbridge`; flag `ADMITS_ANY_HOLDER`) refuses to serve
a row that has no `authorize`. On a SLIM link the start fails with `refused:no_policy`. To let any authenticated
caller in, say so:

```yaml
- {id: open, provider: any-authenticated}
```

Schemes with their own admission (a badge issuer, `none`) keep their behaviour with no policy.

## Providers (`authorizer` plugins)

| Provider | Params | Allows |
| --- | --- | --- |
| `static` | `allow` (subjects), `humans` (human ids) | A subject in `allow`, or a caller whose verified `human` claim is in `humans`. Needs at least one key; `allow: []` allows nobody. |
| `any-authenticated` | none | Every caller whose credential verified. |
| `team` | `team`, `source`, `match` (`subject` or `human`) | A member of an external team. `source` names a service the host gives; it is read at every decision. No source reachable: denied. |
| `all` | `policies` (ids) | A caller every listed policy allows. |
| `any` | `policies` (ids) | A caller one listed policy allows. |

`team` reads a service by name from the host (a library host or a test gives it). `mas-ctl` has no real team source,
so a `team` row in a plain `mas-ctl` run fails closed. Combining rows may not name themselves, directly or through
each other.

To add a provider, write an `authorizer` plugin: `from_spec(params, ctx)`, `decide(subject, claims)` returning a
decision, and `subjects()`.

## Commands

`mas-ctl validate` checks an `Authorization` file (the provider is installed, the params fit, named ids exist, no
loops). `mas-ctl identity list` shows each policy and the agents that use it. `mas-ctl identity check` reports
policy problems.

## Not covered

- A provider for an external policy decision point.
- A real team source in `mas-ctl`.
- A warning from `mas-ctl identity check` for a did-key row without `authorize` (the start refuses it).

## Checking a provider

A provider is checked with the `authorizer` conformance kit: `mas-ctl verify --plugin NAME --kind authorizer`, or a pytest class that subclasses `mas.testkit.contracts.authorizer.AuthorizerConformance`. It holds a provider to the properties above: a caller outside a finite list is denied, a failing source or policy never allows, the claims are left alone, and the same caller gets the same answer.
