<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# agentbridge — identity scheme

| Field | Value |
|-------|--------|
| **Alias** | `agentbridge` |
| **Kind** | identity_scheme |
| **URN** | `mas.identity_scheme.agentbridge` |
| **Implementation** | `AgentBridge` in `library_ioa.plugins.identity.agentbridge` |
| **Capabilities** | `verify`, `describe` |

The [`did-key`](did_key.md) scheme (key, DID-JWT) plus what the AGNTCY agentbridge adds. These are that
project's own conventions, not standards: use this scheme only to talk to agentbridge.

| Param | Meaning |
|-------|---------|
| `key`, `audience`, `ttl` | As in `did-key`. |
| `seal_to` | A `did:key`. `present` returns the message text sealed to it (`Evidence.payload`) and asks the A2A layer to send `a2a-dst-did: <did>` as message metadata (`Evidence.meta` `a2a/message-metadata`). |
| `binding` | Secret ref to a binding certificate issued elsewhere for this agent's did (see below). Optional. |
| `human_key` | Secret ref to an OpenSSH Ed25519 private key. Optional. |
| `human_key_passphrase` | Secret ref to the passphrase of an encrypted `human_key` (reading one needs the `bcrypt` package). Optional. |
| `require_seal` | Refuse a message that is not a sealed envelope. Default: on when `seal_to` is set, else off (a plain bearer token is then accepted too; it is not bound to the message body). |

```yaml
- id: team
  scheme: agentbridge
  params:
    key: {secret: agent-key}
    seal_to: did:key:z6Mk...               # the peer that wants a DID proof on every message
    human_key: {secret: human-ssh-key}     # binds what this agent sends to its human
```

The scheme gives the identity of a SLIM app (`slim_identity()`; see SLIM `auth_mode: scheme`): the
self-issued DID-JWT of the AGNTCY agentbridge, with `aud` `polis-slim-did-jwt/v1` (the audience of that channel; a call does not accept such a token), a `pubkey` claim that binds the
app's session signing key, and a 300 s lifetime. Which keys are admitted is the `authorize` policy of the row (the same one that checks messages); the agent's own did is always admitted.

A peer that asks for a DID proof on every message (agentbridge does) takes the task text as a signed envelope.
`seal(body, audience, now)` makes one (the scheme param `seal_to`, a `did:key`, makes `present` return the message text sealed to it as `Evidence.payload`, with the destination in `Evidence.meta` `a2a/dst-did`; the `a2a-rpc` layer puts it on the wire, see [a2a-rpc](../a2a/a2a-rpc.md)): the body with a one-time id, the time and the target did, signed by the key.
`open_seal(data, self_did, now, seen)` checks one: the signature holds, the seal is at most 300 s old, it
names this agent (its audience is this agent's did; a seal with no audience is refused) and its id (at most 128
characters) was not seen before. Seen ids are kept in memory, at most 100 000 for 600 s each; a full cache refuses new
seals, and a restart forgets them, so a seal that is still fresh at a restart can be opened twice. The format is the one of the AGNTCY agentbridge
(its `seal_and_sign` and `verify_and_open`). `present` with `seal_to` and no message text refuses (it never falls back to the
bearer token).

A listener that admits agents by human DID (agentbridge `AGENTBRIDGE_MEMBER_HUMAN_DIDS`) wants a binding too: a
certificate, `POLIS-AGENT-BINDING/1`, in which the human key signs "this did is my agent, until this time". It rides
inside the signed body, in front of the message. With `binding`, `seal` attaches that certificate as it is, after
checking that it names this agent, has not expired and verifies. With `human_key`, `seal` issues a fresh one for this
agent, valid 300 s. `binding` wins when both are set; with neither, `seal` sends no binding. `open_seal` returns
`(sender did, body, human did)`: a binding must verify and name the sender, and the human did is empty when there is
none. `human_did(key_text)` prints the did of an OpenSSH key, the same as `agentbridge slim whoami`. The certificate
is the one of the AGNTCY agentbridge (`issue_binding` and `verify_binding`). A certificate whose `not_after` is more
than 7 days ahead, or whose name is not 1 to 64 characters of letters, digits and `._:@/ -`, is refused. A certificate cannot be revoked: it
holds until `not_after`, so keep it short.

A verified binding puts the human in the claims (`human`), so a policy can allow by human (`humans` of the `static`
provider). The binding is the sender's own claim: a throwaway key can bind itself to any human. Allow a human only
together with the keys you trust (`all` of a `static` with `allow` and one with `humans`).

The nonce is spent last. `verify` checks the signature, the age, the target and that the nonce is new, and writes
nothing. The identity layer then runs the authorization policy, and only for an accepted sender calls the `commit`
that `verify` returned (`Verified.commit`), which stores the nonce. A key the policy refuses never fills the cache. A
sender the policy accepts still can: the cache holds 100 000 nonces for 600 s, and there is no per-sender budget. A
host that calls `verify` itself must call `commit` or the seal is not recorded.

## Compatibility

- **Origin.** The AGNTCY agentbridge (a Rust project, `agntcy/shadi`), read from its README and docs. Its source is
  not on this machine. The scheme builds on [`did-key`](did_key.md) (RFC 8032 Ed25519, RFC 7519 JWT).
- **Reimplemented, and why.** The envelope (`seal` and `open_seal`), the human binding (`issue_binding` and
  `verify_binding`), the replay cache and the SLIM app token are all ours: agentbridge is Rust and no Python SDK
  of it is known (not verified that none exists), so there is nothing to wrap. Only `cryptography` (Ed25519) and
  `slim-bindings` (the identity provider class) are used.
- **Version.** agentbridge: not pinned (no release or commit is recorded). `slim-bindings` 3.5.0 is locked.
- **Conformance run.** The identity scheme kit passes for this scheme. Two golden vectors in the tests,
  `RUST_ENVELOPE` and `RUST_CERT`, are said in their comments to come from the Rust tool; their source and the
  agentbridge version that made them are **not verified**. The tests open the envelope and check that this code
  issues the same certificate byte for byte. No published agentbridge conformance suite is known.
- **Not verified.** Interop with a live agentbridge (a message captured from the real tool, with its commit id).
- **Wire identifiers kept.** `POLIS-DID-PROOF/1`, `POLIS-AGENT-BINDING/1`, the `a2a-dst-did` metadata key, the SLIM
  audience `polis-slim-did-jwt/v1`, the `pubkey` claim, a 300 s token lifetime, a 7 day binding cap.
