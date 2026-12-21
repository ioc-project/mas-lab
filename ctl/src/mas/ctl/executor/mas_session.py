#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared MAS compose → materialize → session bootstrap (CLI and bench)."""

from __future__ import annotations

import logging
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mas.ctl.compose.models import EffectiveBindManifest, ResolvedInfra
from mas.ctl.compose.pattern_registry import resolve_design_pattern_registry_id
from mas.ctl.compose.placement_registry import get_placement_backend
from mas.ctl.compose.runner import ComposeResult
from mas.ctl.executor.stacks import ChainHandles, chain_links
from mas.ctl.infra.identities import agency_ids, agency_row_id, has_chain, peers_of
from mas.ctl.infra.identities import entry_agent_id as entry_agent_id
from mas.ctl.infra.resolve import application_endpoint_is_used
from mas.ctl.manifest.mas_agent_merge import (
    enrich_entry_agent_for_delegation,
    has_standalone_send_api,
    wire_entry_engine_delegation,
)
from mas.ctl.session.controller import ConversationConfig, SessionController
from mas.ctl.ui.turn_result import turn_failed, turn_failure_message
from mas.library.standard.lib.comm.receive_host import Paused
from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.library.standard.lib.stack.handle import RunTurnFn as RunTurnFn
from mas.runtime.agent_defaults import default_pattern_plugin_id
from mas.runtime.contracts.agent_comm import inbound_send
from mas.runtime.contracts.apis import declared_uses
from mas.runtime.contracts.delegation import communication_peers, reachable_peers
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.registry.agent_comm_routes import AgentCommRoute, build_agent_comm_routes
from mas.runtime.secrets import load_checked_document

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _SessionComm:
    """The links a session's agents send with: the default in-process one, and each agent's chain link."""

    local: Any
    handlers: dict[str, Any]
    chain_routes: dict[str, dict[str, AgentCommRoute]]

    def comm_for(self, agent_id: str) -> Any:
        return self.handlers.get(agent_id, self.local)


def _session_comm(
    materialized: MaterializedMas,
    registry: Any,
    *,
    run_turn: RunTurnFn,
    local_ids: list[str],
    session_id: str = "",
) -> _SessionComm:
    """The library default ``agent_comm`` link, plus each agent's links on the Flavour's chains."""
    compose = materialized.compose
    return open_session_comm(
        registry,
        compose.resolved_infra or ResolvedInfra(),
        compose.mas_config,
        run_turn=run_turn,
        local_ids=local_ids,
        handles=materialized.stack_handles,
        registries=session_registries(materialized.materialized.instances),
        instances=materialized.materialized.instances,
        session_id=session_id,
    )


def _bind_receive(
    materialized: MaterializedMas,
    agent_id: str,
    manifest: dict[str, Any],
    session_id: str,
    run_turn: RunTurnFn | None = None,
    comm: Any = None,
    routes: dict[str, AgentCommRoute] | None = None,
) -> None:
    """The receive API plugin the agent spec names, and a worker when that plugin wakes on enqueue.

    The agent's ``turn_end`` plugin, if any, goes to the same inbox with the send tool: the inbox makes the call the
    plugin returns through it, as the model's own call goes."""
    from mas.ctl.manifest.spec_bindings import SpecBindingError
    from mas.ctl.session.receive_api import DEFAULT, receive_from_spec, receive_name, unmet_needs

    problems = unmet_needs(manifest.get("spec"), agent_id, receive_name(manifest.get("spec")) or DEFAULT)
    if problems:
        raise SpecBindingError("; ".join(problems))
    handles = materialized.stack_handles
    if run_turn is not None and handles.run_turn is None:
        handles.inbox_host(agent_id, run_turn, session_id)  # the entry agent's turn is known before any link asks
    if handles.run_turn is None:
        return
    host = handles.host_of(agent_id)
    plugin = receive_from_spec(manifest)
    host.set_plugin(agent_id, plugin)
    raw = (manifest.get("spec") or {}).get("turn_end")
    if raw is not None and comm is not None:
        from types import SimpleNamespace

        from mas.library.standard.plugins.system_tools.send import SendTool
        from mas.runtime.contracts.send_api import build_send_api
        from mas.runtime.contracts.turn_end import build_turn_end

        tool = SendTool(
            comm=comm,
            routes=routes,
            allowed_peers=reachable_peers(manifest, agent_id=agent_id),
            apis=build_send_api(manifest.get("spec")),
        )
        tool.answers = handles.answer  # ``to: user`` goes to the run's mailbox
        ctx = SimpleNamespace(
            agent_id=agent_id,
            manifest=manifest,
            agent_comm=comm,
            agent_comm_routes=routes,
            delegation_peer_descriptions=None,
            send_peer_descriptions=None,
        )
        host.set_turn_end(
            agent_id,
            build_turn_end(raw),
            call=lambda name, args, headers=None: tool.acall_delegate_tool(name, args, headers=headers, ctx=ctx),
        )
    if "inbox.wake" in declared_uses(type(plugin), "receive_api"):
        host.start_worker(agent_id, session_id)


def follow_lifecycle(host: Any, instance: Any) -> None:
    """The inbox follows the lifecycle of its agent's kernel: a pause holds its queue, a resume serves it, an abort
    refuses it (``docs/references/run-lifecycle.md``). A stand-in that is no runtime instance has no lifecycle."""
    if not isinstance(instance, RuntimeInstance):
        return
    actions = {"pause": host.pause, "resume": host.resume, "abort": host.abort}
    instance.on_lifecycle(lambda kind: actions[kind]())


def session_registries(instances: dict[str, Any]) -> dict[str, Any]:
    """Each running agent's session state registry, by agent id; a stand-in that is no runtime instance has none."""
    return {
        agent_id: instance.kernel.config.state
        for agent_id, instance in instances.items()
        if isinstance(instance, RuntimeInstance)
    }


def open_session_comm(
    registry: Any,
    resolved: ResolvedInfra,
    mas_config: dict[str, Any] | None,
    *,
    run_turn: RunTurnFn,
    local_ids: list[str],
    handles: ChainHandles,
    peers: dict[str, set[str]] | None = None,
    registries: dict[str, Any] | None = None,
    instances: dict[str, Any] | None = None,
    session_id: str = "",
) -> _SessionComm:
    """The links every entry point (run-mas, chat, tui, benchmark runs) gives its local agents.

    The chains opened for them go into ``handles``; the caller closes it when the session ends.
    ``peers`` names each agent's next hops when there is no MAS to read them from (an agent run alone
    reads them from its own spec).
    """
    session = str(session_id or "")
    for agent_id in local_ids:
        host = handles.inbox_host(agent_id, run_turn, session)
        session_state = (registries or {}).get(agent_id)
        if session_state is not None:
            host.declare_state(session_state, agent_id=agent_id)
        follow_lifecycle(host, (instances or {}).get(agent_id))
    local = registry.create("agent_comm", binding=None, run_turn=run_turn, inbox_of=handles.host_of, session=session)
    if not has_chain(resolved):
        return _SessionComm(local, {}, {})
    agent_ids = list(dict.fromkeys([*local_ids, *agency_ids(mas_config)]))
    handlers, routes = chain_links(
        registry,
        resolved,
        run_turn=run_turn,
        local_ids=local_ids,
        handles=handles,
        peers=peers if peers is not None else peers_of(mas_config, agent_ids),
        registries=registries,
    )
    return _SessionComm(local, handlers, routes)


def direct_peer_routes(
    registry: Any, resolved: ResolvedInfra, names: list[str], endpoints: dict[str, str] | None = None
) -> dict[str, AgentCommRoute | list[AgentCommRoute]]:
    """The route to each of ``names`` that an infra Application row reaches directly (a url), by name.

    ``endpoints`` maps a member that has ``endpoint:`` to the row it names; any other name looks for its own row.
    A row may list ``links``: other Application rows that reach the same agent. The agent then has several links, the
    row's own first (``priority`` of each row, else in the order listed); a ``fallback`` moves a send to the next.

    A name with no used Application row is left out: it rides a Flavour chain or the in-process link.
    """
    routes: dict[str, AgentCommRoute | list[AgentCommRoute]] = {}
    for name in names:
        row = (endpoints or {}).get(name, name)
        binding = resolved.applications.get(row)
        if not isinstance(binding, dict) or not application_endpoint_is_used(binding):
            continue
        links = [_peer_link(registry, name, row, binding, None)]
        for step, other in enumerate(binding.get("links") or (), start=1):
            extra = resolved.applications.get(str(other))
            if not isinstance(extra, dict) or not application_endpoint_is_used(extra):
                raise ValueError(f"infra Application {row!r} lists link {other!r}, which is not a used Application row")
            links.append(_peer_link(registry, name, str(other), extra, 100 - step))
        routes[name] = links if len(links) > 1 else links[0]
    return routes


def _peer_link(registry: Any, name: str, row: str, binding: dict[str, Any], rank: int | None) -> AgentCommRoute:
    kind = str(binding.get("protocol") or binding.get("kind") or "").strip()
    params = {key: binding[key] for key in ("url", "headers", "timeout") if key in binding}
    if "url" not in params:
        raise ValueError(f"infra Application endpoint for agent {name!r} requires url")
    handler = registry.create("agent_comm", binding={"type": kind, "params": params})
    priority = binding.get("priority")
    return AgentCommRoute(name, kind, handler, priority if isinstance(priority, int) else rank, f"{kind}:{row}")


def send_fallback_params(resolved: ResolvedInfra | None) -> dict[str, Any] | None:
    """Params of the ``fallback`` step of the infra pipeline that applies to a send (``max_routes``, ``on``,
    ``deadline_s``), or None when the manifest has no such step (the layer's defaults then apply)."""
    from mas.runtime.layers.compose import layer_id

    for step in (resolved.send_pipeline if resolved is not None else None) or ():
        if layer_id(step) == "fallback":
            return dict(step.get("params") or {})
    return None


def discover_peer_agents(
    registry: Any, peer_routes: dict[str, AgentCommRoute | list[AgentCommRoute]]
) -> dict[str, tuple[AgentCommRoute, tuple[str, ...]]]:
    """Ask each distinct peer link which agents it serves (``spec.agency.discover_peers``), once, at startup.

    A link answers through ``alist_agents()``; one that cannot stays a wildcard and adds nothing. A scan that failed
    is logged and the routes are the manifest's."""
    from mas.library.standard.lib.comm.peer_directory import scan_peers
    from mas.runtime.contracts.provider_directory import DiscoveryFailed

    links: dict[str, AgentCommRoute] = {}
    seen: set[int] = set()
    for held in peer_routes.values():
        for link in (held,) if isinstance(held, AgentCommRoute) else held:
            if id(link.handler) not in seen:
                seen.add(id(link.handler))
                links[link.provider] = link
    if not links:
        return {}
    directory = registry.create("provider_directory", binding=None)
    try:
        found = run_coroutine(scan_peers(directory, links))
    except DiscoveryFailed as exc:
        logger.warning("peer discovery failed, the routes are the manifest's: %s", exc)
        return {}
    _announce_peers(registry, directory)
    return found


def _announce_peers(registry: Any, directory: Any) -> None:
    """Say what the peer scan learned to the run: its snapshot and the table version built from it (a state whose
    listings do not build a table is not announced; the agent routes refuse the tie when they are built)."""
    from mas.runtime.contracts.route_table import RouteConflict
    from mas.runtime.registry.route_state import RouteState

    state = RouteState(directory, registry.create("route_table", binding=None))
    try:
        state.build()
    except RouteConflict:
        return
    state.announce()


def run_coroutine(coro: Any) -> Any:
    """Run *coro* to its end from synchronous code, also when a loop is already running in this thread."""
    import asyncio
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def best_peer_routes(
    peer_routes: dict[str, AgentCommRoute | list[AgentCommRoute]],
    local: Any,
    local_ids: list[str],
    *,
    fallback: dict[str, Any] | None = None,
) -> dict[str, AgentCommRoute]:
    """One route per peer, carrying its other links as ``alternates`` (the table orders them, a tie is refused)."""
    routes = build_agent_comm_routes(local_ids, local, peer_routes, delegated_names=(), fallback=fallback)
    return {name: routes[name] for name in peer_routes}


def standalone_peer_ids(manifest: dict[str, Any] | None, agent_id: str) -> list[str]:
    """The next hops an agent run alone declares in its own ``spec.communication.peers``."""
    return [p["id"] for p in communication_peers(manifest) or [] if p["id"] != agent_id]


def open_single_agent_chains(
    instance: Any,
    agent_id: str,
    resolved: ResolvedInfra | None,
    *,
    display: Any = None,
    verbose: int = 0,
    manifest: dict[str, Any] | None = None,
    manifest_dir: Path | None = None,
) -> ChainHandles:
    """Link a one-agent session on the Flavour's chains, as run-mas links each of its agents.

    The agent joins a chain when its Application row serves it (``listen``); requests that arrive run a
    turn on ``instance``. With ``manifest``, the peers its ``spec.communication.peers`` declares are
    reached the way the Flavour binds them (a chain, or an Application row with a url), with no MAS
    manifest involved. With no chain and no peer bound this opens nothing.
    """
    from mas.runtime.registry import get_registry

    handles = ChainHandles()
    resolved = resolved or ResolvedInfra()
    declared = standalone_peer_ids(manifest, agent_id)
    registry = get_registry()
    direct = direct_peer_routes(registry, resolved, declared)
    if not has_chain(resolved) and not direct:
        return handles
    run_turn = make_workflow_send(
        SimpleNamespace(instances={agent_id: instance}, bus=None),
        display=display,
        verbose=verbose,
        handles=handles,
    )
    try:
        comms = open_session_comm(
            registry,
            resolved,
            None,
            run_turn=run_turn,
            local_ids=[agent_id],
            handles=handles,
            peers={agent_id: set(declared)} if declared else {},
            registries=session_registries({agent_id: instance}),
            instances={agent_id: instance},
            session_id=str(getattr(instance, "session_id", "") or ""),
        )
        routes = {
            **best_peer_routes(direct, comms.local, [agent_id], fallback=send_fallback_params(resolved)),
            **(comms.chain_routes.get(agent_id) or {}),
        }
        reachable = [peer for peer in declared if peer in routes]
        for peer in declared:
            if peer not in routes:
                logger.warning(
                    "agent %r declares peer %r, but the Flavour binds no chain or Application row for it",
                    agent_id,
                    peer,
                )
        if reachable:
            engine = getattr(getattr(instance, "driver", None), "engine", None)
            wire_entry_engine_delegation(
                engine,
                manifest or {},
                manifest_dir or Path.cwd(),
                comm=comms.comm_for(agent_id),
                entry_agent_id=agent_id,
                routes=routes,
                peers=reachable,
                answers=handles.answer,
            )
    except BaseException:  # a signal during the start too
        handles.close()
        raise
    return handles


@dataclass(frozen=True)
class MaterializedMas:
    """Compose output plus materialized runtime instances."""

    compose: ComposeResult
    materialized: Any
    mas_base_dir: Path
    # The Flavour chains the session opened; the run closes them when it ends.
    stack_handles: ChainHandles = field(default_factory=ChainHandles)


@dataclass(frozen=True)
class PreparedEntrySession:
    """Entry agent instance with delegation wiring applied."""

    instance: Any
    enriched_manifest: dict[str, Any]
    manifest_path: Path
    entry_agent_id: str
    # Minted here if the caller didn't already have one — this IS "the first
    # request to the first agent of the MAS" (prepare_delegation_entry_session
    # runs once, before the entry agent's own first turn). The caller must
    # reuse this same value for the entry agent's own SessionController and
    # for wire_peer_delegation, so every agent in the run shares it.
    session_id: str = ""
    working_memory_registry: WorkingMemoryRegistry | None = None


def agent_manifest_label(manifest: dict[str, Any], manifest_path: Path) -> str:
    """Resolve agent id for observability from OASF agent doc or bench runtime dict."""
    meta = manifest.get("metadata") or {}
    if meta.get("name"):
        return str(meta["name"])
    mas = manifest.get("mas") or {}
    if mas.get("entry_agent"):
        return str(mas["entry_agent"])
    for row in manifest.get("agents") or []:
        if isinstance(row, dict):
            label = row.get("name") or row.get("id")
            if label:
                return str(label)
    resolved = entry_agent_id(manifest)
    if resolved != "agent":
        return resolved
    return manifest_path.stem or "agent"


def agent_manifest_path(bind: EffectiveBindManifest, agent_id: str) -> Path | None:
    for agent in bind.agents:
        if agent.agent_id != agent_id:
            continue
        manifest_path = agent.manifest_path
        if not manifest_path:
            return None
        mp = Path(manifest_path)
        if not mp.is_absolute():
            base = bind.mas_base_dir or Path.cwd()
            mp = (base / mp).resolve()
        return mp
    return None


def load_agent_manifest_from_bind(
    bind: EffectiveBindManifest, agent_id: str, *, resolved_infra: ResolvedInfra | None = None
) -> dict[str, Any] | None:
    """The agent as the session builds it: ``compile_agent`` against the bind's MAS patches and infra."""
    mp = agent_manifest_path(bind, agent_id)
    if mp is None or not mp.is_file():
        return None
    doc = load_checked_document(mp)
    if not doc:
        return doc
    from mas.ctl.compile import compile_agent

    composed = bind.composed_application
    return compile_agent(
        doc,
        agent_id=agent_id,
        mas=composed.config if composed is not None else None,
        agent_patches=composed.agent_patches if composed is not None else None,
        manifest_dir=mp.parent,
        resolved_infra=resolved_infra or bind.resolved_infra,
        app_root=bind.mas_base_dir,
        index=composed.index() if composed is not None else None,
    )


def resolve_entry_pattern_plugin_id(
    compose: ComposeResult | None,
    entry_id: str,
    *,
    entry_manifest: dict[str, Any] | None = None,
) -> str:
    """Pattern plugin id from compose bind slice, else merged entry manifest."""
    if compose is not None:
        for agent in compose.bind.agents:
            if agent.agent_id == entry_id:
                return agent.pattern_plugin_id
    if entry_manifest:
        spec = entry_manifest.get("spec") or {}
        dp = spec.get("design_pattern")
        if isinstance(dp, dict):
            return resolve_design_pattern_registry_id(dp)
    return default_pattern_plugin_id()


def materialize_mas_compose(compose: ComposeResult, *, mas_base_dir: Path | None = None) -> MaterializedMas:
    base = mas_base_dir or compose.bind.mas_base_dir or Path.cwd()
    # The agents are built from the infra the session bound (a Flavour's stacks, an Identity row's records), not from
    # the infra the compose step resolved before any Flavour was applied.
    bind = replace(compose.bind, resolved_infra=compose.resolved_infra)
    materialized = get_placement_backend(compose.plan.strategy).materialize(bind, compose.plan)
    return MaterializedMas(compose=compose, materialized=materialized, mas_base_dir=base)


def bind_hitl_responders(
    materialized: Any,
    prepared: Any,
    *,
    entry_id: str,
    declared: str,
    flavour_spec: dict[str, Any] | None,
    interactive: bool,
) -> None:
    """Every agent of the run answers a hold as its governance says (``hitl_mode``). With no operator a hold is
    refused unless a Control says ``auto-approve``, so the turn of any agent ends instead of waiting for an answer
    nobody gives; with one, the hold goes to the operator (``ChainHandles.held`` for an agent other than the entry)."""
    from mas.ctl.manifest.agency_groups import group_members
    from mas.ctl.session.hitl_config import resolve_hitl_from_manifest

    compose = materialized.compose
    groups = group_members(compose.mas_config) if isinstance(compose.mas_config, dict) else None
    agents = {name: (agent, None) for name, agent in materialized.materialized.instances.items()}
    agents[entry_id] = (prepared.instance, prepared.enriched_manifest)
    for agent_id, (instance, manifest) in agents.items():
        responder, _ = resolve_hitl_from_manifest(
            manifest or load_agent_manifest_from_bind(compose.bind, agent_id),
            session_interactive=interactive,
            flavour_spec=flavour_spec,
            agent_id=agent_id,
            entry_id=declared,
            groups=groups,
        )
        if responder is not None:
            instance.driver.hitl = responder


def prepare_delegation_entry_session(
    materialized: MaterializedMas,
    *,
    entry_id: str,
    entry_manifest: dict[str, Any] | None = None,
    entry_manifest_path: Path | None = None,
    display: Any = None,
    verbose: int = 0,
    session_id: str = "",
    trace: bool = False,
    trace_timestamps: bool = False,
    trace_engine: bool = False,
    trace_summary: bool = False,
    trace_color: bool = False,
) -> PreparedEntrySession:
    """Wire dynamic-delegation entry agent (same path as ``execute_run_mas``).

    Mints ``session_id`` if the caller doesn't already have one — this is
    "the first request to the first agent" for a fresh MAS run, since this
    runs once, before the entry agent's own first turn. The caller must
    reuse the returned ``PreparedEntrySession.session_id`` for the entry
    agent's own ``SessionController`` and for ``wire_peer_delegation``, so
    every agent shares the same session.
    """
    compose = materialized.compose
    instance = materialized.materialized.instances.get(entry_id)
    if instance is None:
        raise KeyError(f"entry agent {entry_id!r} not materialized (have: {list(materialized.materialized.instances)})")

    if hasattr(instance.driver, "agent_id"):
        instance.driver.agent_id = entry_id

    resolved_session_id = session_id or str(uuid.uuid4())
    working_memory_registry = WorkingMemoryRegistry()
    materialized.materialized._session_working_memory_registry = working_memory_registry

    manifest_path = entry_manifest_path or agent_manifest_path(compose.bind, entry_id)
    agent_manifest = entry_manifest or load_agent_manifest_from_bind(compose.bind, entry_id) or {}
    entry_manifest_dir = manifest_path.parent if manifest_path else materialized.mas_base_dir

    enriched = enrich_entry_agent_for_delegation(
        agent_manifest,
        compose.mas_config,
        manifest_dir=entry_manifest_dir,
        mas_base_dir=materialized.mas_base_dir,
        agent_id=entry_id,
    )
    from mas.ctl.executor.subagent_spawner import ledger_from_engine
    from mas.library.standard.plugins.system_tools.spawn_ledger import SpawnLedger
    from mas.runtime.system_plugins.grants import spawn_subagent_params

    spawn_params = spawn_subagent_params(enriched.get("spec")) or {}
    engine = getattr(getattr(instance, "driver", None), "engine", None)
    ledger = ledger_from_engine(engine)
    if ledger is None:
        ledger = SpawnLedger.from_params(spawn_params)
    materialized.materialized._subagent_spawn_ledger = ledger
    from mas.runtime.registry import get_registry

    registry = get_registry()
    run_turn = make_workflow_send(
        materialized.materialized,
        display=display,
        verbose=verbose,
        from_agent=entry_id,
        session_id=resolved_session_id,
        working_memory_registry=working_memory_registry,
        trace=trace,
        trace_timestamps=trace_timestamps,
        trace_engine=trace_engine,
        trace_summary=trace_summary,
        trace_color=trace_color,
        handles=materialized.stack_handles,
    )
    comms = _session_comm(
        materialized, registry, run_turn=run_turn, local_ids=[entry_id], session_id=resolved_session_id
    )
    peers = reachable_peers(enriched, agent_id=entry_id)
    wire_entry_engine_delegation(
        getattr(getattr(instance, "driver", None), "engine", None),
        enriched,
        entry_manifest_dir,
        comm=comms.comm_for(entry_id),
        entry_agent_id=entry_id,
        mas_config=compose.mas_config,
        mas_base_dir=materialized.mas_base_dir,
        routes=comms.chain_routes.get(entry_id),
        peers=peers or None,
        answers=materialized.stack_handles.answer,
    )
    from mas.ctl.executor.subagent_spawner import wire_subagent_spawning

    pool = materialized.stack_handles.contexts
    pool.claim(entry_id, "")  # the user's turns run on the instance the run built, in the default context

    def wire_context(child: Any, _agent_id: str = entry_id) -> None:
        """Give another context of the entry agent what the first has: delegation, peers, subagents."""
        child_engine = getattr(getattr(child, "driver", None), "engine", None)
        wire_entry_engine_delegation(
            child_engine,
            enriched,
            entry_manifest_dir,
            comm=comms.comm_for(_agent_id),
            entry_agent_id=_agent_id,
            mas_config=compose.mas_config,
            mas_base_dir=materialized.mas_base_dir,
            routes=comms.chain_routes.get(_agent_id),
            peers=peers or None,
            answers=materialized.stack_handles.answer,
        )
        wire_subagent_spawning(
            child_engine,
            materialized=materialized.materialized,
            manifest=enriched,
            manifest_dir=entry_manifest_dir,
            parent_agent_id=_agent_id,
            session_id=resolved_session_id,
            working_memory_registry=working_memory_registry,
            display=display,
            verbose=verbose,
            flavour_spec=compose.bind.flavour_spec,
            parent_spec=compose.mas_config,
            entry_id=entry_id,
        )

    pool.wiring(entry_id, wire_context)
    # the entry agent has a receive API too: a message sent back to it starts a turn
    _bind_receive(
        materialized,
        entry_id,
        enriched,
        resolved_session_id,
        run_turn,
        comm=comms.comm_for(entry_id),
        routes=comms.chain_routes.get(entry_id),
    )

    def deliver(recipient: str, sender: str, text: str) -> None:
        """A background subagent's answer: a ``publish`` in the parent's inbox."""
        import time
        import uuid

        from mas.runtime.contracts.receive_api import Envelope

        env = Envelope(
            uuid.uuid4().hex, resolved_session_id, sender, recipient, time.time(), text, {"intent": "publish"}
        )
        materialized.stack_handles.host_of(recipient).put(env)

    materialized.materialized.deliver = deliver
    wire_subagent_spawning(
        getattr(instance.driver, "engine", None),
        materialized=materialized.materialized,
        manifest=enriched,
        manifest_dir=entry_manifest_dir,
        parent_agent_id=entry_id,
        session_id=resolved_session_id,
        working_memory_registry=working_memory_registry,
        display=display,
        verbose=verbose,
        flavour_spec=compose.bind.flavour_spec,
        parent_spec=compose.mas_config,
        entry_id=entry_id,
    )
    return PreparedEntrySession(
        instance=instance,
        enriched_manifest=enriched,
        manifest_path=manifest_path or entry_manifest_dir / f"{entry_id}.yaml",
        entry_agent_id=entry_id,
        session_id=resolved_session_id,
        working_memory_registry=working_memory_registry,
    )


def wire_peer_delegation(
    materialized: MaterializedMas,
    *,
    entry_id: str,
    display: Any = None,
    verbose: int = 0,
    already_wired: "set[str] | None" = None,
    session_id: str = "",
    working_memory_registry: WorkingMemoryRegistry | None = None,
    trace: bool = False,
    trace_timestamps: bool = False,
    trace_engine: bool = False,
    trace_summary: bool = False,
    trace_color: bool = False,
) -> list[str]:
    """Wire delegation onto every agent that declares its own ``delegates_to``
    peers in the MAS workflow topology — not just the entry agent.

    ``prepare_delegation_entry_session`` only ever wires the entry agent's
    engine (``wire_entry_engine_delegation`` called once). An agent that is
    itself a delegate (e.g. ``schedule_agent``, delegated to by
    ``moderator``) never gets its own ``.delegation`` set — if IT tries to
    further delegate (``delegate_to_concierge_agent``), the call falls
    through to the manifest tool-provider path and fails outright with
    ``ToolExecutionError``: nested/multi-level delegation silently doesn't
    work today. ``reachable_peers`` (runtime's delegation policy) already
    supports resolving peers for *any* agent_id in the workflow topology —
    only the wiring here was hardcoded to the entry agent.

    Safe to call with a single shared ``run_turn`` closure across every
    delegating agent: parent-call linkage is now a real, explicit
    ``caller_call_id`` threaded through the delegation contract (see
    ``InvokeEngineIo.call_id`` / ``execute_engine_tool`` /
    ``DelegationContract``), resolved fresh at each dispatch — it no longer
    depends on which closure or which ``from_agent`` was captured at
    wiring time.

    Returns the list of agent_ids newly wired (for logging/testing).
    """
    from mas.runtime.contracts.delegation import reachable_peers

    compose = materialized.compose
    wired: set[str] = set(already_wired or ())
    run_turn = make_workflow_send(
        materialized.materialized,
        display=display,
        verbose=verbose,
        from_agent=entry_id,
        session_id=session_id,
        working_memory_registry=working_memory_registry,
        trace=trace,
        trace_timestamps=trace_timestamps,
        trace_engine=trace_engine,
        trace_summary=trace_summary,
        trace_color=trace_color,
        handles=materialized.stack_handles,
    )
    spec = compose.mas_config.get("spec") or compose.mas_config
    agency_agents = (spec.get("agency") or {}).get("agents") or []
    from mas.runtime.registry import get_registry

    registry = get_registry()
    resolved = compose.resolved_infra or ResolvedInfra()
    local_ids = list(materialized.materialized.instances)
    comms = _session_comm(materialized, registry, run_turn=run_turn, local_ids=local_ids, session_id=session_id)
    peer_names = []
    endpoints = {
        agency_row_id(p): str(p["endpoint"]) for p in agency_agents if isinstance(p, dict) and p.get("endpoint")
    }
    for peer in agency_agents:
        if not isinstance(peer, dict):
            continue
        name = agency_row_id(peer)
        if not name:
            raise ValueError("spec.agency.agents entries require id")
        peer_names.append(name)
    peer_routes = direct_peer_routes(registry, resolved, peer_names, endpoints)

    chained = {name for routes in comms.chain_routes.values() for name in routes}
    delegated_names = {
        str(target)
        for node in ((spec.get("workflow") or {}).get("nodes") or [])
        if isinstance(node, dict)
        for target in [*(node.get("delegates_to") or []), *(node.get("peers") or [])]
        if str(target).strip()
    }
    # Every agent can reach the in-process agents and the peers it names; a chain route replaces the
    # local one for an agent on the chain.
    discovered = (
        discover_peer_agents(registry, peer_routes)
        if (spec.get("agency") or {}).get("discover_peers") is True
        else None
    )
    base_routes = build_agent_comm_routes(
        local_agent_ids=local_ids,
        local_handler=comms.local,
        peer_routes=peer_routes,
        delegated_names=delegated_names - chained,
        discovered=discovered,
        fallback=send_fallback_params(resolved),
    )

    def routes_for(agent_id: str) -> dict[str, AgentCommRoute]:
        return {**base_routes, **(comms.chain_routes.get(agent_id) or {})}

    newly_wired: list[str] = []
    for agent in compose.bind.agents:
        agent_id = agent.agent_id
        instance = materialized.materialized.instances.get(agent_id)
        if agent_id in wired:
            if instance is not None:
                engine = getattr(getattr(instance, "driver", None), "engine", None)
                leaf = engine
                delegation = getattr(leaf, "delegation", None)
                if hasattr(delegation, "set_routes"):
                    delegation.set_routes(routes_for(agent_id))
                manifest = (
                    getattr(leaf, "manifest", None) or load_agent_manifest_from_bind(compose.bind, agent_id) or {}
                )
                manifest_path = agent_manifest_path(compose.bind, agent_id)
                from mas.ctl.executor.subagent_spawner import wire_subagent_spawning

                wire_subagent_spawning(
                    engine,
                    materialized=materialized.materialized,
                    manifest=manifest,
                    manifest_dir=manifest_path.parent if manifest_path else materialized.mas_base_dir,
                    parent_agent_id=agent_id,
                    session_id=session_id,
                    working_memory_registry=working_memory_registry,
                    display=display,
                    verbose=verbose,
                    flavour_spec=compose.bind.flavour_spec,
                    parent_spec=compose.mas_config,
                    entry_id=entry_id,
                )
            continue
        if instance is None:
            continue
        agent_manifest = load_agent_manifest_from_bind(compose.bind, agent_id) or {}
        manifest_path = agent_manifest_path(compose.bind, agent_id)
        manifest_dir = manifest_path.parent if manifest_path else materialized.mas_base_dir
        enriched = enrich_entry_agent_for_delegation(
            agent_manifest,
            compose.mas_config,
            manifest_dir=manifest_dir,
            mas_base_dir=materialized.mas_base_dir,
            agent_id=agent_id,
        )
        from mas.ctl.executor.subagent_spawner import wire_subagent_spawning

        wire_subagent_spawning(
            getattr(getattr(instance, "driver", None), "engine", None),
            materialized=materialized.materialized,
            manifest=enriched,
            manifest_dir=manifest_dir,
            parent_agent_id=agent_id,
            session_id=session_id,
            working_memory_registry=working_memory_registry,
            display=display,
            verbose=verbose,
            flavour_spec=compose.bind.flavour_spec,
            parent_spec=compose.mas_config,
            entry_id=entry_id,
        )
        _bind_receive(
            materialized, agent_id, enriched, session_id, comm=comms.comm_for(agent_id), routes=routes_for(agent_id)
        )
        peers = reachable_peers(enriched, agent_id=agent_id)
        if not peers and not has_standalone_send_api(enriched):
            continue
        wire_entry_engine_delegation(
            getattr(getattr(instance, "driver", None), "engine", None),
            enriched,
            manifest_dir,
            comm=comms.comm_for(agent_id),
            entry_agent_id=agent_id,
            mas_config=compose.mas_config,
            mas_base_dir=materialized.mas_base_dir,
            routes=routes_for(agent_id),
            peers=peers,
            answers=materialized.stack_handles.answer,
        )

        def wire_context(
            child: Any,
            _agent_id: str = agent_id,
            _enriched: dict[str, Any] = enriched,
            _dir: Any = manifest_dir,
            _peers: list[str] = peers,
        ) -> None:
            """Give another context of this agent what the first has: delegation, peers, subagents."""
            child_engine = getattr(getattr(child, "driver", None), "engine", None)
            wire_entry_engine_delegation(
                child_engine,
                _enriched,
                _dir,
                comm=comms.comm_for(_agent_id),
                entry_agent_id=_agent_id,
                mas_config=compose.mas_config,
                mas_base_dir=materialized.mas_base_dir,
                routes=routes_for(_agent_id),
                peers=_peers,
                answers=materialized.stack_handles.answer,
            )
            wire_subagent_spawning(
                child_engine,
                materialized=materialized.materialized,
                manifest=_enriched,
                manifest_dir=_dir,
                parent_agent_id=_agent_id,
                session_id=session_id,
                working_memory_registry=working_memory_registry,
                display=display,
                verbose=verbose,
                flavour_spec=compose.bind.flavour_spec,
                parent_spec=compose.mas_config,
                entry_id=entry_id,
            )

        materialized.stack_handles.contexts.wiring(agent_id, wire_context)
        wired.add(agent_id)
        newly_wired.append(agent_id)
    return newly_wired


def make_workflow_send(
    materialized: Any,
    *,
    display: Any,
    verbose: int,
    from_agent: str = "",
    session_id: str = "",
    working_memory_registry: WorkingMemoryRegistry | None = None,
    trace: bool = False,
    trace_timestamps: bool = False,
    trace_engine: bool = False,
    trace_summary: bool = False,
    trace_color: bool = False,
    handles: ChainHandles | None = None,
) -> RunTurnFn:
    """Run one agent turn inside a multi-agent workflow (sequential or delegation).

    With the session's ``handles``, what the agent says to the sender of the message that started the turn (``reply``,
    a user of a channel at ``user:<sender>``) is collected while the turn runs and goes back in front of its answer;
    a turn that waits for a human is listed in ``handles.held``, so the operator's answer reaches its agent.

    The returned coroutine function holds mutable routing state and is **not reentrant**; use one per
    workflow run.

    ``session_id`` (empty means mint a fresh one — the caller has none yet)
    is captured once here and reused for every ``send()`` call this closure
    ever makes: this is what puts session_id "on the wire" for delegation —
    each delegate's own ``SessionController`` is constructed with this same
    value, so a delegate's first-ever task still belongs to the entry
    agent's session rather than starting a new one.
    """
    state = {
        "prev_agent": from_agent,
        "correlation_id": 0,
        "call_seq": 0,
        "session_id": session_id or str(uuid.uuid4()),
        "controllers": {},
        "working_memory_registry": working_memory_registry or WorkingMemoryRegistry(),
    }

    async def send(
        agent_id: str,
        prompt: str,
        delegate_correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> str:
        bus = getattr(materialized, "bus", None)
        prev_agent = state["prev_agent"]
        parent_call_id = caller_call_id
        state["call_seq"] += 1
        arrived = inbound_send()  # the message that brought this turn: its id names the turn, a resend gets the same
        turn_id = (arrived.id if arrived is not None else "") or caller_call_id or f"{agent_id}-seq{state['call_seq']}"
        if bus is not None and prev_agent and prev_agent != agent_id:
            from mas.runtime.schema.egress import InvokeEngineIo

            state["correlation_id"] += 1
            await bus.asend(
                from_agent=prev_agent,
                to_agent=agent_id,
                intent=InvokeEngineIo(correlation_id=state["correlation_id"], op="TRANSPORT_MSG"),
            )
        base = materialized.instances.get(agent_id)
        if base is None:
            raise KeyError(f"agent {agent_id!r} not materialized (have: {list(materialized.instances)})")
        # one instance per context id: the contexts of an agent run side by side, a context one turn at a time
        instance = handles.contexts.instance(agent_id, context_id, base) if handles is not None else base
        if hasattr(instance.driver, "agent_id"):
            instance.driver.agent_id = agent_id
        memory_key = context_id or state["session_id"]
        sub_display = display
        # A turn another agent asked for (a delegation, or a request that arrived over a chain, which
        # carries the caller's call id) is not the user's: show it under the agent's label, not "You:".
        if from_agent and (agent_id != from_agent or parent_call_id):
            import sys

            from mas.ctl.ui.stdout import StdoutConversationDisplay

            base = display if isinstance(display, StdoutConversationDisplay) else None
            sub_display = StdoutConversationDisplay(
                out=getattr(base, "_out", sys.stdout),
                err=getattr(base, "_err", sys.stderr),
                agent_label=agent_id,
                verbose=verbose,
                show_labels=True,
                user_prompt_echoed=True,
                trace=getattr(base, "_trace", False),
            )
        caller_agent_id = from_agent if parent_call_id and from_agent and from_agent != agent_id else ""
        controllers: dict[Any, Any] = state["controllers"]
        # an agent that cannot be rebuilt keeps one controller for all its contexts
        slot = (agent_id, context_id) if instance is not base or handles is None else agent_id
        controller = controllers.get(slot)
        if controller is None:
            controller = SessionController(
                instance=instance,
                display=sub_display,
                verbose=verbose,
                agent_id=agent_id,
                config=ConversationConfig(single_turn=True),
                session_id=state["session_id"],
                working_memory_key=memory_key,
                context_id=context_id,
                working_memory_registry=state["working_memory_registry"],
                caller_agent_id=caller_agent_id,
                trace=trace,
                trace_timestamps=trace_timestamps,
                trace_engine=trace_engine,
                trace_summary=trace_summary,
                trace_color=trace_color,
                inbox=handles is not None,
            )
            controllers[slot] = controller
        else:
            controller.caller_agent_id = caller_agent_id
            controller.working_memory_key = memory_key
            controller.context_id = context_id
            controller.display = sub_display
        # What the link received is what the turn starts from: sender, intent and id come from the item the
        # inbox host bound, never from the text.
        item = inbound_send()
        who = item.sender if item is not None else ""
        told: list[str] = []
        # only a caller that waits for the answer (a ``task``) gets it with the answer; otherwise the run's mailbox
        waits = handles is not None and bool(who) and item is not None and item.intent == "task"
        listening = handles.mailbox.listen(f"user:{who}", told.append) if waits else nullcontext()
        with listening:
            try:
                result = await controller.arun_turn(
                    prompt,
                    turn_id=turn_id,
                    parent_call_id=parent_call_id,
                    upstream_correlation_id=delegate_correlation_id or None,
                    sender=item.sender if item is not None else "",
                    intent=item.intent if item is not None else "",
                    message_id=item.id if item is not None else "",
                )
            except Exception:
                if handles is not None:
                    handles.count_delegation(False)
                raise
        if controller.obs_recorder is not None:
            from mas.ctl.session.controller import close_observability

            close_observability(controller)
        state["prev_agent"] = agent_id
        if result.awaiting_hitl:
            if handles is not None:  # the operator's answer carries it on in the agent's inbox
                handles.held[agent_id] = (controller, handles.host_of(agent_id), result)
        elif turn_failed(result):
            if handles is not None:
                handles.count_delegation(False)
            raise RuntimeError(turn_failure_message(result, agent_id))
        elif handles is not None:
            handles.count_delegation(True)

        text = "\n\n".join([*told, result.text]) if told else result.text
        return Paused(text) if result.awaiting_hitl else text

    return send
