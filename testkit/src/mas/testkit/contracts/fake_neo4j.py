#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An in-process Neo4j for the kit: what the driver of a graph codec talks to, with no server and no download.

``FakeNeo4j`` is a stand-in for ``neo4j.GraphDatabase``: ``driver(uri, auth=...)`` gives a driver with
``session(database=...)``, ``execute_write`` and ``run``, over graphs kept in memory, one per ``(host, database)``.
It understands only the statements the library writes and reads (an UNWIND merge of nodes and of edges, a delete by
session or run, a match by ``sessionId`` or ``runId``, an index creation that it ignores) and it **refuses any other
statement**: a codec that changed its queries fails the kit instead of being answered with something made up. It
keeps what a real server keeps (a node is its label and ``id``; a property holds a primitive, never a map, a list of
maps, ``None`` or an integer beyond 64 bits) and it is atomic: a write transaction that fails leaves nothing behind.

``down`` makes every call raise the driver's own ``ServiceUnavailable``; ``damage`` corrupts a stored value the way a
disk or a bad migration does, so a codec's reading of a damaged graph can be checked.
"""

from __future__ import annotations

import contextlib
import copy
import re
import threading
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlparse

_PRIMITIVE = (str, int, float, bool)
_INT64 = 2**63

_NODE_MERGE = re.compile(r"UNWIND \$rows AS row\s+MERGE \(n:(\w+) \{id: row\.__id\}\)\s+SET n \+= row\.__props\s*$")
_EDGE_MERGE = re.compile(
    r"UNWIND \$rows AS row\s+MERGE \(a(?::(\w+))? \{id: row\.from_id\}\)\s+"
    r"MERGE \(b(?::(\w+))? \{id: row\.to_id\}\)\s+"
    r"MERGE \(a\)-\[r:(\w+)\]->\(b\)\s+SET r \+= row\.props\s*$"
)
_DELETE = re.compile(r"MATCH \(n \{(sessionId|runId): \$(\w+)\}\) DETACH DELETE n RETURN count\(n\) AS cnt\s*$")
_NODES = re.compile(r"MATCH \(n \{(sessionId|runId): \$(\w+)\}\) RETURN n\s*$")
_EDGES = re.compile(
    r"MATCH \(a \{(sessionId|runId): \$(\w+)\}\)-\[r\]->\(b \{(sessionId|runId): \$(\w+)\}\)\s+"
    r"RETURN a\.id AS from_id, b\.id AS to_id, type\(r\) AS edge_type,\s+properties\(r\) AS edge_props\s*$"
)
_INDEX = re.compile(r"CREATE INDEX \w+ IF NOT EXISTS FOR \(n:\w+\) ON \(n\.\w+\)\s*$")


class UnsupportedStatement(ValueError):
    """The fake server was sent a statement the library does not write: the kit must learn it before it answers."""


class _Graph:
    def __init__(self) -> None:
        self.nodes: dict[tuple[str, str], dict[str, Any]] = {}
        self.edges: dict[tuple[tuple[str, str], tuple[str, str], str], dict[str, Any]] = {}

    def copy(self) -> _Graph:
        out = _Graph()
        out.nodes = copy.deepcopy(self.nodes)
        out.edges = copy.deepcopy(self.edges)
        return out


class _Node:
    """What a result gives for a node: its labels and its properties."""

    def __init__(self, label: str, props: dict[str, Any]) -> None:
        self.labels = frozenset({label}) if label else frozenset()
        self._props = dict(props)

    def items(self) -> Any:
        return self._props.items()


class _Record(dict):
    pass


class _Result:
    def __init__(self, records: list[_Record]) -> None:
        self._records = records

    def __iter__(self) -> Iterator[_Record]:
        return iter(self._records)

    def single(self, strict: bool = True) -> _Record | None:
        if len(self._records) == 1:
            return self._records[0]
        if strict:
            raise ValueError(f"{len(self._records)} records, not one")
        return self._records[0] if self._records else None


def _check_props(props: dict[str, Any]) -> None:
    for key, value in props.items():
        if not isinstance(value, _PRIMITIVE):
            raise TypeError(f"Property values can only be of primitive types: {key} is a {type(value).__name__}")
        if isinstance(value, int) and not isinstance(value, bool) and not -_INT64 <= value < _INT64:
            raise OverflowError(f"{key}: the integer does not fit in 64 bits")


class _Tx:
    def __init__(self, server: FakeNeo4j, graph: _Graph) -> None:
        self._server, self._graph = server, graph

    def run(self, cypher: str, **params: Any) -> _Result:
        self._server._check_up()
        return self._server._execute(self._graph, cypher, params)


class _Session:
    def __init__(self, server: FakeNeo4j, database: str, host: str) -> None:
        self._server, self._key = server, (host, database)

    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def run(self, cypher: str, **params: Any) -> _Result:
        self._server._check_up()
        with self._server._lock:
            graph = self._server.graphs.setdefault(self._key, _Graph())
            staged = graph.copy()
            result = self._server._execute(staged, cypher, params)
            self._server.graphs[self._key] = staged
        return result

    def execute_write(self, fn: Callable[[_Tx], Any], *args: Any, **kwargs: Any) -> Any:
        self._server._check_up()
        with self._server._lock:
            graph = self._server.graphs.setdefault(self._key, _Graph())
            staged = graph.copy()
            out = fn(_Tx(self._server, staged), *args, **kwargs)
            self._server.graphs[self._key] = staged  # committed only when the whole transaction ran
        return out


class _Driver:
    def __init__(self, server: FakeNeo4j, uri: str, auth: Any) -> None:
        self._server, self.uri, self.auth = server, uri, auth
        self._host = urlparse(uri).hostname or uri

    def session(self, database: str = "neo4j", **_: Any) -> _Session:
        return _Session(self._server, database, self._host)

    def close(self) -> None:
        return None

    def __enter__(self) -> _Driver:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class FakeNeo4j:
    """``GraphDatabase`` over graphs in memory: ``FakeNeo4j().driver(uri, auth=(user, password))``."""

    def __init__(self) -> None:
        self.graphs: dict[tuple[str, str], _Graph] = {}
        self.down = False
        self.statements: list[str] = []
        self._lock = threading.RLock()

    # -- the driver's side -------------------------------------------------------------------------------------

    def driver(self, uri: str, *, auth: Any = None, **_: Any) -> _Driver:
        return _Driver(self, uri, auth)

    def _check_up(self) -> None:
        if self.down:
            from neo4j.exceptions import ServiceUnavailable

            raise ServiceUnavailable("Unable to retrieve routing information: the server is not listening")

    # -- what a test can do to the stored graph ----------------------------------------------------------------

    def damage(self, host: str, database: str, mode: str) -> int:
        """Corrupt every stored JSON property of the graph (``cut``: ends inside the value, ``garbage``: not JSON).

        Returns the number of values it damaged."""
        hit = 0
        graph = self.graphs.get((host, database))
        if graph is None:
            return 0
        for props in [*graph.nodes.values(), *graph.edges.values()]:
            for key, value in list(props.items()):
                if isinstance(value, str) and value.startswith("__json__:"):
                    body = value[len("__json__:") :]
                    props[key] = "__json__:" + (body[: len(body) // 2] if mode == "cut" else "\x00garbage{{{")
                    hit += 1
        return hit

    # -- the statements the library writes and reads -----------------------------------------------------------

    def _execute(self, graph: _Graph, cypher: str, params: dict[str, Any]) -> _Result:
        self.statements.append(cypher)
        text = cypher.strip()
        if _INDEX.match(text):
            return _Result([])
        if m := _NODE_MERGE.match(text):
            for row in params["rows"]:
                props = dict(row["__props"])
                _check_props(props)
                node = graph.nodes.setdefault((m.group(1), row["__id"]), {"id": row["__id"]})
                node.update(props)
            return _Result([])
        if m := _EDGE_MERGE.match(text):
            from_label, to_label, edge_type = m.groups()
            for row in params["rows"]:
                props = dict(row["props"])
                _check_props(props)
                a = self._merge_node(graph, from_label or "", row["from_id"])
                b = self._merge_node(graph, to_label or "", row["to_id"])
                graph.edges.setdefault((a, b, edge_type), {}).update(props)
            return _Result([])
        if m := _DELETE.match(text):
            return self._delete(graph, m.group(1), params[m.group(2)])
        if m := _NODES.match(text):
            key, value = m.group(1), params[m.group(2)]
            return _Result([_Record(n=_Node(label, p)) for (label, _), p in graph.nodes.items() if p.get(key) == value])
        if m := _EDGES.match(text):
            key, value = m.group(1), params[m.group(2)]
            out = []
            for (a, b, edge_type), props in graph.edges.items():
                na, nb = graph.nodes.get(a), graph.nodes.get(b)
                if na and nb and na.get(key) == value and nb.get(key) == value:
                    out.append(_Record(from_id=a[1], to_id=b[1], edge_type=edge_type, edge_props=dict(props)))
            return _Result(out)
        raise UnsupportedStatement(f"the kit's fake Neo4j does not know this statement: {text[:120]!r}")

    @staticmethod
    def _merge_node(graph: _Graph, label: str, node_id: str) -> tuple[str, str]:
        if label:
            graph.nodes.setdefault((label, node_id), {"id": node_id})
            return (label, node_id)
        for key in graph.nodes:  # no label: MERGE matches a node of any label, and creates one without when none is
            if key[1] == node_id:
                return key
        graph.nodes[("", node_id)] = {"id": node_id}
        return ("", node_id)

    @staticmethod
    def _delete(graph: _Graph, key: str, value: Any) -> _Result:
        gone = {k for k, p in graph.nodes.items() if p.get(key) == value}
        for k in gone:
            del graph.nodes[k]
        for edge in [e for e in graph.edges if e[0] in gone or e[1] in gone]:
            del graph.edges[edge]
        return _Result([_Record(cnt=len(gone))])


@contextlib.contextmanager
def patched(server: FakeNeo4j) -> Iterator[None]:
    """``neo4j.GraphDatabase.driver`` is the fake's while the block runs (the library imports it at call time)."""
    from neo4j import GraphDatabase

    old = GraphDatabase.__dict__["driver"]
    GraphDatabase.driver = staticmethod(server.driver)  # type: ignore[method-assign]
    try:
        yield
    finally:
        GraphDatabase.driver = old  # type: ignore[method-assign]
