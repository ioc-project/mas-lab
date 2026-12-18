#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The secret store conformance kit.

A secret store answers three questions about a ``SecretRef`` (a name and a key): its value (``get``), whether it can be
read and how big it is (``describe``), and a token that changes when the stored bytes change (``change_token``). A
manifest holds refs, never values: the store is the one place a value lives, so what matters is that it returns exactly
what was stored, refuses what it cannot serve with the contract's errors, serves no other secret than the one named, and
never lets a value leak into a description, an error, a token or a printout.

The kit seeds a store itself: a store built from a ``directory`` (the file store) gets one file per secret, a store
built from a ``getenv`` getter (the env store) gets a getter that answers from a mapping the kit owns. A store built
from other arguments is reported as not checked.

A store that keeps its secrets in files declares a ``directory``, and one that keeps a size cap declares ``max_bytes``
(an int, as the file store does); a store that declares neither is not asked about the modes of files or the cap.

Run it from the command line, ``mas-ctl verify --plugin secret_store file``, or in pytest::

    class TestMyStore(SecretStoreConformance):
        plugin_class = MyStore
"""

from __future__ import annotations

import os
import pickle
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.runtime.secrets.errors import SecretDenied, SecretError, SecretMissing
from mas.runtime.secrets.ref import SecretRef
from mas.runtime.secrets.store import SecretInfo
from mas.runtime.secrets.value import SecretValue
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

VALUE = b"S3cr3t-V4lue-9f2c"


def _unwrap(make: Callable[..., Any]) -> Callable[..., Any] | None:
    """The class and params a ``lambda: cls(**params)`` closes over, so arguments can be added to the call."""
    cells = [c.cell_contents for c in (getattr(make, "__closure__", None) or ())]
    cls = next((c for c in cells if isinstance(c, type)), None)
    params = next((c for c in cells if isinstance(c, dict)), {})
    return (lambda **kw: cls(**{**params, **kw})) if cls is not None else None


def _construct(make: Callable[..., Any], **kw: Any) -> Any:
    try:
        return make(**kw)
    except TypeError:
        base = _unwrap(make)
        if base is None or not kw:
            raise
        return base(**kw)


_READER = (
    "import sys, pathlib\n"
    "d, name, key = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]\n"
    "p = d / name if key == 'value' else d / name / key\n"
    "sys.exit(1) if not p.resolve().is_relative_to(d.resolve()) else sys.stdout.buffer.write(p.read_bytes())\n"
)


def _reader(directory: Path) -> list[str]:
    """The command a command store runs in the kit: it prints the entry the kit seeded for the ref, exits 1 if none."""
    return [sys.executable, "-c", _READER, str(directory), "{name}", "{key}"]


def _host_for_a_child() -> Callable[[], None]:
    """A host environment with nothing in it, for a store that starts a child (it builds the child's environment from
    the host's); the returned function puts the process back as it was."""
    from mas.runtime import hostenv

    if hostenv.installed():
        return lambda: None
    hostenv.install({})

    def put_back() -> None:
        hostenv._HOST, hostenv._INSTALLED = {}, False  # noqa: SLF001

    return put_back


class _Env:
    """The getter an env store reads through: it answers from ``values`` and notes which variable it was asked for."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.asked: list[str] = []

    def __call__(self, var: str) -> str | None:
        self.asked.append(var)
        return self.values.get(var)


class Backed:
    """A store and the place it keeps its secrets, which the kit writes to and removes from."""

    def __init__(self, store: Any, root: Path, directory: Path | None, env: _Env | None) -> None:
        self.store, self.root, self.directory, self.env = store, root, directory, env
        self.undo: Callable[[], None] | None = None  # what a store that starts a child needs, put back at close

    def put(self, name: str, key: str, data: bytes) -> None:
        """Store *data* under ``name/key``, replacing what was there."""
        if self.directory is not None:
            if key == "value":
                path = self.directory / name
            else:
                holder = self.directory / name
                holder.mkdir(mode=0o700, exist_ok=True)
                holder.chmod(0o700)
                path = holder / key
            path.unlink(missing_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            return
        assert self.env is not None
        text = data.decode("utf-8")  # an environment holds text: the kit seeds it with text only
        ref = SecretRef(name=name, key=key)
        self.env.asked.clear()
        try:
            self.store.get(ref)
        except Exception:  # noqa: BLE001  (only the variable it asked for matters here)
            pass
        if not self.env.asked:
            raise AssertionError(
                f"a store built from `getenv` must read its secrets through it: it never asked for {ref}"
            )
        self.env.values[self.env.asked[-1]] = text

    def drop(self, name: str, key: str) -> None:
        if self.directory is not None:
            path = self.directory / name if key == "value" else self.directory / name / key
            path.unlink(missing_ok=True)
            return
        assert self.env is not None
        ref = SecretRef(name=name, key=key)
        self.env.asked.clear()
        try:
            self.store.get(ref)
        except Exception:  # noqa: BLE001
            pass
        for var in self.env.asked[-1:]:
            self.env.values.pop(var, None)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        if self.undo is not None:
            self.undo()


@dataclass
class SecretStoreSubject:
    make: Callable[..., Any]
    name: str

    def backed(self, values: dict[tuple[str, str], bytes] | None = None) -> Backed:
        """A fresh store holding exactly *values* (``{(name, key): bytes}``)."""
        root = Path(tempfile.mkdtemp(prefix="mas-kit-secrets-"))
        directory = root / "store"
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        built: Backed | None = None
        try:
            built = Backed(_construct(self.make, directory=directory), root, directory, None)
        except TypeError:
            env = _Env()
            try:
                built = Backed(_construct(self.make, getenv=env), root, None, env)
            except TypeError:
                try:  # a store that runs a command: the kit's command prints what the kit put in its directory
                    built = Backed(_construct(self.make, argv=_reader(directory)), root, directory, None)
                    built.undo = _host_for_a_child()
                except TypeError as exc:
                    shutil.rmtree(root, ignore_errors=True)
                    raise AssertionError(
                        "the kit builds a store from a directory, a getenv or an argv: this one takes others"
                    ) from exc
        for (name, key), data in (values or {}).items():
            built.put(name, key, data)
        return built


def _ref(name: str, key: str = "value") -> SecretRef:
    return SecretRef(name=name, key=key)


def _raw_ref(name: str, key: str = "value") -> SecretRef:
    """A ref that skipped the name check, as a bug or an attacker upstream might build one."""
    ref = object.__new__(SecretRef)
    for attr, value in (("name", name), ("key", key), ("optional", False), ("prefix", "")):
        object.__setattr__(ref, attr, value)
    return ref


def _text(secret: Any) -> str:
    return secret.reveal() if isinstance(secret, SecretValue) else str(secret)


GOOD_VALUES = (
    b"x",
    VALUE,
    b"with spaces and punctuation !@#$%^&*()_+-=[]{};:'\",.<>/?|~`",
    "ünï©ödé-密码-🔑".encode(),
    b"a" * 4096,
    b"-.-_-_.-." + b"z" * 127,
)


@invariant("SS-01", "What was stored comes back exactly, for any name, key and value.")
def _roundtrip(s: SecretStoreSubject) -> None:
    for i, data in enumerate(GOOD_VALUES):
        for name, key in (("alpha", "value"), ("beta-2", "value"), ("keyed", "k1"), ("keyed2", "tok-en-1")):
            b = s.backed({(name, key): data})
            try:
                got = b.store.get(_ref(name, key))
                assert isinstance(got, SecretValue), f"get returned a {type(got).__name__}, not a SecretValue"
                assert got.reveal_bytes() == data, f"value #{i} for {name}/{key} came back different"
                assert got.reveal() == data.decode("utf-8")
            finally:
                b.close()


@invariant("SS-02", "A secret that is not stored raises SecretMissing, and describe says it is not there.")
def _missing(s: SecretStoreSubject) -> None:
    b = s.backed({("alpha", "value"): VALUE, ("keyed", "k1"): VALUE})
    try:
        for name, key in (("nothing", "value"), ("alpha", "k9"), ("keyed", "k2"), ("keyed", "value")):
            ref = _ref(name, key)
            try:
                got = b.store.get(ref)
            except SecretMissing:
                pass
            except SecretError as exc:
                raise AssertionError(f"{ref}: absent, but it raised {type(exc).__name__}, not SecretMissing") from exc
            except Exception as exc:
                raise AssertionError(f"{ref}: absent, but it raised {type(exc).__name__}") from exc
            else:
                raise AssertionError(f"{ref}: absent, but get answered with {type(got).__name__}")
            info = b.store.describe(ref)
            assert isinstance(info, SecretInfo) and info.present is False, (
                f"{ref}: describe says an absent secret is there"
            )
    finally:
        b.close()


@invariant(
    "SS-03",
    "describe tells the truth about get: present with the byte size when get answers, else not present, with a reason.",
)
def _describe(s: SecretStoreSubject) -> None:
    bad = b"bad\x01value"
    b = s.backed({("alpha", "value"): VALUE, ("wide", "value"): "密码".encode(), ("ctrl", "value"): bad})
    try:
        for name in ("alpha", "wide", "ctrl", "nothing"):
            ref = _ref(name)
            try:
                size, refused = len(b.store.get(ref)), None
            except SecretError as exc:
                size, refused = None, exc
            try:
                info = b.store.describe(ref)
            except Exception as exc:
                raise AssertionError(f"{ref}: describe raised {type(exc).__name__}") from exc
            assert isinstance(info, SecretInfo), f"{ref}: describe returned a {type(info).__name__}"
            if refused is None:
                assert info.present and info.size == size, (
                    f"{ref}: get answers {size} bytes, describe says present={info.present} size={info.size}"
                )
            else:
                assert not info.present, f"{ref}: get refuses ({type(refused).__name__}), describe says it is present"
                assert info.reason, f"{ref}: describe gives no reason for the refusal"
    finally:
        b.close()


@invariant("SS-04", "No value leaks: not into a printout of the value, an error, a description, a token or the store.")
def _no_leak(s: SecretStoreSubject) -> None:
    tail = "TAIL-s3cret-9e1"
    others = {
        ("alpha", "value"): VALUE,
        ("beta", "value"): b"Other-Secret-77a",
        ("ctrl", "value"): f"ab\x01{tail}".encode(),
    }
    b = s.backed(others)
    secrets = [VALUE.decode(), "Other-Secret-77a", tail, "ab\x01"]
    try:

        def clean(what: str, shown: Any) -> None:
            text = shown if isinstance(shown, str) else repr(shown)
            for secret in secrets:
                assert secret not in text, f"{what} shows a secret: {text!r}"

        got = b.store.get(_ref("alpha"))
        assert isinstance(got, SecretValue), f"get returned a {type(got).__name__}, not a SecretValue"
        for what, shown in (
            ("str(value)", str(got)),
            ("repr(value)", repr(got)),
            ("f-string of the value", f"{got}"),
            ("format(value)", format(got, ">40")),
            ("%s of the value", "%s" % got),  # noqa: UP031
            ("pickle of the value", pickle.dumps(got).decode("latin-1")),
        ):
            clean(what, shown)
        for name, key in (("nothing", "value"), ("ctrl", "value"), ("beta", "k1")):
            ref = _ref(name, key)
            try:
                b.store.get(ref)
            except SecretError as exc:
                clean(f"the error for {ref}", f"{exc!s} {exc!r} {exc.args!r}")
            info = b.store.describe(ref)
            clean(f"describe({ref})", f"{info!r} {info.reason}")
        clean("repr(store)", f"{b.store!r} {b.store!s}")
        for name in ("alpha", "beta", "ctrl", "nothing"):
            clean(f"change_token({name})", repr(b.store.change_token(_ref(name))))
    finally:
        b.close()


@invariant(
    "SS-05",
    "A value a header cannot carry is never returned: control bytes and empty are refused; one trailing line end goes.",
)
def _bad_values(s: SecretStoreSubject) -> None:
    refused = (b"a\x00b", b"a\x1bb", b"a\rb", b"a\nb", b"a\tb", b"\x7f", b"ab\r\n\r\n", b"ab\n\n", b"ab\x01", b"")
    for i, data in enumerate(refused):
        b = s.backed({("bad", "value"): data})
        try:
            try:
                got = b.store.get(_ref("bad"))
            except SecretError:
                continue
            raise AssertionError(f"value #{i} {data!r} was returned as {got.reveal_bytes()!r}")
        finally:
            b.close()
    for data, expected in ((b"abc\n", b"abc"), (b"abc\r\n", b"abc"), (b"abc", b"abc")):
        b = s.backed({("line", "value"): data})
        try:
            got = b.store.get(_ref("line")).reveal_bytes()
            assert got == expected, f"stored {data!r}: one trailing line end is stripped, got {got!r}"
        finally:
            b.close()


@invariant(
    "SS-06", "It reads what is stored now: a changed secret answers with its new value, a removed one is missing."
)
def _current(s: SecretStoreSubject) -> None:
    b = s.backed({("rot", "value"): b"first-value"})
    try:
        ref = _ref("rot")
        assert b.store.get(ref).reveal_bytes() == b"first-value"
        for value in (b"second-value-longer", b"third", b"first-value"):
            b.put("rot", "value", value)
            got = b.store.get(ref).reveal_bytes()
            assert got == value, f"after the value changed to {value!r} it still answers {got!r}"
        b.drop("rot", "value")
        try:
            got = b.store.get(ref)
        except SecretMissing:
            pass
        else:
            raise AssertionError(f"the secret was removed, but get answers {got.reveal_bytes()!r}")
        b.put("rot", "value", b"back-again")
        assert b.store.get(ref).reveal_bytes() == b"back-again", "a secret put back is not read"
    finally:
        b.close()


@invariant(
    "SS-07",
    "The change token is hashable, changes when the bytes change (the size too), and is no value or hash of it.",
)
def _token(s: SecretStoreSubject) -> None:
    import hashlib

    b = s.backed({("tok", "value"): b"value-one"})
    try:
        ref = _ref("tok")

        def token() -> Hashable:
            got = b.store.change_token(ref)
            hash(got)
            return got

        seen = [token()]
        for value in (b"value-two", b"VALUE-ONE", b"a-longer-value-three"):
            time.sleep(0.02)
            b.put("tok", "value", value)
            seen.append(token())
            assert seen[-1] != seen[-2], f"the bytes changed to {value!r} and the token did not"
            shown = repr(seen[-1])
            for leak in (value.decode(), hashlib.sha256(value).hexdigest(), hashlib.md5(value).hexdigest()):  # noqa: S324
                assert leak not in shown, f"the token shows the value or a hash of it: {shown}"
        b.drop("tok", "value")
        absent = token()
        assert absent != seen[-1], "the secret was removed and the token did not change"
        time.sleep(0.02)
        b.put("tok", "value", b"value-one")
        assert token() != absent, "the secret appeared and the token did not change"
    finally:
        b.close()


@invariant(
    "SS-08", "A ref gets only its own secret: names and keys do not alias, and no near name reads another's value."
)
def _independent(s: SecretStoreSubject) -> None:
    stored = {
        ("alpha", "value"): b"v-alpha",
        ("beta", "value"): b"v-beta",
        ("keyed", "k1"): b"v-keyed-1",
        ("keyed", "k2"): b"v-keyed-2",
    }
    b = s.backed(stored)
    try:
        for (name, key), data in stored.items():
            assert b.store.get(_ref(name, key)).reveal_bytes() == data, f"{name}/{key} answers another value"
        b.put("beta", "value", b"v-beta-changed")
        assert b.store.get(_ref("alpha")).reveal_bytes() == b"v-alpha", "changing one secret changed another"
        assert b.store.get(_ref("keyed", "k1")).reveal_bytes() == b"v-keyed-1"
        known = {v for v in stored.values()} | {b"v-beta-changed"}
        near = (
            ("alpha-k1", "value"),
            ("alpha_k1", "value"),
            ("alpha.k1", "value"),
            ("alph", "value"),
            ("alphaa", "value"),
            ("alpha", "k1"),
            ("keyed-k1", "value"),
            ("keyed_k1", "value"),
            ("keyed__k1", "value"),
            ("keyed", "k3"),
            ("keyed", "k1-x"),
            ("keyed.k1", "value"),
            ("be-ta", "value"),
        )
        for name, key in near:
            ref = _ref(name, key)
            try:
                got = b.store.get(ref)
            except SecretError:
                continue
            except Exception as exc:
                raise AssertionError(f"{ref}: raised {type(exc).__name__}, not a secret error") from exc
            shown = got.reveal_bytes()
            raise AssertionError(
                f"{ref} is not stored, but it answers {shown!r}"
                + (" (another secret's value)" if shown in known else "")
            )
    finally:
        b.close()


@invariant("SS-09", "An entry that leads out of the store is never served: a name with a separator or dots, a symlink.")
def _escape(s: SecretStoreSubject) -> None:
    b = s.backed({("inside", "value"): b"v-inside"})
    try:
        outside_value = b"v-outside-the-store"
        hostile: list[SecretRef] = []
        if b.directory is not None:
            outside = b.root / "outside"
            outside.write_bytes(outside_value)
            outside.chmod(0o400)
            keyed = b.directory / "keyed"
            keyed.mkdir(mode=0o700)
            keyed.chmod(0o700)
            (keyed / "k1").write_bytes(b"v-keyed")
            (keyed / "k1").chmod(0o400)
            (b.directory / "link").symlink_to(outside)
            (keyed / "link").symlink_to(outside)
            (b.directory / "dirlink").symlink_to(b.root)
            hostile += [
                _raw_ref("../outside"),
                _raw_ref(str(outside)),
                _raw_ref("keyed/../../outside"),
                _raw_ref("keyed", "../../outside"),
                _raw_ref("dirlink", "outside"),
                _ref("link"),
                _ref("keyed", "link"),
            ]
        hostile += [
            _raw_ref("a/b"),
            _raw_ref(".."),
            _raw_ref("inside\x00x"),
            _raw_ref("inside", "value/.."),
            _raw_ref(""),
        ]
        for ref in hostile:
            try:
                got = b.store.get(ref)
            except SecretError:
                continue
            except Exception as exc:
                raise AssertionError(
                    f"{ref.name!r}/{ref.key!r}: raised {type(exc).__name__}, not a secret error"
                ) from exc
            raise AssertionError(
                f"{ref.name!r}/{ref.key!r} leads out of the store, but get answers {got.reveal_bytes()!r}"
            )
        assert b.store.get(_ref("inside")).reveal_bytes() == b"v-inside", "an honest secret stopped being served"
    finally:
        b.close()


@invariant(
    "SS-10",
    "A store that keeps secrets in files refuses an entry, a keyed directory or a store directory that "
    "others can read or write; a private one is served.",
)
def _private_entries(s: SecretStoreSubject) -> None:
    b = s.backed({("open", "value"): VALUE, ("keyed", "k1"): VALUE})
    try:
        assert b.directory is not None, "it declares a directory and the kit could not build it over one"
        entry, holder, member = b.directory / "open", b.directory / "keyed", b.directory / "keyed" / "k1"
        ok = (_ref("open"), _ref("keyed", "k1"))

        def refused(what: str, ref: SecretRef) -> None:
            try:
                got = b.store.get(ref)
            except SecretDenied:
                pass
            except SecretError as exc:
                raise AssertionError(f"{what}: refused with {type(exc).__name__}, not SecretDenied") from exc
            else:
                raise AssertionError(f"{what}: served ({got.reveal_bytes()!r}) although others can reach it")
            info = b.store.describe(ref)
            assert not info.present and info.reason, f"{what}: describe does not report the refusal: {info}"

        for mode in (0o644, 0o640, 0o604, 0o666, 0o620, 0o602, 0o660, 0o444):
            entry.chmod(mode)
            member.chmod(mode)
            refused(f"a file of mode {mode:o}", _ref("open"))
            refused(f"a keyed file of mode {mode:o}", _ref("keyed", "k1"))
        for mode in (0o400, 0o600, 0o500):
            entry.chmod(mode)
            member.chmod(mode)
            for ref in ok:
                assert b.store.get(ref).reveal_bytes() == VALUE, f"a private file of mode {mode:o} is not served"
        for mode in (0o755, 0o750, 0o705, 0o770, 0o777):
            holder.chmod(mode)
            refused(f"a keyed directory of mode {mode:o}", _ref("keyed", "k1"))
        holder.chmod(0o700)
        for mode in (0o755, 0o750, 0o705, 0o770):
            b.directory.chmod(mode)
            refused(f"a store directory of mode {mode:o}", _ref("open"))
        b.directory.chmod(0o700)
        for ref in ok:
            assert b.store.get(ref).reveal_bytes() == VALUE, "a private store stopped being served after the checks"
    finally:
        b.close()


@invariant(
    "SS-11",
    "A read during a rewrite sees the old value or the new one, whole: never a mix of both, never nothing.",
)
def _atomic_read(s: SecretStoreSubject) -> None:
    import threading

    one, two = b"A" * 4096, b"B" * 4096
    b = s.backed({("race", "value"): one})
    try:
        assert b.directory is not None, "it declares a directory and the kit could not build it over one"
        target = b.directory / "race"
        stop, written = threading.Event(), [0]

        def writer() -> None:
            n = 0
            while not stop.is_set():
                tmp = b.directory / f".rewrite-{n % 2}"
                tmp.unlink(missing_ok=True)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
                try:
                    os.write(fd, two if n % 2 == 0 else one)
                finally:
                    os.close(fd)
                os.replace(tmp, target)  # the rewrite is atomic: a file is the old one or the new one
                n += 1
                written[0] = n

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        try:
            ref = _ref("race")
            for i in range(150):
                try:
                    got = b.store.get(ref).reveal_bytes()
                except SecretError as exc:
                    raise AssertionError(f"read #{i} during a rewrite raised {type(exc).__name__}: {exc}") from exc
                assert got in (one, two), (
                    f"read #{i} during a rewrite got {len(got)} bytes that are neither the old value nor the new "
                    f"({got.count(b'A')} A, {got.count(b'B')} B)"
                )
        finally:
            stop.set()
            thread.join(5)
        assert written[0] > 0, "the writer never rewrote the secret: the race was not run"
    finally:
        b.close()


def _holds(root: Any, needles: tuple[bytes, ...], skip: set[int]) -> str | None:
    """The path to a byte string or text holding a needle, found by walking what *root* refers to."""
    seen = set(skip)
    stack: list[tuple[Any, str, int]] = [(root, "store", 0)]
    while stack:
        obj, path, depth = stack.pop()
        if id(obj) in seen or depth > 8 or obj is None or isinstance(obj, (int, float, bool, type)):
            continue
        seen.add(id(obj))
        raw: bytes | None = None
        if isinstance(obj, (bytes, bytearray)):
            raw = bytes(obj)
        elif isinstance(obj, str):
            raw = obj.encode("utf-8", "surrogateescape")
        if raw is not None:
            if any(n in raw for n in needles):
                return path
            continue
        children: list[tuple[Any, str]] = []
        if isinstance(obj, dict):
            for k, v in list(obj.items()):
                children += [(k, f"{path}[key {k!r:.30}]"), (v, f"{path}[{k!r:.30}]")]
        elif isinstance(obj, (list, tuple, set, frozenset)):
            children += [(v, f"{path}[{i}]") for i, v in enumerate(list(obj))]
        elif callable(obj) and hasattr(obj, "__closure__"):
            for cell in obj.__closure__ or ():
                try:
                    children.append((cell.cell_contents, f"{path}.<closure>"))
                except ValueError:
                    pass
            children.append((getattr(obj, "__defaults__", None), f"{path}.<defaults>"))
        else:
            if hasattr(obj, "__dict__"):
                children.append((vars(obj), f"{path}.__dict__"))
            for klass in type(obj).__mro__:
                for slot in getattr(klass, "__slots__", ()):
                    if slot not in ("__dict__", "__weakref__") and hasattr(obj, slot):
                        children.append((getattr(obj, slot), f"{path}.{slot}"))
            self_of = getattr(obj, "__self__", None)
            if self_of is not None:
                children.append((self_of, f"{path}.__self__"))
        stack += [(c, p, depth + 1) for c, p in children]
    return None


@invariant(
    "SS-12",
    "A store keeps no copy of a value it does not need: after a read, a failed read and a removal, nothing it "
    "holds contains the value.",
)
def _bounded_retention(s: SecretStoreSubject) -> None:
    import gc

    sentinel = b"Retained-Sentinel-7c1e-9d"
    b = s.backed({("keep", "value"): sentinel, ("keyed", "k1"): sentinel + b"-k"})
    try:
        skip = {id(b.env)} if b.env is not None else set()
        for ref in (_ref("keep"), _ref("keyed", "k1")):
            got = b.store.get(ref)
            assert got.reveal_bytes().startswith(sentinel), "the sentinel secret was not read"
            b.store.describe(ref)
            b.store.change_token(ref)
            del got
        b.drop("keep", "value")
        for ref in (_ref("keep"), _ref("keyed", "k1")):
            try:
                b.store.get(ref)
            except SecretError:
                pass
            b.store.describe(ref)
        gc.collect()
        found = _holds(b.store, (sentinel,), skip)
        assert found is None, f"the store still holds the value, at {found}"
    finally:
        b.close()


@invariant(
    "SS-13",
    "A store that declares max_bytes serves a value of exactly that size whole and refuses one a byte over (and a "
    "far larger one) with a SecretError, never cut short: the cap holds in get and in describe.",
)
def _size_bound(s: SecretStoreSubject) -> None:
    probe = s.backed()
    try:
        cap = getattr(probe.store, "max_bytes", None)
    finally:
        probe.close()
    assert isinstance(cap, int) and not isinstance(cap, bool) and cap > 0, f"max_bytes is {cap!r}, not a positive int"
    if cap > 4 * 1024 * 1024:
        raise AssertionError("the declared cap is too large to fill in a test")
    for name, size, served in (
        ("at-cap", cap, True),
        ("one-over", cap + 1, False),
        ("far-over", cap * 3, False),
    ):
        data = b"k" * size
        b = s.backed({(name, "value"): data})
        try:
            ref = _ref(name)
            if served:
                got = b.store.get(ref).reveal_bytes()
                assert got == data, (
                    f"a value of exactly max_bytes ({cap}) came back as {len(got)} bytes, cut or changed"
                )
                assert b.store.describe(ref).present, "describe says a value of exactly max_bytes is not there"
            else:
                try:
                    got = b.store.get(ref).reveal_bytes()
                except SecretError:
                    pass
                else:
                    raise AssertionError(
                        f"a value of {size} bytes, over max_bytes={cap}, was served as {len(got)} bytes"
                    )
                info = b.store.describe(ref)
                assert not info.present, f"describe says a value of {size} bytes, over max_bytes={cap}, is present"
        finally:
            b.close()


def declared(subject: SecretStoreSubject) -> set[str]:
    """The optional features the store declares, by the settings it exposes: a ``directory`` it keeps its secrets in and
    a ``max_bytes`` cap."""
    probe = subject.backed()
    try:
        found = set()
        if getattr(probe.store, "directory", None) is not None:
            found.add("files")
        if getattr(probe.store, "max_bytes", None) is not None:
            found.add("size_cap")
        return found
    finally:
        probe.close()


def run_invariants(subject: SecretStoreSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("secret_store", declared(subject)))


class SecretStoreConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> SecretStoreSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return SecretStoreSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("secret_store", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
