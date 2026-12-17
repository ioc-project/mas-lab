#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""SLIM ``auth_mode: scheme`` with ``agentbridge``: who may connect is the policy's, on a real local node too."""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from library_ioa.plugins.identity.did_key import did_of
from library_ioa.plugins.slim.actor import _SHARED_LOOP
from library_ioa.plugins.slim.service import SlimService
from library_ioa.utils.slim_identity import SlimIdentity
from mas.library.standard.lib.identity.contract import IdentityError
from mas.library.standard.lib.stack import StackHandle, admission_of
from mas.library.standard.plugins.identity.layer import IdentityLayer
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.secrets.ref import SecretRef
from mas.testkit.mocks.identity import bound_secrets

pytest.importorskip("slim_bindings")


def _pem(key: Ed25519PrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


KEYS = {name: Ed25519PrivateKey.generate() for name in ("a", "b", "c", "d")}
DID = {name: did_of(key) for name, key in KEYS.items()}
URL = "http://127.0.0.1:46000"


def _service(**params: object) -> SlimService:
    return SlimService(**{"url": URL, "identity": "acme/lab/x", "auth_mode": "scheme", **params})  # type: ignore[arg-type]


def _policy(provider: str = "static", **params: object) -> dict[str, object]:
    """The ``authorize`` the host gives a layer for ``authorize: p`` (see the ``Authorization`` infra kind)."""
    return {"policy": "p", "policies": {"p": {"provider": provider, "params": params}}}


def _did_key(name: str) -> dict[str, object]:
    return {"scheme": "agentbridge", "scheme_params": {"key": SecretRef(name=name)}}


def _identity_layer(name: str, authorize: dict[str, object] | None = None, **extra: object) -> IdentityLayer:
    """The identity layer of an agent: the one that says who may connect, as it says who may send."""
    return IdentityLayer(
        identity=f"id-{name}",
        scheme="agentbridge",
        params={"key": SecretRef(name=name)},
        authorize=authorize,
        **extra,  # type: ignore[arg-type]
    )


def test_the_scheme_gives_the_identity_and_there_is_no_shared_secret_with_it() -> None:
    assert _service(**_did_key("k")).scheme is not None
    with pytest.raises(AgentCommError, match="not secret"):
        _service(secret="s" * 40, **_did_key("k"))
    with pytest.raises(AgentCommError, match="unknown params"):  # who may connect is the stack's, not a row param
        SlimService.from_params({"url": URL, "identity": "acme/lab/x", "auth_mode": "scheme", "authorize": {}})
    with pytest.raises(AgentCommError, match="unknown identity scheme"):
        _service(scheme="nope")
    with pytest.raises(AgentCommError, match="cannot be built"):
        _service(**{**_did_key("k"), "scheme_params": {"key": "not-a-ref"}})
    with pytest.raises(AgentCommError, match="cannot be a SLIM app identity"):
        _service(scheme="none")
    with pytest.raises(AgentCommError, match="need auth_mode scheme"):
        SlimService(url=URL, identity="acme/lab/x", secret="s" * 40, scheme="did-key")
    with pytest.raises(AgentCommError, match="auth_mode must be one of"):
        SlimService(url=URL, identity="acme/lab/x", secret="s" * 40, auth_mode="mtls")
    with pytest.raises(AgentCommError, match="unknown params"):
        SlimService.from_params({"url": URL, "identity": "acme/lab/x", "key": "x"})


def test_tls_files_are_files_that_go_together_and_need_https_without_dev(tmp_path: Path) -> None:
    files = {name: str(tmp_path / f"{name}.pem") for name in ("tls_ca", "tls_cert", "tls_key")}
    for path in files.values():
        Path(path).write_text("x")
    https = "https://127.0.0.1:46000"
    base = {"url": https, "identity": "acme/lab/x", "secret": "s" * 40}
    assert SlimService(**base, **files).actor.tls == tuple(files.values())
    assert SlimService(**base).actor.tls is None
    assert SlimService(**base, tls_ca=files["tls_ca"]).actor.tls == (files["tls_ca"], "", "")  # server auth only
    for partial in ({"tls_cert": files["tls_cert"]}, {"tls_ca": files["tls_ca"], "tls_cert": files["tls_cert"]}):
        with pytest.raises(AgentCommError, match="go together"):
            SlimService(**base, **partial)
    with pytest.raises(AgentCommError, match="need an https url"):
        SlimService(**{**base, "url": URL}, **files)
    with pytest.raises(AgentCommError, match="not for a link with dev"):
        SlimService(**base, dev=True, **files)
    with pytest.raises(AgentCommError, match="not a file"):
        SlimService(**base, tls_ca=str(tmp_path / "missing.pem"))


def _old_bindings(monkeypatch: pytest.MonkeyPatch, **names: object) -> None:
    """slim-bindings with only ``names``: 3.3 has no ``IdentityProvider`` and no ``TlsClientConfig``."""
    monkeypatch.setattr("library_ioa.plugins.slim.service.load_slim_bindings", lambda: SimpleNamespace(**names))


class _Scheme(SlimIdentity):
    def slim_identity(self, admit: object = None) -> tuple[str, str]:
        return "provider", "verifier"


def test_the_start_says_which_slim_bindings_a_scheme_or_tls_needs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("x")
    _old_bindings(monkeypatch)
    scheme = _service(**_did_key("k"))
    scheme.scheme = _Scheme()
    with pytest.raises(AgentCommError, match=r"slim-bindings>=3\.5; install the did-key extra"):
        scheme.start()
    tls = SlimService(url="https://127.0.0.1:46000", identity="acme/lab/x", secret="s" * 40, tls_ca=str(ca))
    with pytest.raises(AgentCommError, match=r"slim-bindings>=3\.5; install the did-key extra"):
        tls.start()
    assert _SHARED_LOOP._refs == 0


@pytest.mark.parametrize("name", ["did-key", "agentbridge"])
def test_a_scheme_whose_package_is_missing_is_not_called_unknown(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from mas.runtime import registry

    real = registry._requirement_discoverable
    monkeypatch.setattr(registry, "_requirement_discoverable", lambda module: module != "cryptography" and real(module))
    with pytest.raises(registry.PluginUnavailable, match="cryptography"):
        _service(scheme=name, scheme_params={})


def test_a_scheme_that_cannot_be_built_or_sign_says_its_code_and_reason() -> None:
    with pytest.raises(AgentCommError, match="invalid:params") as built:
        _service(**{**_did_key("k"), "scheme_params": {"key": SecretRef(name="k"), "ttl": "not a number"}})
    assert isinstance(built.value.__cause__, IdentityError)
    with pytest.raises(AgentCommError, match="invalid:params"):  # the list of members moved to the policy
        _service(**{**_did_key("k"), "scheme_params": {"key": SecretRef(name="k"), "members": [DID["b"]]}})


def test_the_link_admits_what_the_identity_layer_above_it_admits() -> None:
    with bound_secrets({"k": _pem(KEYS["a"])}):
        admit = admission_of([_identity_layer("k", _policy(allow=[DID["b"]]))])
        humans = admission_of([_identity_layer("k", _policy(humans=[DID["d"]]))])
        bare = admission_of([_identity_layer("k")])
    assert admit is not None and admit(DID["b"]) and not admit(DID["c"])
    assert humans is not None and humans(DID["c"])  # not a list of subjects: the message-level check decides
    assert bare is None  # no policy above: the link has no opinion


def test_the_connect_set_follows_a_team_source_and_fails_closed_when_it_fails() -> None:
    team = {"people": [DID["b"]]}

    def source(name: str) -> list[str]:
        if name == "down":
            raise OSError(DID["b"])
        return team[name]

    with bound_secrets({"k": _pem(KEYS["a"])}):
        up = admission_of(
            [_identity_layer("k", _policy("team", team="people", source="chat"), services={"chat": source})]
        )
        down = admission_of(
            [_identity_layer("k", _policy("team", team="down", source="chat"), services={"chat": source})]
        )
    assert up is not None and up(DID["b"]) and not up(DID["c"])
    team["people"].append(DID["c"])
    assert up(DID["c"])  # read at every check, not once at the start
    assert down is not None and not down(DID["b"])


async def test_an_app_with_no_identity_layer_above_is_refused_by_a_scheme_that_admits_any_key() -> None:
    with bound_secrets({"k": _pem(KEYS["a"])}):
        service = _service(scheme="agentbridge", scheme_params={"key": SecretRef(name="k")})
        with pytest.raises(AgentCommError, match="gives no identity .refused:no_policy"):
            await service.create_app(SimpleNamespace(Direction=SimpleNamespace(BIDIRECTIONAL=1)), _Node(), "n")


def test_the_verifier_of_an_app_admits_the_connect_set_and_the_apps_own_did() -> None:
    sb = pytest.importorskip("slim_bindings")
    if not hasattr(sb, "IdentityProvider"):
        pytest.skip("the did-key SLIM identity needs slim-bindings 3.5 or later (custom identity provider)")
    from library_ioa.plugins.identity.agentbridge_slim import DidProvider

    with bound_secrets({"k": _pem(KEYS["a"])}):
        service = _service(**_did_key("k"))
        _, verifier = service.scheme.slim_identity(admission_of([_identity_layer("k", _policy(allow=[DID["b"]]))]))
    for name, admitted in (("a", True), ("b", True), ("c", False)):
        token = DidProvider(KEYS[name]).get_token()
        if admitted:
            verifier.verify(token)
        else:
            with pytest.raises(sb.IdentityCallbackError.Failed, match="not_admitted"):
                verifier.verify(token)


def test_a_start_that_cannot_sign_says_why_and_keeps_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    _old_bindings(monkeypatch, IdentityProvider=object)
    with bound_secrets({"bad": "x" * 64}):
        with pytest.raises(AgentCommError, match="gives no identity .invalid:key") as refused:
            _service(**_did_key("bad")).start()
    assert isinstance(refused.value.__cause__, IdentityError)


class _Node:
    """A SLIM service that records how an app was created."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def create_app_with_secret(self, name: object, secret: str) -> str:
        self.calls.append("secret")
        return "app"

    async def create_app_with_custom_identity_async(self, name: object, provider: object, verifier: object, d: object):
        self.calls.append(f"identity:{provider}:{verifier}")
        return "app"


async def test_a_scheme_service_makes_its_apps_from_the_scheme_and_never_from_a_secret() -> None:
    node = _Node()
    service = _service(**_did_key("k"))
    service.scheme = _Scheme()
    assert await service.create_app(SimpleNamespace(Direction=SimpleNamespace(BIDIRECTIONAL=1)), node, "n") == "app"
    assert node.calls == ["identity:provider:verifier"]
    shared = SlimService(url=URL, identity="acme/lab/x", secret="s" * 40)
    assert await shared.create_app(None, node, "n") == "app"
    assert node.calls[-1] == "secret"


async def test_the_secret_of_an_app_is_revealed_off_the_loop() -> None:
    import threading

    loop_thread = threading.get_ident()
    where: list[int] = []
    service = SlimService(url=URL, identity="acme/lab/x", secret="s" * 40)
    service.reveal_secret = lambda: where.append(threading.get_ident()) or "s" * 40  # type: ignore[method-assign]
    await service.create_app(None, _Node(), "n")
    scheme = _service(**_did_key("k"))
    scheme.scheme = SimpleNamespace(slim_identity=lambda admit: where.append(threading.get_ident()) or ("p", "v"))
    await scheme.create_app(SimpleNamespace(Direction=SimpleNamespace(BIDIRECTIONAL=1)), _Node(), "n")
    assert len(where) == 2 and loop_thread not in where


def test_a_key_that_is_no_ed25519_pem_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    _old_bindings(monkeypatch, IdentityProvider=object)
    with bound_secrets({"bad": "x" * 64}):
        with pytest.raises(AgentCommError, match="gives no identity"):
            _service(**_did_key("bad")).start()
    assert _SHARED_LOOP._refs == 0


@pytest.fixture(scope="module")
def node(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A throwaway SLIM node of its own: a plain local server, no clients, no controller."""
    if not hasattr(pytest.importorskip("slim_bindings"), "IdentityProvider"):
        pytest.skip("the did-key SLIM identity needs slim-bindings 3.5 or later (custom identity provider)")
    slimctl = shutil.which("slimctl")
    if slimctl is None:
        pytest.skip("slimctl is not on the PATH")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = int(listener.getsockname()[1])
    config = Path(tmp_path_factory.mktemp("slim")) / "node.yaml"
    config.write_text(
        "services:\n  slim/0:\n    node_id: did-jwt-test\n    dataplane:\n      servers:\n"
        f'        - endpoint: "127.0.0.1:{port}"\n          tls:\n            insecure: true\n'
    )
    proc = subprocess.Popen([slimctl, "slim", "start", "--config", str(config)], stdout=-3, stderr=-3)
    deadline = time.monotonic() + 10
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            if time.monotonic() > deadline or proc.poll() is not None:
                proc.kill()
                raise
            time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture()
def team(node: str) -> Iterator[object]:
    """``member`` builds one agent on its own key: a stack of one SLIM link named ``acme/lab/h<key>/<key>``."""
    handles: list[StackHandle] = []

    def member(name: str, trusts: list[str]):
        async def turn(agent_id: str, task: str, *_rest: object) -> str:
            return f"{agent_id}:{task}"

        params = {
            "url": node,
            "identity": f"acme/lab/h{name}",
            "auth_mode": "scheme",
            **_did_key(f"key-{name}"),
            "timeout_s": 2.0,
        }
        identity = {
            "identity": f"id-{name}",
            "scheme": "agentbridge",
            "params": {"key": SecretRef(name=f"key-{name}")},
            "authorize": _policy(allow=[DID[t] for t in trusts]),
        }
        handle = StackHandle(name, [{"type": "slim", "params": params}, {"type": "identity", "params": identity}], turn)
        handles.append(handle)
        return handle.link(name)

    with bound_secrets({f"key-{name}": _pem(key) for name, key in KEYS.items()}):
        yield member
        for handle in handles:
            handle.close()
    assert _SHARED_LOOP._refs == 0, "a test left a SLIM actor running"


async def test_two_members_talk_and_a_valid_key_outside_the_list_is_refused(team) -> None:
    alice = team("a", ["a", "b"])
    bob = team("b", ["a", "b"])
    eve = team("c", ["a", "b", "c"])  # trusts everyone, but nobody trusts her
    assert await alice.asend("acme/lab/hb/b", "hi") == "b:hi"
    assert await bob.asend("acme/lab/ha/a", "hello") == "a:hello"
    with pytest.raises(AgentCommError):
        await eve.asend("acme/lab/ha/a", "let me in")
    assert await alice.asend("acme/lab/hb/b", "still up") == "b:still up"


async def test_the_same_key_is_admitted_once_a_member_lists_it(team) -> None:
    team("d", ["c", "d"])  # d's list holds c's did
    eve = team("c", ["c", "d"])
    assert await eve.asend("acme/lab/hd/d", "hi") == "d:hi"


def _certs(folder: Path) -> dict[str, str]:
    """A throwaway CA, a server certificate for 127.0.0.1 and a client certificate, as PEM files."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.x509.oid import NameOID

    def make(name: str, issuer: tuple[x509.Name, Ed25519PrivateKey] | None, **extra: object):
        key = Ed25519PrivateKey.generate()
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        issuer_name, signer = issuer or (subject, key)
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.datetime(2020, 1, 1))
            .not_valid_after(datetime.datetime(2099, 1, 1))
        )
        if not issuer:
            builder = builder.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        elif extra:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False
            )
        cert = builder.sign(signer, None)
        return subject, key, cert

    ca_name, ca_key, ca = make("test-ca", None)
    out = {}
    for name, extra in (("server", {"san": 1}), ("client", {})):
        _, key, cert = make(name, (ca_name, ca_key), **extra)
        (folder / f"{name}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (folder / f"{name}.key").write_text(_pem(key))
        out[name] = str(folder / f"{name}.pem")
        out[name + "_key"] = str(folder / f"{name}.key")
    (folder / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    out["ca"] = str(folder / "ca.pem")
    return out


@pytest.fixture(scope="module")
def tls_node(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, dict[str, str]]]:
    """A local node that serves TLS with a certificate of a private CA."""
    if not hasattr(pytest.importorskip("slim_bindings"), "TlsClientConfig"):
        pytest.skip("TLS files need slim-bindings 3.5 or later")
    slimctl = shutil.which("slimctl")
    if slimctl is None:
        pytest.skip("slimctl is not on the PATH")
    folder = Path(tmp_path_factory.mktemp("slim-tls"))
    certs = _certs(folder)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = int(listener.getsockname()[1])
    (folder / "node.yaml").write_text(
        "services:\n  slim/0:\n    node_id: tls-test\n    dataplane:\n      servers:\n"
        f'        - endpoint: "127.0.0.1:{port}"\n          tls:\n            source:\n              type: file\n'
        f'              cert: "{certs["server"]}"\n              key: "{certs["server_key"]}"\n'
    )
    proc = subprocess.Popen([slimctl, "slim", "start", "--config", str(folder / "node.yaml")], stdout=-3, stderr=-3)
    time.sleep(1.5)
    try:
        yield f"https://127.0.0.1:{port}", certs
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_a_link_trusts_the_private_ca_it_is_given_and_not_the_system_store(tls_node) -> None:
    url, certs = tls_node

    def connect(**tls: str) -> None:
        service = SlimService(url=url, identity="acme/lab/tls", secret="s" * 40, timeout_s=3.0, **tls)
        service.start()
        try:
            service.actor.submit(service.actor.open_connection("tls-test"), timeout=5)
        finally:
            service.close()

    connect(tls_ca=certs["ca"], tls_cert=certs["client"], tls_key=certs["client_key"])
    with pytest.raises(AgentCommError):  # no private CA: the node's certificate is not trusted
        connect()
