#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Invariant checks of the identity contract: properties that must hold for ANY input, not for one scripted example.

:class:`SchemeInvariants` is a mixin that :class:`~mas.testkit.contracts.identity.SchemeConformance`
inherits, so a scheme author gets these checks with no more hooks than before (one optional hook, ``expiry_probe``).
The checks come in three kinds:

* *fuzzed* (``hypothesis``, derandomized so a failure replays): a well-typed but hostile request never makes
  ``present`` return invalid evidence, raise anything but an ``IdentityError``, or mutate its input; garbage never
  verifies and never leaves a verifier unable to accept its valid caller; a delegation request is refused whenever
  it would widen;
* *metamorphic*: a later clock never gets stale evidence; two concurrent calls do not see each other; reusable evidence
  does not depend on anything outside the host's cache key; a tampered credential is refused;
* *resource*: no randomness outside ``verify``, and a verifier or a wallet does not grow without bound when asked for
  ever more challenges or evidences.

Each check names the invariant it holds in its docstring. The checks read the hooks and helpers of ``SchemeConformance``
(``make_scheme``, ``requests``, ``valid_inbound`` ...); they add flags a mock may set, each documented where it is
read.
"""

from __future__ import annotations

import asyncio
import collections
import copy
import math
import os
import random
import secrets
import sys
import types
import uuid
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, cast

import pytest
from mas.library.standard.lib.identity.contract import (
    CAP_DELEGATE,
    CAP_DESCRIBE,
    CAP_HANDSHAKE,
    CAP_REVOKE,
    CAP_SIGN,
    MAX_DELEGATION_DEPTH,
    ChallengeRequired,
    Delegation,
    Delegator,
    Describer,
    Evidence,
    Grant,
    HandshakeContext,
    Handshaker,
    IdentityError,
    IdentityScheme,
    Inbound,
    PresentRequest,
    Revoker,
    Verifier,
)
from mas.library.standard.lib.identity.rules import check_narrowing, check_verified
from mas.testkit.mocks.identity import MOCK_NOW

#: Another identity id no wallet holds.
GHOST = "no-such-identity-3b9d"

#: Clock values a hostile caller may supply. Finite, so the host's own clock check is not what is under test.
_ODD_NOWS = (0.0, -5.0, 1.0e6, 1_000_000.0, 1_700_000_000.0, 4.0e9)

#: How many asks a bounded-growth check makes before and after its checkpoint.
_GROWTH_FIRST = 3000
_GROWTH_LAST = 12000


def _kit() -> Any:
    """The conformance module, imported late: it imports this one."""
    from mas.testkit.contracts import identity

    return identity


# --- the guards and measures the checks use --------------------------------------------------------


@contextmanager
def forbid_entropy(*modules: str) -> Iterator[None]:
    """For the block, drawing randomness raises when any frame of the call stack belongs to ``modules``.

    Covers ``os.urandom``, ``uuid.uuid4``, ``secrets.token_*`` and ``randbits``, the ``random`` module functions and
    ``random.SystemRandom``. An instance of ``random.Random`` seeded by the scheme is not seen (it is deterministic
    when seeded, and the determinism checks catch an unseeded one that reaches the output).
    """
    patched: list[tuple[Any, str, Any]] = []

    def swap(owner: Any, name: str) -> None:
        real = getattr(owner, name, None)
        if real is None:
            return

        def guard(*args: Any, **kwargs: Any) -> Any:
            frame: types.FrameType | None = sys._getframe(1)
            depth = 0
            while frame is not None and depth < 60:
                caller = frame.f_globals.get("__name__", "")
                if any(caller == m or caller.startswith(m + ".") for m in modules):
                    raise AssertionError(
                        f"the scheme drew randomness ({name}) outside verify; derive from request['now']"
                    )
                frame, depth = frame.f_back, depth + 1
            return real(*args, **kwargs)

        patched.append((owner, name, real))
        setattr(owner, name, guard)

    for owner, names in (
        (os, ("urandom",)),
        (uuid, ("uuid4",)),
        (secrets, ("token_bytes", "token_hex", "token_urlsafe", "randbits", "choice", "randbelow")),
        (random, ("random", "getrandbits", "randbytes", "randrange", "randint", "choice", "uniform", "shuffle")),
        (random.SystemRandom, ("random", "getrandbits", "randbytes")),
    ):
        for name in names:
            swap(owner, name)
    try:
        yield
    finally:
        for owner, name, real in reversed(patched):
            setattr(owner, name, real)


def deep_size(root: object, limit: int = 400_000) -> int:
    """Bytes reachable from ``root`` through containers and instance attributes (modules, classes and functions
    excluded): the measure of "does this object grow"."""
    seen: set[int] = set()
    todo: list[object] = [root]
    total = 0
    while todo and len(seen) < limit:
        obj = todo.pop()
        if id(obj) in seen or isinstance(obj, (type, types.ModuleType, types.FunctionType, types.MethodType)):
            continue
        seen.add(id(obj))
        total += sys.getsizeof(obj)
        if isinstance(obj, Mapping):
            todo.extend(obj.keys())
            todo.extend(obj.values())
        elif isinstance(obj, (list, tuple, set, frozenset, collections.deque)):
            todo.extend(obj)
        elif hasattr(obj, "__dict__"):
            todo.append(vars(obj))
        for klass in type(obj).__mro__:
            for slot in getattr(klass, "__slots__", ()) or ():
                if hasattr(obj, slot):
                    todo.append(getattr(obj, slot))
    return total


def _is_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _map_strings(value: Any, edit: Callable[[str], str]) -> Any:
    """``value`` with every string in it (nested in dicts and lists) passed through ``edit``; other types are kept."""
    if isinstance(value, str):
        return edit(value)
    if isinstance(value, dict):
        return {k: _map_strings(v, edit) for k, v in value.items()}
    if isinstance(value, list):
        return [_map_strings(v, edit) for v in value]
    return value


class SchemeInvariants:
    """Mixin of invariant checks. Every ``test_*`` method is one check; see the module text."""

    #: False for a mock whose ``present`` returns canned evidence whatever the clock (it cannot renew or stay in
    #: the clock's window), and whose ``verify`` accepts any credential (it cannot refuse a tampered one).
    present_is_scripted: bool = False
    #: False for a mock that records every call by design (a script's history): its size grows with the calls.
    state_is_bounded: bool = True

    def expiry_probe(self, scheme: IdentityScheme) -> tuple[Inbound, float] | None:
        """For a verifier whose credentials expire: ``(inbound, valid_until)``, an inbound that verifies at
        ``inbound["now"]`` and the epoch second its credential expires at. ``None`` (the default) declares that the
        scheme's credentials do not expire, or are not checked against the host clock."""
        return None

    def peer_variants(self) -> list[Mapping[str, Any]]:
        """Peer facts known before a call (``PresentRequest.peer`` on ``initiate``) that a scheme may react to: the
        reusable-evidence check presents with each. The default is a made-up extension and identifier; a scheme that
        reacts to a particular extension URI or skill id lists peers that carry it."""
        return [{"extensions": ["https://x.example/ext"], "identifier": "x"}]

    # --- what the checks reuse -------------------------------------------------------------------

    def _hypothesis(self) -> tuple[Any, Any]:
        """``(given, strategies)`` and the settings every fuzzed check uses: derandomized and bounded."""
        try:
            import hypothesis
            from hypothesis import strategies as st
        except ImportError:
            pytest.skip("hypothesis is not installed: the fuzzed checks cannot run")
        return hypothesis, st

    def _fuzz_settings(self, examples: int = 40) -> Any:
        import hypothesis

        return hypothesis.settings(
            max_examples=examples,
            deadline=None,
            derandomize=True,
            database=None,
            suppress_health_check=list(hypothesis.HealthCheck),
            print_blob=True,
        )

    def _present_guarded(self, scheme: IdentityScheme, req: PresentRequest) -> Evidence:
        """``present`` with the wall clock and the entropy sources refused for the scheme's own modules."""
        kit = _kit()
        modules = kit._scheme_modules(scheme)
        with kit.forbid_wall_clock(*modules), forbid_entropy(*modules):
            return kit.run(scheme.present(copy.deepcopy(req)))

    # --- randomness ------------------------------------------------------------------------------

    def test_nothing_draws_randomness_outside_verify(self) -> None:
        """Invariant: presentation purity. ``identities``, ``select``, ``present`` and ``delegate`` are functions of the
        wallet, the request and the clock; a nonce, a ``jti`` or an id is derived from ``request_id`` and ``now``. Only
        ``verify`` (issuing a challenge) may draw randomness."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        kit = _kit()
        modules = kit._scheme_modules(scheme)
        with forbid_entropy(*modules):
            scheme.identities()
            for req in self._requests():  # type: ignore[attr-defined]
                scheme.select(copy.deepcopy(req))
                try:
                    self._present_guarded(scheme, req)
                except IdentityError:
                    pass
            sign = self.make_sign_request() if CAP_SIGN in type(scheme).capabilities else None  # type: ignore[attr-defined]
            if sign is not None:
                self._present_guarded(scheme, {**sign, "phase": "sign"})
            if CAP_DELEGATE in type(scheme).capabilities:
                for grant in self.parent_grants():  # type: ignore[attr-defined]
                    try:
                        self._delegate(scheme, self._delegation(grant))  # type: ignore[attr-defined]
                    except IdentityError:
                        pass

    # --- hostile requests ------------------------------------------------------------------------

    def _request_strategy(self, st: Any) -> Any:
        text = st.text(max_size=40)
        leaf = st.none() | st.booleans() | st.integers(-5, 5) | st.floats(allow_nan=False, allow_infinity=False) | text
        junk = st.recursive(
            leaf, lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=8), c, max_size=3), max_leaves=8
        )
        peer = st.dictionaries(
            st.sampled_from(["extensions", "challenge", "wire", "transport", "identifier", "skills"])
            | st.text(max_size=8),
            junk,
            max_size=4,
        )
        view = st.fixed_dictionaries(
            {},
            optional={
                "method": text,
                "url": text,
                "headers": st.dictionaries(st.text(max_size=12), text, max_size=3),
                "body_sha256": st.sampled_from(["", "0" * 64]),
                "request_id": text,
            },
        )
        known = [info["id"] for info in self.make_scheme().identities()]  # type: ignore[attr-defined]
        protocol = st.sampled_from(["mcp", "a2a", "llm", "slim", "http"]) | text
        target = st.sampled_from(["https://tools.example", "https://elsewhere.example", "tools", ""]) | text
        return st.fixed_dictionaries(
            {
                "record": text,
                "principal": st.fixed_dictionaries({}, optional={"actor": text, "subject": text, "session": text}),
                "audience": st.fixed_dictionaries({"protocol": protocol, "target": target}),
                "task": text,
                "now": st.sampled_from(_ODD_NOWS),
            },
            optional={
                "identity": st.sampled_from([*known, GHOST, ""]) | text,
                "phase": st.sampled_from(["initiate", "challenge", "sign"]),
                "peer": peer,
                "request": view,
            },
        )

    def test_present_survives_hostile_requests(self) -> None:
        """Invariant: fail closed on any input. A well-typed request with hostile content (any text, any peer shape,
        any clock) gets valid evidence or an ``IdentityError``: never another exception, never evidence the rulebook
        refuses,
        never a mutated request, never a ``valid_until`` out of reach of the request's clock."""
        if isinstance(self.make_scheme(), _kit().VerifierOnly):  # type: ignore[attr-defined]
            return
        hypothesis, st = self._hypothesis()
        kit = _kit()

        def one(req: PresentRequest) -> None:
            scheme = self.make_scheme()  # type: ignore[attr-defined]
            before = copy.deepcopy(req)
            try:
                with kit.forbid_wall_clock(*kit._scheme_modules(scheme)):
                    out = kit.run(scheme.present(req))
            except IdentityError as exc:
                assert not kit._leaks(self.canary, exc, exc.code, exc.reason), "an IdentityError shows a value"  # type: ignore[attr-defined]
                assert req == before, "present mutated its request while refusing"
                return
            except Exception as exc:
                raise AssertionError(
                    f"present raised {type(exc).__name__} for a well-typed request: raise IdentityError('invalid') "
                    f"for input you cannot use"
                ) from None
            assert req == before, "present mutated its request"
            clean = self._valid(out, req)  # type: ignore[attr-defined]
            until = clean.get("valid_until")
            if until is not None and not self.present_is_scripted:
                now = float(req["now"])
                assert _is_finite(until) and now < until <= now + 366 * 86400, (
                    "valid_until is not derived from request['now']"
                )

        runner = self._fuzz_settings()(hypothesis.given(self._request_strategy(st))(one))
        runner()

    # --- the clock -------------------------------------------------------------------------------

    def test_a_later_clock_never_gets_stale_evidence(self) -> None:
        """Invariant: expiry. Asked again after its ``valid_until``, a wallet renews or refuses: it never hands the same
        past-due authority back."""
        if self.present_is_scripted:
            return
        for req in self._requests():  # type: ignore[attr-defined]
            scheme = self.make_scheme()  # type: ignore[attr-defined]
            try:
                first = self._present_guarded(scheme, req)
            except IdentityError:
                continue
            until = first.get("valid_until")
            if until is None:
                continue
            late = cast(PresentRequest, {**req, "now": float(until) + 1.0})
            try:
                again = self._present_guarded(scheme, late)
            except IdentityError:
                continue  # refusing is always safe
            fresh = again.get("valid_until")
            assert fresh is None or fresh > late["now"], (
                "after its valid_until the wallet handed back evidence that is already past due"
            )

    def test_a_verifier_refuses_an_expired_credential(self) -> None:
        """Invariant: expiry and clock skew on the verifier side. A credential accepted before its expiry is refused
        an hour after it (the host's clock reaches ``verify`` as ``inbound['now']``). Needs ``expiry_probe``."""
        if not self._verifies():  # type: ignore[attr-defined]
            return
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        probe = self.expiry_probe(scheme)
        if probe is None:
            return
        inbound, until = probe
        early = {**self._stamped(inbound), "now": float(until) - 3600.0}  # type: ignore[attr-defined]
        try:
            self._verify(scheme, cast(Inbound, early))  # type: ignore[attr-defined]
        except IdentityError as exc:
            raise AssertionError(
                f"verify refused its credential an hour before it expires: {exc.code}:{exc.reason}"
            ) from None
        late = {**early, "now": float(until) + 3600.0}
        try:
            self._verify(scheme, cast(Inbound, late))  # type: ignore[attr-defined]
        except IdentityError:
            return
        raise AssertionError("verify accepted a credential an hour after its expiry")

    # --- the wallet stays what it is -------------------------------------------------------------

    def test_presenting_does_not_change_the_wallet(self) -> None:
        """Invariant: presentation purity. Showing an identity, selecting one and describing one leave the list of
        identities (and their statuses) as it was: only ``delegate`` and ``revoke`` change a wallet."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        kit = _kit()
        before = repr(scheme.identities())
        for req in self._requests():  # type: ignore[attr-defined]
            scheme.select(copy.deepcopy(req))
            try:
                self._present_guarded(scheme, req)
            except IdentityError:
                pass
        if CAP_DESCRIBE in type(scheme).capabilities:
            for info in scheme.identities():
                try:
                    kit.run(cast(Describer, scheme).describe(info["id"]))
                except IdentityError:
                    pass
        assert repr(scheme.identities()) == before, "presenting or describing changed the wallet's identities"

    def test_reusable_evidence_depends_only_on_its_cache_key(self) -> None:
        """Invariant: a presentation is never reused for a request it was not made for. The host caches ``reusable``
        evidence under (identity, protocol, audience, task, actor, subject, session) and serves it to any request with
        the same key: so it must not vary with the peer's declared facts, the delegation chain or the record, which are
        not in the key. ``scope="audience"`` evidence is shared across tasks, so it must not vary with the task."""
        for req in self._requests():  # type: ignore[attr-defined]
            if req.get("phase", "initiate") != "initiate":
                continue
            try:
                base = self._present_guarded(self.make_scheme(), req)  # type: ignore[attr-defined]
            except IdentityError:
                continue
            if not (base.get("reusable") and "valid_until" in base):
                continue
            principal = dict(req.get("principal", {}))
            variants: list[tuple[str, PresentRequest]] = [
                ("peer", cast(PresentRequest, {**req, "peer": peer})) for peer in self.peer_variants()
            ]
            variants += [
                ("principal.chain", cast(PresentRequest, {**req, "principal": {**principal, "chain": ["a", "b"]}})),
                ("record", cast(PresentRequest, {**req, "record": "another-record"})),
            ]
            if base.get("scope") == "audience":
                variants.append(("task", cast(PresentRequest, {**req, "task": "another/task"})))
            for name, variant in variants:
                try:
                    other = self._present_guarded(self.make_scheme(), variant)  # type: ignore[attr-defined]
                except IdentityError:
                    continue
                left = {k: v for k, v in base.items() if k != "valid_until"}
                right = {k: v for k, v in other.items() if k != "valid_until"}
                assert left == right, (
                    f"reusable evidence depends on the request's {name}, which is outside the cache key: "
                    "the host would serve it to a request it was not made for"
                )

    # --- concurrency -----------------------------------------------------------------------------

    def _spread(self) -> list[PresentRequest]:
        """Sixteen requests that differ in what a scheme may key on (task, session, request id)."""
        base = self._requests()[0]  # type: ignore[attr-defined]
        return [
            cast(
                PresentRequest,
                {
                    **base,
                    "task": f"tools/call:t{i}",
                    "principal": {**base.get("principal", {}), "session": f"s{i}"},
                },
            )
            for i in range(16)
        ]

    def test_concurrent_presentations_do_not_interfere(self) -> None:
        """Invariant: concurrent presentations share no nonce and no state. Sixteen requests answered together on one
        wallet, on one loop and from separate threads, give what they give one at a time; signed evidence for sixteen
        request ids is sixteen different pieces of evidence."""
        if not self._requests() or self.present_is_scripted:  # type: ignore[attr-defined]
            return
        kit = _kit()
        reqs = self._spread()

        def outcome(coro: Any) -> str:
            try:
                return repr(kit.run(coro))
            except IdentityError as exc:
                return f"{exc.code}:{exc.reason}"

        baseline = [outcome(self.make_scheme().present(copy.deepcopy(r))) for r in reqs]  # type: ignore[attr-defined]
        scheme = self.make_scheme()  # type: ignore[attr-defined]

        async def together() -> list[str]:
            got = await asyncio.gather(*(scheme.present(copy.deepcopy(r)) for r in reqs), return_exceptions=True)
            return [repr(g) if not isinstance(g, IdentityError) else f"{g.code}:{g.reason}" for g in got]

        assert kit.run(together()) == baseline, "presentations on one loop differ from presentations one at a time"
        with ThreadPoolExecutor(max_workers=8) as pool:
            threaded = list(pool.map(lambda r: outcome(scheme.present(copy.deepcopy(r))), reqs))
        assert threaded == baseline, "presentations from several threads differ from presentations one at a time"
        if CAP_SIGN in type(scheme).capabilities and self.sign_binds_request:  # type: ignore[attr-defined]
            sign = self.make_sign_request()  # type: ignore[attr-defined]
            if sign is not None and "request_id" in sign.get("request", {}):
                signed = [
                    cast(
                        PresentRequest, {**sign, "phase": "sign", "request": {**sign["request"], "request_id": f"r{i}"}}
                    )
                    for i in range(16)
                ]
                got = [outcome(scheme.present(copy.deepcopy(r))) for r in signed]
                assert len(set(got)) == len(got), "two request ids got the same signed evidence"

    def test_a_challenge_answer_is_accepted_once_under_concurrency(self) -> None:
        """Invariant: replay is refused even when the replays race. The same valid answer sent by eight callers at once
        is accepted exactly once, and challenges asked for at once are all different."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        if not self._verifies() or cast(Verifier, scheme).ADVISORY_CHALLENGE:  # type: ignore[attr-defined]
            return
        hook = self.challenge_inbound()  # type: ignore[attr-defined]
        if hook is None:
            return
        kit = _kit()
        ask = self._stamped(hook)  # type: ignore[attr-defined]
        audience = ask.get("audience", {}).get("target", "")

        async def issue(count: int) -> list[Any]:
            async def one() -> Any:
                try:
                    await scheme.verify(copy.deepcopy(ask))  # type: ignore[attr-defined]
                except ChallengeRequired as exc:
                    return exc.challenge
                return None

            return list(await asyncio.gather(*(one() for _ in range(count))))

        issued = kit.run(issue(8))
        assert all(c is not None for c in issued), "verify accepted an inbound request that showed no credential"
        nonces = [c.get("nonce") for c in issued]
        assert len(set(nonces)) == len(nonces), "challenges asked for together were issued the same nonce"
        # the newest challenge: a verifier may evict the oldest of several live ones for a caller
        answer = self._stamped(self.answer_challenge(issued[-1], audience))  # type: ignore[attr-defined]

        async def answer_once() -> bool:
            try:
                await scheme.verify(copy.deepcopy(answer))  # type: ignore[attr-defined]
            except IdentityError:
                return False
            return True

        async def racing() -> list[bool]:
            return list(await asyncio.gather(*(answer_once() for _ in range(8))))

        won = sum(kit.run(racing()))
        assert won <= 1, f"one challenge answer was accepted {won} times when sent together"
        assert won == 1, "a valid answer to a live challenge was refused when sent together with its replays"
        fresh = kit.run(issue(1))[0]
        answer = self._stamped(self.answer_challenge(fresh, audience))  # type: ignore[attr-defined]
        with ThreadPoolExecutor(max_workers=8) as pool:
            accepted = list(pool.map(lambda _: self._accepts(scheme, answer), range(8)))
        assert sum(accepted) <= 1, f"one challenge answer was accepted {sum(accepted)} times from several threads"
        assert sum(accepted) == 1, "a valid answer to a live challenge was refused when sent with its replays"

    def _accepts(self, scheme: IdentityScheme, inbound: Inbound) -> bool:
        try:
            _kit().run(cast(Verifier, scheme).verify(copy.deepcopy(inbound)))
        except IdentityError:
            return False
        return True

    # --- verify ----------------------------------------------------------------------------------

    def test_verify_leaves_its_input_alone_and_names_only_keys(self) -> None:
        """Invariant: a verifier does not mutate what the host hands it, and ``Verified.credential_keys`` holds NAMES
        of the inbound's headers and meta keys, never values."""
        if not self._verifies():  # type: ignore[attr-defined]
            return
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        inbound = self._own_inbound(scheme)  # type: ignore[attr-defined]
        mine = copy.deepcopy(inbound)
        try:
            with _kit().forbid_wall_clock(*_kit()._scheme_modules(scheme)):
                verified = _kit().run(cast(Verifier, scheme).verify(mine))
        except IdentityError as exc:
            raise AssertionError(f"verify refused its own valid inbound: {exc.code}:{exc.reason}") from None
        assert mine == inbound, "verify mutated the inbound it was given"
        names = {str(k).lower() for k in inbound.get("headers", {})} | {str(k).lower() for k in inbound.get("meta", {})}
        try:
            clean = check_verified(verified)
        except IdentityError as bad:
            raise AssertionError(f"malformed Verified: {bad.reason}") from None
        for key in clean.get("credential_keys", []):
            assert str(key).lower() in names, "credential_keys names a key the inbound did not carry (a value?)"

    def _tampered(self, inbound: Inbound) -> list[Inbound]:
        """The inbound with every credential string (header values, string meta values) changed four ways."""

        def edits(text: str) -> list[str]:
            flip = "x" if text[-1:] != "x" else "y"
            return [text[:-1] + flip, flip + text[1:], text[:-1], text + flip]

        out: list[Inbound] = []
        for index in range(4):
            changed = cast(Inbound, copy.deepcopy(inbound))
            headers = {k: edits(v)[index] if v else v for k, v in inbound.get("headers", {}).items()}
            meta = _map_strings(inbound.get("meta", {}), lambda v, i=index: edits(v)[i] if v else v)
            changed["headers"] = headers
            if "meta" in inbound:
                changed["meta"] = meta
            out.append(changed)
        return out

    def test_a_tampered_credential_is_refused(self) -> None:
        """Invariant: a verifier checks the credential, not only that one is present. Its valid inbound with every
        credential string altered (a flipped character, cut short, one more character) is refused."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        if not self._verifies() or cast(Verifier, scheme).ANONYMOUS_OK or self.present_is_scripted:  # type: ignore[attr-defined]
            return
        for index in range(4):
            probe = self.make_scheme()  # type: ignore[attr-defined]
            valid = self._own_inbound(probe)  # type: ignore[attr-defined]
            bad = self._tampered(valid)[index]
            if bad.get("headers") == valid.get("headers") and bad.get("meta") == valid.get("meta"):
                continue
            try:
                self._verify(probe, bad)  # type: ignore[attr-defined]
            except IdentityError:
                continue
            raise AssertionError("verify accepted its valid inbound with the credential altered")

    def _inbound_strategy(self, st: Any, valid: Inbound) -> Any:
        text = st.text(max_size=120)
        leaf = st.none() | st.booleans() | st.integers(-5, 5) | text
        junk = st.recursive(
            leaf, lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=6), c, max_size=3), max_leaves=6
        )
        own = valid.get("audience", {}).get("target", "https://tools.example")
        names = st.sampled_from(["authorization", "x-token", "content-type", "n", "a", "mas.headers"]) | st.text(
            max_size=10
        )
        random = st.fixed_dictionaries(
            {"now": st.sampled_from(_ODD_NOWS)},
            optional={
                "direction": st.sampled_from(["request", "response"]),
                "protocol": st.sampled_from(["mcp", "a2a", "http", "slim"]) | text,
                "headers": st.dictionaries(names, text, max_size=4),
                "meta": st.dictionaries(st.text(max_size=10), junk, max_size=4),
                "session": text,
                "request_id": text,
                "task_id": text,
                "payload": st.text(max_size=2000),
                "audience": st.fixed_dictionaries(
                    {
                        "protocol": st.sampled_from(["mcp", "a2a", "http"]),
                        "target": st.sampled_from([own, "x", ""]) | text,
                    }
                ),
            },
        )

        def forged(values: list[str], at: float) -> Inbound:
            """The valid inbound's shape (header names, meta keys and value types, audience) with random text for every
            credential string, in headers and, nested, in meta."""
            out = cast(Inbound, copy.deepcopy(valid))
            names_ = list(out.get("headers", {}))
            out["headers"] = {k: values[i % len(values)] for i, k in enumerate(names_)}
            if "meta" in out:  # a credential may ride in metadata (an A2A message): random text there too
                pool = iter(values * 64)
                out["meta"] = _map_strings(out["meta"], lambda v: next(pool))
            out["now"] = at
            return out

        return random | st.builds(forged, st.lists(text, min_size=1, max_size=4), st.sampled_from(_ODD_NOWS))

    def test_garbage_never_verifies_and_never_poisons_the_verifier(self) -> None:
        """Invariant: fail closed, and an unauthenticated caller cannot lock the real one out. Arbitrary inbounds are
        denied (or answered with a well-formed challenge) with an ``IdentityError`` and no credential echoed; after them
        the same verifier still accepts the caller it accepted before."""
        if not self._verifies():  # type: ignore[attr-defined]
            return
        kit = _kit()
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        anonymous = cast(Verifier, scheme).ANONYMOUS_OK
        valid = self._own_inbound(scheme)  # type: ignore[attr-defined]
        hypothesis, st = self._hypothesis()

        def one(inbound: Any) -> None:
            before = copy.deepcopy(inbound)
            try:
                with kit.forbid_wall_clock(*kit._scheme_modules(scheme)):
                    verified = kit.run(cast(Verifier, scheme).verify(inbound))
            except ChallengeRequired as exc:
                self._check_challenge(exc)  # type: ignore[attr-defined]
            except IdentityError as exc:
                assert not kit._leaks(self.canary, exc), "a refusal shows a value"  # type: ignore[attr-defined]
            except Exception as exc:
                raise AssertionError(
                    f"verify raised {type(exc).__name__} for a well-typed inbound: deny with an IdentityError"
                ) from None
            else:
                assert anonymous, "verify accepted an inbound built from random text"
                check_verified(verified)
            assert inbound == before, "verify mutated the inbound it was given"

        self._fuzz_settings(60)(hypothesis.given(self._inbound_strategy(st, valid))(one))()
        try:
            kit.run(cast(Verifier, scheme).verify(copy.deepcopy(valid)))
        except IdentityError as exc:
            raise AssertionError(
                f"after garbage the verifier refused its valid caller: {exc.code}:{exc.reason}"
            ) from None

    # --- bounded growth --------------------------------------------------------------------------

    def _grows(self, scheme: IdentityScheme, ask: Callable[[int], Any]) -> tuple[int, int]:
        """Object size after ``_GROWTH_FIRST`` and after ``_GROWTH_LAST`` asks; the clock moves a second per ask."""
        kit = _kit()

        async def drive(start: int, stop: int) -> None:
            for i in range(start, stop):
                try:
                    await ask(i)
                except IdentityError:
                    pass

        kit.run(drive(0, _GROWTH_FIRST))
        first = deep_size(scheme)
        kit.run(drive(_GROWTH_FIRST, _GROWTH_LAST))
        return first, deep_size(scheme)

    def test_a_verifier_issues_challenges_in_bounded_memory(self) -> None:
        """Invariant: bounded state. Anyone may ask a verifier for a challenge, so what it keeps per challenge
        (the nonces it expects) is capped or expires: twelve thousand asks leave it no bigger than three thousand
        did."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        if not self._verifies() or cast(Verifier, scheme).ADVISORY_CHALLENGE or not self.state_is_bounded:  # type: ignore[attr-defined]
            return
        hook = self.challenge_inbound()  # type: ignore[attr-defined]
        if hook is None:
            return
        base = self._stamped(hook)  # type: ignore[attr-defined]

        async def ask(i: int) -> None:
            await cast(Verifier, scheme).verify({**copy.deepcopy(base), "now": MOCK_NOW + i, "request_id": f"q{i}"})

        first, last = self._grows(scheme, ask)
        assert last <= first * 1.25 + 4096, (
            f"the verifier keeps every challenge it issues ({first} bytes after {_GROWTH_FIRST} asks, {last} after "
            f"{_GROWTH_LAST}): cap the live nonces or expire them"
        )

    def test_a_wallet_presents_in_bounded_memory(self) -> None:
        """Invariant: bounded state. A wallet asked for evidence for ever more tasks, sessions and audiences (a
        long-running agent) keeps a bounded cache: twelve thousand distinct requests leave it no bigger than three
        thousand did."""
        if not self._requests() or self.present_is_scripted or not self.state_is_bounded:  # type: ignore[attr-defined]
            return
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        base = self._requests()[0]  # type: ignore[attr-defined]

        async def ask(i: int) -> None:
            req = {
                **base,
                "task": f"tools/call:t{i}",
                "now": MOCK_NOW + i,
                "principal": {**base.get("principal", {}), "session": f"s{i}"},
                "audience": {**base["audience"], "target": f"https://h{i % 400}.example"},
            }
            await scheme.present(cast(PresentRequest, req))

        first, last = self._grows(scheme, ask)
        assert last <= first * 1.25 + 4096, (
            f"the wallet keeps state for every request it answers ({first} bytes after {_GROWTH_FIRST}, {last} after "
            f"{_GROWTH_LAST}): bound the cache"
        )

    # --- revocation and naming -------------------------------------------------------------------

    def _revokes(self) -> bool:
        return CAP_REVOKE in type(self.make_scheme()).capabilities  # type: ignore[attr-defined]

    def test_revocation_is_final_and_idempotent(self) -> None:
        """Invariant: revocation is monotonic. Once an identity is revoked it stays revoked: revoking again is accepted
        (or says ``revoked``), and no later clock, earlier clock or new request shows it again."""
        if not self._revokes() or not self._requests():  # type: ignore[attr-defined]
            return
        kit = _kit()
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        ref = scheme.identities()[0]["id"]
        kit.run(cast(Revoker, scheme).revoke(ref))
        try:
            kit.run(cast(Revoker, scheme).revoke(ref))
        except IdentityError as exc:
            assert exc.code == "revoked", f"revoking twice answered {exc.code}"
        for req in self._requests():  # type: ignore[attr-defined]
            for now in (float(req["now"]), float(req["now"]) + 365 * 86400.0, 0.0):
                try:
                    self._present_guarded(scheme, cast(PresentRequest, {**req, "identity": ref, "now": now}))
                except IdentityError as exc:
                    assert exc.code in {"revoked", "no_credential"}, f"a revoked identity answered {exc.code}"
                else:
                    raise AssertionError("a revoked identity was shown again after the clock moved")
        statuses = {i["id"]: i["status"] for i in scheme.identities()}
        assert statuses[ref] == "revoked", "a revoked identity came back"

    def test_describe_names_its_identity(self) -> None:
        """Invariant: ``describe(ref)`` is about the identity ``ref``: one the wallet does not hold is refused, or at
        least is not answered with the view of the one it does hold."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        kit = _kit()
        if CAP_DESCRIBE not in type(scheme).capabilities or isinstance(scheme, kit.VerifierOnly):
            return
        own = scheme.identities()[0]["id"]
        try:
            mine = kit.run(cast(Describer, scheme).describe(own))
        except IdentityError:
            return
        try:
            ghost = kit.run(cast(Describer, scheme).describe(GHOST))
        except IdentityError:
            return
        assert ghost != mine, (
            "describe ignores its ref: an identity the wallet does not hold got the view of the one it does"
        )

    def test_revoke_names_its_identity(self) -> None:
        """Invariant: ``revoke(ref)`` stops the identity ``ref`` and nothing else: revoking one the wallet does not
        hold (a typo, a stale id) leaves the wallet as it was."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        kit = _kit()
        if CAP_REVOKE not in type(scheme).capabilities or isinstance(scheme, kit.VerifierOnly):
            return
        try:
            kit.run(cast(Revoker, scheme).revoke(GHOST))
        except IdentityError:
            pass
        after = {i["id"]: i["status"] for i in scheme.identities()}
        assert after == {i["id"]: i["status"] for i in self.make_scheme().identities()}, (  # type: ignore[attr-defined]
            "revoke ignores its ref: revoking an identity the wallet does not hold changed the wallet"
        )

    def test_a_handshake_names_its_identity(self) -> None:
        """Invariant: a handshake is for the identity the session was opened with (``HandshakeContext.identity``). A
        wallet asked to handshake as an identity it does not hold refuses; it does not answer as its own."""
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        if CAP_HANDSHAKE not in type(scheme).capabilities:
            return
        ctx = self.make_handshake_context()  # type: ignore[attr-defined]
        if ctx is None:
            return
        try:
            _kit().run(cast(Handshaker, scheme).handshake(cast(HandshakeContext, {**ctx, "identity": GHOST})))
        except IdentityError:
            return
        raise AssertionError("a handshake for an identity the wallet does not hold was answered")

    # --- delegation ------------------------------------------------------------------------------

    def _grant_strategy(self, st: Any, parent: Grant, target: str) -> Any:
        base_until = float(parent.get("valid_until", MOCK_NOW + 3600.0))
        depth = int(parent.get("depth", 0))
        return st.fixed_dictionaries(
            {},
            optional={
                "scopes": st.lists(st.sampled_from(["read", "write", "admin", "x"]), max_size=3, unique=True),
                "valid_until": st.sampled_from([base_until - 100.0, base_until, base_until + 100.0]),
                "depth": st.sampled_from([0, depth, depth + 1, depth + 2, MAX_DELEGATION_DEPTH + 1]),
                "audience": st.sampled_from([target, "https://elsewhere.example"]),
            },
        )

    def test_a_delegation_that_would_widen_is_refused(self) -> None:
        """Invariant: scope attenuation never widens. For any requested grant (more scopes, a later expiry, a missing or
        deeper axis, another audience) the scheme either refuses or derives an identity the rulebook finds inside its
        parent, and it never derives one for a request that widens."""
        if not self._delegates():  # type: ignore[attr-defined]
            return
        hypothesis, st = self._hypothesis()
        parents = [g for g in self.parent_grants() if g]  # type: ignore[attr-defined]
        assert parents, "parent_grants() needs a non-empty grant"
        kit = _kit()
        parent = parents[0]
        template = self._delegation(parent)  # type: ignore[attr-defined]
        target = template.get("audience", {}).get("target", "")

        def one(grant: Grant) -> None:
            request = cast(Delegation, {**copy.deepcopy(template), "grant": grant})
            scheme = self.make_scheme()  # type: ignore[attr-defined]
            bound = self._parent_grant(parent, scheme, request)  # type: ignore[attr-defined]
            try:
                widens = False
                check_narrowing(bound, grant, target=target)
            except IdentityError:
                widens = True
            try:
                made = kit.run(cast(Delegator, scheme).delegate(copy.deepcopy(request)))
            except IdentityError as exc:
                assert not kit._leaks(self.canary, exc), "a refusal shows a value"  # type: ignore[attr-defined]
                return
            assert not widens, f"a delegation that widens its parent was granted: {grant}"
            if "grant" in made:
                try:
                    check_narrowing(bound, made["grant"], target=target)
                except IdentityError:
                    raise AssertionError("the derived identity's grant is not inside its parent's") from None

        self._fuzz_settings(60)(hypothesis.given(self._grant_strategy(st, parent, target))(one))()

    def test_a_delegation_chain_stops_at_the_depth_cap(self) -> None:
        """Invariant: attenuation is transitive and bounded. Deriving from a derived identity narrows each time, and the
        chain ends (is refused) before it is deeper than ``MAX_DELEGATION_DEPTH``."""
        if not self._delegates() or self.needs_parent_evidence():  # type: ignore[attr-defined]
            return
        kit = _kit()
        scheme = self.make_scheme()  # type: ignore[attr-defined]
        parent = next((g for g in self.parent_grants() if g), {})  # type: ignore[attr-defined]
        template = self._delegation(parent)  # type: ignore[attr-defined]
        target = template.get("audience", {}).get("target", "")
        current = self._parent_grant(parent, scheme, template)  # type: ignore[attr-defined]
        if "depth" not in current:
            return  # an absent depth is unknown: nothing to cap
        identity = template.get("identity")
        made = 0
        for _ in range(MAX_DELEGATION_DEPTH + 3):
            grant = {**current, "depth": int(current["depth"]) + 1}
            if "audience" in grant or target:
                grant["audience"] = target or grant.get("audience", "")
            request = cast(Delegation, {**copy.deepcopy(template), "grant": grant})
            if identity:
                request["identity"] = identity
            try:
                info = kit.run(cast(Delegator, scheme).delegate(request))
            except IdentityError:
                break
            made += 1
            identity = info["id"]
            if "grant" not in info:
                return
            try:
                check_narrowing(current, info["grant"], target=target)
            except IdentityError as exc:
                raise AssertionError(
                    f"a derived identity is not inside its parent ({exc.code}:{exc.reason}); the chain must end at "
                    "MAX_DELEGATION_DEPTH"
                ) from None
            current = info["grant"]
        else:
            raise AssertionError("a delegation chain went on past MAX_DELEGATION_DEPTH")
        assert made <= MAX_DELEGATION_DEPTH, "a delegation chain went past MAX_DELEGATION_DEPTH"
