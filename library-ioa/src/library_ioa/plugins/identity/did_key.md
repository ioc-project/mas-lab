<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# did-key — identity scheme

| Field | Value |
|-------|--------|
| **Alias** | `did-key` |
| **Kind** | identity_scheme |
| **URN** | `mas.identity_scheme.did_key` |
| **Implementation** | `DidKey` in `library_ioa.plugins.identity.did_key` |
| **Capabilities** | `verify`, `describe` |

An agent is its own Ed25519 key. Its identity is the `did:key` of that key (`did:key:z` + base58btc of the multicodec
`0xed01` and the 32 public bytes). To show it, the holder signs a short-lived DID-JWT and sends it as
`authorization: Bearer <jwt>`: header `{alg: EdDSA, typ: JWT, kid: <did>}`, claims `iss` = `sub` = `<did>`, `iat`,
`nbf`, `exp`, `aud`. The verifier checks the signature first and checks the signature and then requires `iat` and `exp` (finite numbers; `NaN` and `Infinity` are refused),
`iat` and `nbf` not in the future (30 s skew), a lifetime `exp - iat` of at most its own `ttl` plus 30 s, and `aud`
equal to its audience. A token with another `aud`, or none, is refused; so is a token that carries a `pubkey` claim (a
SLIM app token is for that channel, not a bearer for a call). The audience is never empty: with no `audience` param it is
the call's target, and with neither the call is refused. A `kid` that is not a `did:key` of a valid key (including a point of small order) is refused. A verified caller's subject is its `did:key`. The host clock (`now`) is required; a verifier without one
refuses.

| Param | Meaning |
|-------|---------|
| `key` | Secret ref to the private key: a PKCS#8 PEM, or a base64 32-byte Ed25519 seed (the form a keychain keeps). Never in the spec. |
| `audience` | The `aud` the holder puts in its token and the verifier requires. Absent: the call's audience target. |
| `ttl` | Seconds a token is valid, 30 to 86400, default 300. A verifier accepts a lifetime of at most `ttl` plus 30 s, so peers use the same `ttl`. |

```yaml
- id: team
  scheme: did-key
  params:
    key: {secret: agent-key}
```

The scheme proves a key, nothing more: any holder of a valid key verifies (`ADMITS_ANY_HOLDER`). Who may call is an
[`Authorization`](../../../../../docs/references/authorization.md) policy named by `authorize` on the chain row. A row
with no policy refuses to serve; the policy `any-authenticated` says anyone.

Nothing here is specific to one stack. The conventions of the AGNTCY agentbridge (signed-message envelope, human
binding, SLIM app token) are the [`agentbridge`](agentbridge.md) scheme, which extends this one.

## Compatibility

- **Origin.** The `did:key` method (the W3C DID method spec, Ed25519 form: multicodec `0xed01`, base58btc, `z` prefix),
  Ed25519 as in RFC 8032, and the JWT and JWS formats of RFC 7519 and RFC 7515 (`alg` EdDSA). Nothing is derived from
  a project's source.
- **Wrapped.** The Ed25519 keys and the signature check are `cryptography` (locked 49.0.0); the JWT encoding, the
  header and the signature check are PyJWT (locked 2.14.0, extra `did-key`). The version is a floor (`PyJWT>=2.8`),
  not a pin.
- **Ours, and why.** The `did:key` text codec (base58btc and the multicodec prefix, about 15 lines): no Python
  base58 or multiformats library is in the lock, so none was added. The refusals the contract needs and no library
  does: a finite `iat` and `exp`, `aud`, no `pubkey` claim, a lifetime of at most `ttl` plus the skew, the injected
  host clock (PyJWT's own time checks are turned off), a canonical base64url token, and the refusal of a member
  key of small order (`cryptography` accepts those).
- **Conformance run.** The identity scheme kit (`SchemeConformance`) passes for this scheme, with a fixed test key.
  RFC 8032 test vector 1 and its published `did:key` (`z6MktwupdmLXVVqTzCw4i46r4uGyosGXRnR3XjN4Zq7oMMsw`) are
  checked in `test_did_key.py`.
- **Not verified.** The W3C `did:key` test vectors and the RFC 8037 EdDSA JWT examples are not run (not local).
  No DID-JWT interop run against another implementation.
- **Wire identifiers kept.** `did:key:z`, multicodec `0xed01`, JWT `alg` EdDSA, `kid` = the did.
