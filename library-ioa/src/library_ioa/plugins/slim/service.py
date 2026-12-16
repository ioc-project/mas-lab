#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The SLIM layer's shared service: one node connection actor for every agent on a stack."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mas._dist import extra_hint
from mas.library.standard.lib import authorize as policies
from mas.library.standard.lib.comm.names import parse_name
from mas.library.standard.lib.identity.contract import IdentityError
from mas.library.standard.plugins.identity.layer import lookup_scheme
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.secrets import SecretRef, current_resolver
from mas.runtime.secrets.ref import is_ref, parse_secret_ref

from library_ioa.plugins.identity.slim_identity import SlimIdentity
from library_ioa.plugins.slim.actor import ConnectionActor
from library_ioa.plugins.slim.bindings import load_slim_bindings
from library_ioa.plugins.slim.endpoint import require_secret, use_insecure_client_config

PARAMS = frozenset(
    {
        "url",
        "identity",
        "secret",
        "dev",
        "timeout_s",
        "reply_timeout_s",
        "auth_mode",
        "max_message_size",
        "scheme",
        "scheme_params",
        "authorize",
        "tls_ca",
        "tls_cert",
        "tls_key",
    }
)
AUTH_MODES = ("shared_secret", "scheme")


def _why(exc: IdentityError) -> str:
    """``code`` and ``reason`` of an identity error: it holds no value, only a closed code and a short slug."""
    return ":".join(part for part in (exc.code, exc.reason) if part)


def _did_key_hint() -> str:
    return f"needs slim-bindings>=3.5; install the did-key extra: {extra_hint('did-key', file=__file__)}"


def _build_scheme(name: str, params: Mapping[str, Any] | None) -> SlimIdentity:
    cls = lookup_scheme(str(name or ""))
    if cls is None:
        raise AgentCommError(f"SLIM layer: unknown identity scheme {name!r}")
    try:
        scheme = cls.from_spec(dict(params or {}))
    except IdentityError as exc:  # code and reason only, never a value
        raise AgentCommError(f"SLIM layer: identity scheme {name!r} cannot be built ({_why(exc)})") from exc
    except Exception as exc:  # the params may hold secret references: say what failed, not what they hold
        raise AgentCommError(f"SLIM layer: identity scheme {name!r} cannot be built ({type(exc).__name__})") from None
    if not isinstance(scheme, SlimIdentity):
        raise AgentCommError(f"SLIM layer: identity scheme {name!r} cannot be a SLIM app identity")
    return scheme


class SlimService:
    """One ``ConnectionActor`` that every agent's ``SlimAgentComm`` on a stack uses.

    A stack creates it once (``SlimAgentComm.shared_service``), starts it
    before the first agent and closes it after the last. ``secret`` is a
    SecretRef (or a literal from the CLI ``--secret-file`` path).

    ``auth_mode`` ``scheme`` takes the identity of every app from an identity scheme
    (``scheme``, ``scheme_params``) that implements ``SlimIdentity``, instead of
    the shared secret. ``authorize`` (the policy the host inlines from the row's ``authorize: <id>``) says who may
    connect: a policy that is a finite list of subjects admits those, any other policy admits every caller the
    scheme verified and leaves the decision to the message-level check. ``services`` are the handles a policy reads.
    """

    def __init__(
        self,
        *,
        identity: str = "",
        url: str = "",
        secret: SecretRef | str = "",
        dev: bool = False,
        timeout_s: float = 2.0,
        reply_timeout_s: float = 120.0,
        auth_mode: str = "shared_secret",
        max_message_size: int | None = None,
        scheme: str = "",
        scheme_params: Mapping[str, Any] | None = None,
        authorize: Mapping[str, Any] | None = None,
        services: Mapping[str, Any] | None = None,
        tls_ca: str = "",
        tls_cert: str = "",
        tls_key: str = "",
    ) -> None:
        address = str(url or "").strip()
        if not address:
            raise AgentCommError("SLIM layer requires url")
        self.auth_mode = str(auth_mode or "shared_secret")
        if self.auth_mode not in AUTH_MODES:
            raise AgentCommError(f"SLIM layer auth_mode must be one of {', '.join(AUTH_MODES)}")
        self.scheme: Any = None
        self.authorizer: policies.Authorizer | None = None
        self._secret_ref: SecretRef | None = None
        self._secret_literal = ""
        if self.auth_mode == "scheme":
            if secret:
                raise AgentCommError("SLIM layer auth_mode scheme takes scheme and scheme_params, not secret")
            self.scheme = _build_scheme(scheme, scheme_params)
            if authorize is not None:
                try:
                    self.authorizer = policies.build(authorize, services=services)
                except policies.AuthorizeError as exc:
                    raise AgentCommError(
                        "SLIM layer: the authorize policy table cannot be built (see the cause)"
                    ) from exc
        else:
            if authorize is not None:
                raise AgentCommError("SLIM layer authorize needs auth_mode scheme")
            if scheme or scheme_params:
                raise AgentCommError("SLIM layer scheme and scheme_params need auth_mode scheme")
            if is_ref(secret):
                self._secret_ref = parse_secret_ref(secret, field="secret")
            else:
                self._secret_literal = require_secret(str(secret))
        for label, seconds in (("timeout_s", timeout_s), ("reply_timeout_s", reply_timeout_s)):
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
                raise AgentCommError(f"SLIM layer {label} must be a positive number of seconds")
        if max_message_size is not None and (
            isinstance(max_message_size, bool) or not isinstance(max_message_size, int) or max_message_size <= 0
        ):
            raise AgentCommError("SLIM layer max_message_size must be a positive number of bytes")
        parts = parse_name(str(identity or "").strip().strip("/")) if str(identity or "").strip() else ()
        if len(parts) != 3:
            raise AgentCommError(f"SLIM layer identity must be a three-part org/ns/service name, got {identity!r}")
        if "." in parts[2]:
            raise AgentCommError(f"SLIM service cannot contain '.': {parts[2]!r}")
        self.identity = "/".join(parts)
        self.max_message_size = max_message_size
        tls = (tls_ca, tls_cert, tls_key)
        if any(tls):
            if not all(isinstance(path, str) for path in tls) or not tls_ca or bool(tls_cert) != bool(tls_key):
                raise AgentCommError("SLIM layer needs tls_ca (a CA file) for tls_cert and tls_key, which go together")
            if dev:
                raise AgentCommError("SLIM layer tls_ca, tls_cert and tls_key are not for a link with dev")
            if use_insecure_client_config(address):
                raise AgentCommError("SLIM layer tls_ca, tls_cert and tls_key need an https url")
            if missing := [path for path in tls if path and not Path(path).is_file()]:
                raise AgentCommError(f"SLIM layer TLS file {missing[0]!r} is not a file")
        self.actor = ConnectionActor(
            tls=tls if any(tls) else None,
            endpoint=address,
            dev=bool(dev),
            timeout_s=float(timeout_s),
            reply_timeout_s=float(reply_timeout_s),
            name=self.identity,
        )
        self._started = False

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> SlimService:
        unknown = set(params) - PARAMS
        if unknown:
            raise AgentCommError(f"SLIM layer: unknown params {sorted(unknown)}")
        return cls(**dict(params))

    def reveal_secret(self) -> str:
        """The shared secret, revealed at the call that needs it."""
        if self._secret_ref is not None:
            value = current_resolver().reveal(self._secret_ref)
            return require_secret(value)
        return require_secret(self._secret_literal)

    def admit(self) -> Callable[[str], bool] | None:
        """Whether a verified peer may connect, from the policy; ``None`` when the link has no policy.

        A policy that lists its subjects admits those; one that does not admits every caller the scheme verified (the
        per-message check decides). A policy that fails to answer admits nobody.
        """
        policy = self.authorizer
        if policy is None:
            return None

        def admit(subject: str) -> bool:
            try:
                allowed = policy.subjects()
            except Exception:
                return False
            return allowed is None or subject in allowed

        return admit

    async def create_app(self, sb: Any, service: Any, name: Any) -> Any:
        """The app of ``name`` on ``service``, authenticated by this service's mode. The secret is revealed in a
        thread: a secret store may run a program, and the loop is shared by every agent."""
        if self.scheme is None:
            return service.create_app_with_secret(name, await asyncio.to_thread(self.reveal_secret))
        provider, verifier = await asyncio.to_thread(self.scheme.slim_identity, self.admit())
        return await service.create_app_with_custom_identity_async(name, provider, verifier, sb.Direction.BIDIRECTIONAL)

    def __repr__(self) -> str:
        return f"SlimService(identity={self.identity!r})"

    def start(self) -> None:
        if not self._started:
            sb = load_slim_bindings() if self.scheme is not None or self.actor.tls else None
            if self.actor.tls and not hasattr(sb, "TlsClientConfig"):
                raise AgentCommError(f"SLIM layer tls_ca, tls_cert and tls_key {_did_key_hint()}")
            if self.scheme is not None:
                if not hasattr(sb, "IdentityProvider"):
                    raise AgentCommError(f"SLIM layer auth_mode scheme {_did_key_hint()}")
                try:
                    self.scheme.slim_identity(self.admit())
                except IdentityError as exc:  # a key that cannot sign stops the start, not the first app
                    raise AgentCommError(f"SLIM layer: the identity scheme gives no identity ({_why(exc)})") from exc
                except Exception as exc:
                    raise AgentCommError(
                        f"SLIM layer: the identity scheme gives no identity ({type(exc).__name__})"
                    ) from None
            elif self._secret_ref is not None:
                from mas.runtime.secrets.errors import SecretMissing

                if not current_resolver().describe(self._secret_ref).present:
                    raise SecretMissing(self._secret_ref)
            else:
                require_secret(self._secret_literal)
            self.actor.start()
            self._started = True

    def close(self) -> None:
        self.actor.stop()
        self._started = False
