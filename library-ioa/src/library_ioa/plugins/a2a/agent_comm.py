from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, ClassVar

from mas.library.standard.lib.comm.capabilities import capability_set
from mas.library.standard.lib.comm.context import outgoing_context
from mas.library.standard.lib.comm.headers import merge_headers
from mas.library.standard.lib.stack import Carrier, Unauthenticated
from mas.library.standard.lib.stack.layer import LinkIdentity
from mas.runtime.contracts.agent_comm import AgentCommContract, AgentCommError, SendContext, current_session
from mas.runtime.contracts.carried import UNSUPPORTED, CarriedRefusal, Offer, Packet, Profile
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import Probe, timed_probe, typed_failure, typed_requested

from library_ioa.plugins.a2a.carried_state import (
    activation_header,
    declaration_from_card,
    profile_from_card,
    to_metadata,
)
from library_ioa.plugins.a2a.carrier import A2A_CARRIER
from library_ioa.plugins.a2a.client import A2AClient, peer_error
from library_ioa.utils.http_headers import sendable

logger = logging.getLogger(__name__)


def extension_uris(card: Mapping[str, Any]) -> list[str]:
    """The URIs of the extensions an agent card declares under ``capabilities.extensions``."""
    declared = (card.get("capabilities") or {}).get("extensions") or []
    return [str(item["uri"]) for item in declared if isinstance(item, Mapping) and item.get("uri")]


def skill_ids(card: Mapping[str, Any]) -> list[str]:
    """The ids of the skills an agent card declares."""
    return [str(item["id"]) for item in card.get("skills") or [] if isinstance(item, Mapping) and item.get("id")]


def peer_failure(exc: BaseException) -> BaseException:
    """*exc* of a failed A2A call as a typed :class:`ClassifiedFailure`, with ``sent`` from where it happened.

    The text is :func:`peer_error`'s (a closed reason, never the peer's words). A card that could not be read failed
    before the message was built (``sent`` False); a timeout is transient and sent unless it was the connect that timed
    out; an answer from the peer is an application failure. Our own refusals (``AgentCommError``) stay as they are:
    they are not the transport's."""
    from a2a.client.errors import A2AClientTimeoutError, AgentCardResolutionError

    named = peer_error(exc)
    if named is exc and not isinstance(exc, ClassifiedFailure):
        return exc
    failure = typed_failure(exc, message=str(named))
    if isinstance(exc, A2AClientTimeoutError) and failure.code == "ERROR":
        failure = ClassifiedFailure(str(named), failure_class=FailureClass.TRANSIENT, code="TIMEOUT")
        failure.sent = typed_failure(exc).sent
    if isinstance(exc, AgentCardResolutionError):
        failure.sent = False
    return failure


class A2AAgentComm(LinkIdentity, AgentCommContract):
    """Reach a remote peer using the A2A protocol and official SDK client.

    A2A has no inform/ask wire. Only ``task`` is honoured. Other intents
    raise rather than going out as an ordinary task.
    """

    @classmethod
    def row_issue(cls, row: dict[str, Any]) -> str | None:
        """Why an Application row cannot be used here (it asks for the gRPC transport and the extra is missing)."""
        from library_ioa.plugins.a2a.grpc_extra import a2a_grpc_needed_message, a2a_row_grpc_reason, grpc_is_importable

        reason = a2a_row_grpc_reason(row)
        return None if reason is None or grpc_is_importable() else a2a_grpc_needed_message(reason)

    HONOURED_SEND_INTENTS = frozenset({"task"})
    # One peer at a time, by name: A2A has no groups, no broadcast and no delivery guarantee beyond the request.
    CAPABILITIES: ClassVar[dict[str, bool]] = capability_set(unicast=True)
    # The peer learns its caller only from the identity the node verified (see a2a-rpc.md), never from what this link
    # says: the link puts no sender on the wire for the receiver to read.
    USES: ClassVar[frozenset[str]] = frozenset({"delegation.send_wait", "delegation.headers"})  # a call, never a sender
    plugin_id = "a2a"
    CARRIER: ClassVar[Carrier | None] = A2A_CARRIER

    @classmethod
    def declared_capabilities(cls, params: Mapping[str, Any], *, registry: Any = None) -> dict[str, bool]:
        """Off unless the deployment sets ``carried_state: true``; ``signed_only`` (default true): signed state only.
        Carried state is claimed only when the deployment says the carried-state extension is in use (the peer's
        card still has to list it): never by default, so a link that cannot negotiate is not taken for one that can."""
        del registry
        on = bool(params.get("carried_state", False))
        return capability_set(unicast=True, carries=on, negotiate=on)

    def capabilities(self) -> dict[str, bool]:
        return capability_set(unicast=True, carries=self.carried_state, negotiate=self.carried_state)

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, Any] | None = None,
        timeout: float | None = None,
        allowed_origins: list[str] | None = None,
        services: Mapping[str, str] | None = None,
        carried_state: bool = False,
        signed_only: bool = True,
        typed_errors: bool = False,
    ) -> None:
        # off: a failed send raises ``AgentCommError``. on: a failure of the transport is raised as a
        # ``ClassifiedFailure`` whose ``sent`` says whether the message left (a route stage fails over on it).
        self.typed_errors = bool(typed_errors)
        self.carried_state = bool(carried_state)
        self.signed_only = bool(signed_only)
        # service name -> the media type of the part that carries it; the peer's card lists the same types
        self.services = {str(name): str(media) for name, media in (services or {}).items()}
        self.endpoint = url
        self._client = A2AClient(url=url, headers=headers, timeout=timeout, allowed_origins=allowed_origins)
        self._client.peer_id = url

    async def apeer_facts(self, target_agent_id: str) -> Mapping[str, Any]:
        """The extension URIs and skill ids the peer's agent card declares (the card is fetched once and kept).

        A card that cannot be read is no facts: the send itself reports the failure.
        """
        del target_agent_id
        try:
            card = await self._client.aget_agent_card()
        except Exception:
            logger.debug("agent card unavailable for peer facts", exc_info=True)
            return {}
        return {"extensions": extension_uris(card), "skills": skill_ids(card)}

    async def anegotiate(self, target_agent_id: str, sender: str, offer: Offer) -> Profile:
        """Carried state, negotiation from the peer's card (spec 8.2): the card is the accept. The peer repeats the
        same settlement on the offer each message carries, so no round trip is needed and nothing is trusted that the
        peer's own declaration does not say."""
        del target_agent_id, sender
        if not self.carried_state:
            raise CarriedRefusal(UNSUPPORTED, "this A2A link is not set up for carried state")
        try:
            card = await self._client.aget_agent_card()
        except Exception as exc:
            raise CarriedRefusal(UNSUPPORTED, "the peer's card cannot be read") from exc
        return profile_from_card(declaration_from_card(card), offer)

    async def aprobe(self, target_agent_id: str) -> bool:
        """Fetch the remote agent card afresh: the peer answers, or this raises."""
        del target_agent_id
        try:
            await self._client.aget_agent_card(fresh=True)
        except Exception as exc:
            self._client.reset()
            raise peer_error(exc) from None
        return True

    async def listing(self) -> tuple[str, ...]:
        """The skill ids the peer's agent card declares (the card is fetched afresh). A failure is typed."""
        try:
            card = await self._client.aget_agent_card(fresh=True)
        except Exception as exc:
            self._client.reset()
            failure = peer_failure(exc)
            raise (
                failure if isinstance(failure, ClassifiedFailure) else typed_failure(exc, message=str(failure))
            ) from None
        return tuple(dict.fromkeys(skill_ids(card)))

    async def alist_agents(self) -> list[str]:
        """The agent ids this link serves, for ``scan_peers``: the name of the peer's agent card (fetched afresh). A
        card that cannot be read is a typed failure (``sent`` False); a card with no name serves none."""
        try:
            card = await self._client.aget_agent_card(fresh=True)
        except Exception as exc:
            self._client.reset()
            failure = peer_failure(exc)
            raise (
                failure if isinstance(failure, ClassifiedFailure) else typed_failure(exc, message=str(failure))
            ) from None
        name = str(card.get("name") or "").strip()
        return [name] if name else []

    async def probe(self) -> Probe:
        """Whether the peer answers for its agent card. Never raises."""
        return await timed_probe(lambda: self.aprobe(""))

    def stop(self) -> None:
        self._client.close()

    def honoured_send_intents(self) -> frozenset[str]:
        return self.HONOURED_SEND_INTENTS

    def honoured_send_services(self) -> frozenset[str]:
        return frozenset(self.services)

    async def asend(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
    ) -> str:
        kind = str(getattr(context, "intent", None) or "task").strip().lower() or "task"
        if kind not in self.HONOURED_SEND_INTENTS:
            raise AgentCommError(f"intent {kind!r} is not supported")
        # The sender is what the link says it speaks for. ``context.sender`` is caller supplied and not trusted.
        sender = str(self.agent_id or "")
        context_id = outgoing_context(context_id, sender, str(target_agent_id), kind)
        explicit = headers if headers is not None else (dict(context.headers) if context is not None else None)
        # Hop-safe ambient keys, then this send's headers. A framing header raises before anything is sent.
        call_headers = sendable(merge_headers(explicit))
        # protocol metadata a layer set (namespaced keys) rides next to the mas.* ids; a layer's hook answers an
        # auth-required task on the task it came from
        extra = dict(context.metadata) if context is not None else {}
        if context is not None and context.carried:
            if not self.carried_state:
                raise CarriedRefusal(UNSUPPORTED, "this A2A link is not set up for carried state")
            packet = Packet.from_bag(context.carried)
            if self.signed_only and not packet.profile.signed:
                # opt-in and strict: this hop leaves the process, so unsigned state is not sent unless the row says so
                raise CarriedRefusal(UNSUPPORTED, "this A2A link carries state only when the hop is signed")
            extra.update(to_metadata(packet))
            call_headers = {**call_headers, **activation_header()}
        hook: dict[str, Any] = {}
        service = str(context.service or "") if context is not None else ""
        if service:
            if service not in self.services:
                raise AgentCommError(f"service {service!r} is not supported")
            hook["media_type"] = self.services[service]
        if context is not None and context.session_hook is not None:
            hook["session_hook"] = context.session_hook
        if context is not None and context.message_id:
            # a layer above resends the same message after a challenge: same id, so a verifier binding to it agrees
            hook["message_id"] = context.message_id
        from library_ioa.plugins.a2a.hooks import bound_identity

        session = current_session()
        try:
            with bound_identity(sender, str(target_agent_id or ""), session):
                response = await self._client.asend_message(
                    task,
                    context_id=context_id,
                    headers=call_headers,
                    metadata={
                        **extra,
                        "mas.correlation_id": str(correlation_id),
                        "mas.caller_call_id": caller_call_id,
                        **({"mas.session": session} if session else {}),
                    },
                    **hook,
                )
        except Unauthenticated:
            raise  # a layer above answers the challenge; it is not a failure of the send
        except Exception as exc:
            if self.typed_errors or typed_requested():
                raise peer_failure(exc) from None
            raise peer_error(exc) from None

        status = str(response.get("status") or "").lower()
        if status in {"failed", "error"}:
            raise AgentCommError(f"remote A2A task {status}")
        result: Any = response.get("result", response)
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            task_text = _task_text(result.get("task"))
            if task_text:
                return task_text
            message = result.get("message")
            if isinstance(message, dict):
                parts = message.get("parts") or []
                text = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
                if text:
                    return text
            if isinstance(message, str):
                return message
            parts = result.get("parts") or []
            text = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
            if text:
                return text
        return str(result)


def _task_text(task: Any) -> str:
    """The reply text of a task result: its artifacts, else the text of its status message."""
    if not isinstance(task, dict):
        return ""

    def parts_text(parts: Any) -> str:
        return "".join(str(p.get("text") or "") for p in parts or [] if isinstance(p, dict))

    artifacts = "".join(parts_text(a.get("parts")) for a in task.get("artifacts") or [] if isinstance(a, dict))
    if artifacts:
        return artifacts
    message = (task.get("status") or {}).get("message")
    return parts_text(message.get("parts")) if isinstance(message, dict) else ""
