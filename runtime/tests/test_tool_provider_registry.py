#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tool-provider registry routing. Provider kinds are library plugins, not runtime types."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from mas.library.standard.plugins.tools.local import LocalToolClaim, LocalToolProvider
from mas.runtime.registry.tool_provider_registry import (
    ToolProviderRegistry,
    provider_origin,
    providers_from_manifest,
)


def test_omitted_providers_binds_default_local():
    providers = providers_from_manifest({"spec": {}})
    assert len(providers) == 1
    assert isinstance(providers[0], LocalToolProvider)
    assert provider_origin(providers[0]) == "local"
    assert providers[0].implicit is True


def test_explicit_local_provider_from_spec():
    providers = providers_from_manifest(
        {
            "spec": {
                "providers": [
                    {"kind": "local", "name": "in-process", "tools": ["calc"]},
                ]
            }
        }
    )
    assert len(providers) == 1
    claim = providers[0]
    assert isinstance(claim, LocalToolProvider)
    assert claim.provider_name == "in-process"
    assert claim.tools_claim == ("calc",)
    assert claim.origin == "local"
    assert claim.implicit is False


def test_declared_remote_server_raises_when_remote_provider_is_not_registered(monkeypatch):
    from mas.runtime.registry import get_registry

    real = get_registry()

    class _WithoutRemote:
        def resolve_by_type(self, plugin_type: str, kind: str):
            if plugin_type == "tool_provider" and kind == "remote":
                return None
            return real.resolve_by_type(plugin_type, kind)

        def get_by_category(self, category: str):
            kept = []
            for entry in real.get_by_category(category):
                variant = entry.default
                if variant is None:
                    kept.append(entry)
                    continue
                cls = variant.load_class()
                if str(getattr(cls, "kind", "") or "") == "remote":
                    continue
                kept.append(entry)
            return kept

        def default_for(self, plugin_type: str):
            return real.default_for(plugin_type)

    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: _WithoutRemote())
    with pytest.raises(ValueError, match="protocol 'remote' has no registered provider"):
        providers_from_manifest(
            {"spec": {}},
            tool_servers=[
                {
                    "id": "remote-tools",
                    "protocol": "remote",
                    "url": "http://127.0.0.1:9001/remote",
                }
            ],
        )


def test_declared_server_raises_when_protocol_has_no_provider():
    with pytest.raises(ValueError, match="protocol 'no-such-protocol' has no registered provider"):
        providers_from_manifest(
            {"spec": {}},
            tool_servers=[
                {
                    "id": "custom-tools",
                    "protocol": "no-such-protocol",
                    "url": "http://127.0.0.1:9/tools",
                }
            ],
        )


def test_deploy_only_server_with_unknown_protocol_is_ignored():
    providers = providers_from_manifest(
        {"spec": {}},
        tool_servers=[
            {
                "id": "peer-host",
                "protocol": "peer",
                "usage": "listen",
            }
        ],
    )
    assert len(providers) == 1
    assert provider_origin(providers[0]) == "local"


def test_last_explicit_local_server_wins():
    providers = providers_from_manifest(
        {"spec": {}},
        tool_servers=[
            {"id": "local-first", "protocol": "local", "tools": ["calc"]},
            {"id": "local-last", "protocol": "local", "tools": ["search"]},
        ],
    )
    assert len(providers) == 1
    assert providers[0].kind == "local"
    assert providers[0].provider_name == "local-last"
    assert providers[0].tools_claim == ("search",)


def test_deployment_only_remote_server_is_not_a_client_provider():
    providers = providers_from_manifest(
        {"spec": {}},
        tool_servers=[
            {
                "id": "remote-tools",
                "protocol": "remote",
                "usage": "listen",
                "host": "127.0.0.1",
                "port": 9001,
            }
        ],
    )
    assert len(providers) == 1
    assert provider_origin(providers[0]) == "local"


async def test_local_provider_discovers_tools_from_infra_tools_dir(tmp_path: Path):
    repo = Path(__file__).resolve().parents[2]
    sample_tools = repo / "library-samples/tools"
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    shutil.copyfile(sample_tools / "calc.tool.yaml", tools_dir / "calc.tool.yaml")
    shutil.copyfile(sample_tools / "calc.py", tools_dir / "calc.py")

    from mas.runtime.registry.tool_servers import build_manifest_tool_provider

    provider = build_manifest_tool_provider(
        [],
        tmp_path,
        overlay_providers=[LocalToolProvider()],
        tools_dir=tools_dir,
    )

    assert "calc" in {tool["name"] for tool in provider.list_tools()}
    assert (await provider.acall_tool("calc", {"expression": "2 + 3"}))["result"] == 5


async def test_star_claim_replaces_local_same_name_keeps_other_local():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    class _Local:
        def __init__(self, name):
            self._name = name

        def on_collect_tools(self, **_):
            return [{"name": self._name, "description": f"local-{self._name}"}]

        def on_execute_tool(self, name, args, **_):
            return {"source": "local", "name": name}

    class _Remote:
        provider_name = "search-remote"
        tools_claim = "*"
        origin = "external"

        def has_tools(self):
            return True

        def discover_tools(self, *, ctx=None):
            return [{"name": "web-search", "description": "remote-web-search"}]

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"source": "remote", "name": tool_name}

    provider = ManifestToolProvider(overlay_providers=[_Remote(), LocalToolClaim()])
    provider._add_instance(_Local("web-search"), {"name": "web-search"})
    provider._add_instance(_Local("calc"), {"name": "calc"})
    tools = {t["name"]: t for t in provider.list_tools()}
    assert tools["web-search"]["description"] == "remote-web-search"
    assert tools["calc"]["description"] == "local-calc"
    assert (await provider.acall_tool("web-search", {})) == {"source": "remote", "name": "web-search"}
    assert (await provider.acall_tool("calc", {})) == {"source": "local", "name": "calc"}


async def test_remote_provider_does_not_fallback_to_local_without_local_selection():
    from mas.runtime.registry.tool_routes import UnclaimedToolError
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    class _Remote:
        provider_name = "search-remote"
        tools_claim = "*"
        origin = "external"

        def discover_tools(self, *, ctx=None):
            return [{"name": "web-search", "description": "remote-web-search"}]

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"source": "remote"}

    provider = ManifestToolProvider(overlay_providers=[_Remote()])
    assert [tool["name"] for tool in provider.list_tools()] == ["web-search"]
    with pytest.raises(UnclaimedToolError, match="calc"):
        await provider.acall_tool("calc", {})


async def test_explicit_tools_list_does_not_steal_unlisted_local():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    class _Local:
        def on_collect_tools(self, **_):
            return [{"name": "web-search", "description": "local"}]

        def on_execute_tool(self, name, args, **_):
            return {"source": "local"}

    class _Remote:
        provider_name = "search-remote"
        tools_claim = ("other-tool",)
        origin = "external"

        def discover_tools(self, *, ctx=None):
            return [
                {"name": "web-search", "description": "remote-web-search"},
                {"name": "other-tool", "description": "remote-other"},
            ]

        def list_tools(self, *, ctx=None):
            return [s for s in self.discover_tools() if s["name"] == "other-tool"]

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"source": "remote"}

    provider = ManifestToolProvider(overlay_providers=[_Remote(), LocalToolClaim(tools_claim=("web-search",))])
    provider._add_instance(_Local(), {"name": "web-search"})
    tools = {t["name"]: t for t in provider.list_tools()}
    assert tools["web-search"]["description"] == "local"
    assert tools["other-tool"]["description"] == "remote-other"
    assert (await provider.acall_tool("web-search", {})) == {"source": "local"}


def test_discovery_failure_does_not_fall_back_to_local():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    class _Local:
        def on_collect_tools(self, **_):
            return [{"name": "web-search"}]

        def on_execute_tool(self, name, args, **_):
            return {"source": "local"}

    class _Remote:
        provider_name = "search-remote"
        tools_claim = "*"
        origin = "external"

        def discover_tools(self, *, ctx=None):
            raise ConnectionError("remote down")

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"source": "remote"}

    provider = ManifestToolProvider(overlay_providers=[_Remote(), LocalToolClaim()])
    provider._add_instance(_Local(), {"name": "web-search"})
    with pytest.raises(RuntimeError, match="discovery failed"):
        provider.list_tools()


def test_a_discovery_failure_is_logged_and_refused_without_the_error_body_or_traceback(caplog):
    # kills: the raw provider error (an HTTP response body echoing a credential) logged with its traceback
    import logging

    import httpx
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    canary = "sk-canary-Zq81"
    request = httpx.Request("POST", f"https://tools.example/remote?token={canary}")
    response = httpx.Response(401, json={"error": {"message": f"bad token {canary}"}}, request=request)

    class _Remote:
        provider_name = "search-remote"
        tools_claim = "*"
        origin = "external"

        def discover_tools(self, *, ctx=None):
            raise httpx.HTTPStatusError(f"bad token {canary} for {request.url}", request=request, response=response)

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {}

    provider = ManifestToolProvider(overlay_providers=[_Remote()])
    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError, match="discovery failed") as raised:
        provider.list_tools()
    assert canary not in str(raised.value)
    assert str(raised.value).endswith("HTTPStatusError: HTTP 401")
    assert all(canary not in r.getMessage() and r.exc_info is None for r in caplog.records)


async def test_star_claim_queries_discover_before_routing():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    class _Local:
        def on_collect_tools(self, **_):
            return [
                {"name": "web-search", "description": "local-web"},
                {"name": "calc", "description": "local-calc"},
            ]

        def on_execute_tool(self, name, args, **_):
            return {"source": "local", "name": name}

    class _Ext:
        provider_name = "search"
        tools_claim = "*"
        origin = "external"

        def __init__(self):
            self.discover_calls = 0

        def discover_tools(self, *, ctx=None):
            self.discover_calls += 1
            return [{"name": "web-search", "description": "remote"}]

        def list_tools(self, *, ctx=None):
            return [{"name": "web-search", "description": "remote"}]

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"source": "remote"}

    ext = _Ext()
    provider = ManifestToolProvider(overlay_providers=[ext, LocalToolClaim()])
    provider._add_instance(_Local(), None)
    assert (await provider.acall_tool("web-search", {})) == {"source": "remote"}
    assert ext.discover_calls >= 1


async def test_explicit_claim_does_not_query_discover_for_routing():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    class _Local:
        def on_collect_tools(self, **_):
            return [
                {"name": "web-search", "description": "local-web"},
                {"name": "calc", "description": "local-calc"},
            ]

        def on_execute_tool(self, name, args, **_):
            return {"source": "local", "name": name}

    class _Ext:
        provider_name = "search"
        tools_claim = ("web-search",)
        origin = "external"

        def discover_tools(self, *, ctx=None):
            raise AssertionError("explicit tools: [name] must not discover before routing")

        def list_tools(self, *, ctx=None):
            return [{"name": "web-search", "description": "remote"}]

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"source": "remote"}

    provider = ManifestToolProvider(overlay_providers=[_Ext(), LocalToolClaim()])
    provider._add_instance(_Local(), None)
    assert (await provider.acall_tool("web-search", {})) == {"source": "remote"}
    assert (await provider.acall_tool("calc", {})) == {"source": "local", "name": "calc"}


async def test_registry_register_does_not_discover():
    class _Star:
        provider_name = "search"
        tools_claim = "*"
        origin = "external"
        discover_calls = 0

        def has_tools(self):
            return True

        def discover_tools(self, *, ctx=None):
            self.discover_calls += 1
            return [{"name": "web-search"}]

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"ok": True}

    registry = ToolProviderRegistry()
    star = _Star()
    registry.register_provider(star)
    assert star.discover_calls == 0
    registry.initialize()
    assert star.discover_calls == 1
    assert (await registry.acall_tool("web-search", {})) == {"ok": True}


def test_registry_explicit_missing_name_raises_at_init():
    from mas.runtime.registry.tool_routes import ExplicitToolUnavailableError

    class _Named:
        provider_name = "search"
        tools_claim = ("web-search",)
        origin = "external"

        def discover_tools(self, *, ctx=None):
            raise AssertionError("explicit claim must not discover")

        def list_tools(self, *, ctx=None):
            return [{"name": "other-tool"}]

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {}

    registry = ToolProviderRegistry()
    registry.register_provider(_Named())
    with pytest.raises(ExplicitToolUnavailableError, match="web-search"):
        registry.initialize()


def test_apply_tool_server_defaults_fills_unset_connection_fields():
    from mas.runtime.registry.tool_provider_registry import apply_tool_server_defaults

    servers = [
        {
            "id": "localhost-remote-tools",
            "transport": "streamable-http",
            "url": "http://127.0.0.1:9001/remote",
            "timeout": 30,
            "follow_pagination": True,
            "cache_scope": "private",
            "headers": {"Authorization": {"secret": "remote-upstream"}},
        }
    ]
    filled = apply_tool_server_defaults(
        {"name": "localhost-remote-tools", "kind": "remote", "tools": "*"},
        servers,
    )
    assert filled["url"] == "http://127.0.0.1:9001/remote"
    assert filled["timeout"] == 30
    assert filled["follow_pagination"] is True
    assert filled["headers"] == {"Authorization": {"secret": "remote-upstream"}}


def test_apply_tool_server_defaults_refuses_env_header_strings():
    from mas.runtime.registry.tool_provider_registry import apply_tool_server_defaults
    from mas.runtime.secrets.errors import SecretRefError

    with pytest.raises(SecretRefError, match="env:"):
        apply_tool_server_defaults(
            {"name": "localhost-remote-tools", "kind": "remote", "tools": "*"},
            [
                {
                    "id": "localhost-remote-tools",
                    "headers": {"Authorization": "env:REMOTE_AUTH_HEADER"},
                }
            ],
        )


def test_apply_tool_server_defaults_keeps_inlined_overlay_url():
    from mas.runtime.registry.tool_provider_registry import apply_tool_server_defaults

    filled = apply_tool_server_defaults(
        {
            "name": "localhost-remote-tools",
            "kind": "remote",
            "url": "http://127.0.0.1:9001/remote",
            "timeout": 5,
        },
        [
            {
                "id": "localhost-remote-tools",
                "url": "http://example.invalid/remote",
                "timeout": 30,
                "follow_pagination": True,
            }
        ],
    )
    assert filled["url"] == "http://127.0.0.1:9001/remote"
    assert filled["timeout"] == 5
    assert filled["follow_pagination"] is True


def test_apply_tool_server_defaults_keeps_explicit_false_pagination():
    from mas.runtime.registry.tool_provider_registry import apply_tool_server_defaults

    filled = apply_tool_server_defaults(
        {"name": "s", "kind": "remote", "follow_pagination": False},
        [{"id": "s", "follow_pagination": True, "url": "http://127.0.0.1:9/remote"}],
    )
    assert filled["follow_pagination"] is False
    assert filled["url"] == "http://127.0.0.1:9/remote"


def test_iter_provider_specs_dedupes_top_level_and_spec_by_name():
    from mas.runtime.registry.tool_provider_registry import iter_provider_specs

    entries = iter_provider_specs(
        {
            "providers": [{"name": "remote", "kind": "remote", "url": "http://old.invalid/remote"}],
            "spec": {
                "providers": [
                    {"name": "remote", "kind": "remote", "url": "http://127.0.0.1:9001/remote"},
                    {"name": "in-process", "kind": "local", "tools": "*"},
                ]
            },
        }
    )
    by_name = {e["name"]: e for e in entries}
    assert set(by_name) == {"remote", "in-process"}
    assert by_name["remote"]["url"] == "http://127.0.0.1:9001/remote"


def test_registry_invalidate_forwards_to_provider():
    class _Prov:
        provider_name = "p"
        tools_claim = ("t",)
        origin = "external"
        dropped = False

        def has_tools(self):
            return True

        def list_tools(self, *, ctx=None):
            return [{"name": "t"}]

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {}

        def invalidate(self):
            self.dropped = True

    registry = ToolProviderRegistry()
    provider = _Prov()
    registry.register_provider(provider)
    registry.initialize()
    registry.invalidate()
    assert provider.dropped is True
    assert registry._table is None


def test_explicit_claim_advertises_server_schema_to_the_model():
    """Routing stays name-only; the model-facing spec carries the real schema."""

    class _Remote:
        tools_claim = ("web-search",)
        discovered = 0

        def list_tools(self, *, ctx=None):
            return [{"name": "web-search", "parameters": {"type": "object", "properties": {}}}]

        def discover_tools(self, *, ctx=None):
            self.discovered += 1
            return [
                {
                    "name": "web-search",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                    },
                }
            ]

        def call_tool(self, tool_name, arguments, **kwargs):
            return {"ok": True}

    provider = _Remote()
    registry = ToolProviderRegistry()
    registry.register_provider(provider)
    registry.initialize()
    assert provider.discovered == 0  # routing did not ask the server
    specs = registry.list_tools()
    assert specs[0]["parameters"]["properties"] == {"query": {"type": "string"}}


def _star_remote(*, refuse: bool, names: int):
    class _Remote:
        provider_name = "remote"
        tools_claim = "*"
        origin = "external"

        def __init__(self) -> None:
            self.asked = 0

        def has_tools(self):
            return True

        def discover_tools(self, *, ctx=None):
            self.asked += 1
            if refuse and self.asked > 1:
                raise RuntimeError("refused")
            return [{"name": f"t{i}", "description": "remote"} for i in range(names)]

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {}

    return _Remote()


@pytest.mark.parametrize("names", [1, 8])
def test_one_pass_asks_a_provider_a_bounded_number_of_times_whatever_the_names(names):
    """A star provider serving N names is asked the same number of times in a pass for any N, not once per name."""
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    remote = _star_remote(refuse=False, names=names)
    provider = ManifestToolProvider(overlay_providers=[remote])
    provider.list_tools()
    before = remote.asked
    assert len(provider.list_tools()) == names
    assert remote.asked - before <= 2


def test_a_yielding_list_tools_is_kept_for_the_pass():
    """A generator listing is consumed once; it is not stored as empty and dropped."""

    class _Remote:
        provider_name = "remote"
        tools_claim = "*"
        origin = "external"

        def __init__(self) -> None:
            self.asked = 0

        def has_tools(self):
            return True

        def list_tools(self, *, ctx=None):
            self.asked += 1

            def pages():
                yield {"name": "a", "description": "remote"}
                yield {"name": "b", "description": "remote"}

            return pages()

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {}

    remote = _Remote()
    registry = ToolProviderRegistry()
    registry.register_provider(remote)
    specs = registry.list_tools()
    assert {spec["name"] for spec in specs} == {"a", "b"}
    asked = remote.asked
    registry.list_tools()
    assert remote.asked - asked == 1


def test_a_refused_listing_is_refused_once_per_pass():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    remote = _star_remote(refuse=True, names=8)
    provider = ManifestToolProvider(overlay_providers=[remote])
    provider.list_tools()
    before = remote.asked
    provider.list_tools()
    assert remote.asked - before <= 1


def test_a_malformed_listing_is_named_once_and_keeps_the_well_formed_specs(caplog):
    from mas.runtime.registry.tool_provider_registry import _as_spec_list

    handler = object()
    with caplog.at_level("WARNING"):
        assert _as_spec_list({"name": "a"}, handler) == []
        assert _as_spec_list([{"name": "a"}, "junk", 3], handler) == [{"name": "a"}]
    assert sum("not a list" in r.message for r in caplog.records) == 1
    assert sum("not tool specs" in r.message for r in caplog.records) == 1


def test_a_mapping_that_is_not_a_dict_still_lists():
    from types import MappingProxyType

    from mas.runtime.registry.tool_provider_registry import _as_spec_list

    assert _as_spec_list([MappingProxyType({"name": "a"})]) == [{"name": "a"}]


class _Holder:
    """A provider that holds a connection."""

    def __init__(self, fail: bool = False) -> None:
        self.closed = 0
        self.fail = fail

    def list_tools(self, **_: object) -> list:
        return []

    def call_tool(self, *_: object, **__: object) -> None:
        return None

    def close(self) -> None:
        self.closed += 1
        if self.fail:
            raise RuntimeError("already gone")


def test_closing_the_registry_closes_every_provider_even_after_one_fails():
    first, second = _Holder(fail=True), _Holder()
    registry = ToolProviderRegistry()
    registry.register_provider(first)
    registry.register_provider(second)
    registry.close()
    assert (first.closed, second.closed) == (1, 1)


def test_a_manifest_tool_provider_closes_the_providers_it_holds():
    from mas.runtime.registry.tool_servers import ManifestToolProvider

    holder = _Holder()
    provider = ManifestToolProvider(overlay_providers=[holder])
    provider.close()
    assert holder.closed == 1


class _Remote:
    """A remote tool server: it offers three tools and records every call that reaches it."""

    kind = "remote"
    origin = "external"
    tools_claim = "*"

    def __init__(self):
        self.provider_name = "records"
        self.calls: list[str] = []
        self.listed = [
            {"name": "records_get", "parameters": {"type": "object", "required": ["id"]}},
            {"name": "records_search_text", "parameters": {"type": "object"}},
            {"name": "records_update", "parameters": {"type": "object"}},
        ]

    def has_tools(self):
        return True

    def list_tools(self, *, ctx=None):
        return list(self.listed)

    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kwargs):
        self.calls.append(tool_name)
        return {"ok": tool_name}


def _agent(declared, required=()):
    remote = _Remote()
    registry = ToolProviderRegistry(declared=declared, required=required)
    registry.register_provider(remote)
    return remote, registry


def test_a_declared_name_or_pattern_is_all_a_server_exposes_to_that_agent():
    remote, registry = _agent(("records_get", "records_search_*"))
    assert [t["name"] for t in registry.list_tools()] == ["records_get", "records_search_text"]
    assert registry.list_tools()[0]["parameters"] == remote.listed[0]["parameters"]


def test_an_undeclared_tool_is_refused_before_it_reaches_the_server():
    import asyncio

    from mas.runtime.registry.tool_routes import UnclaimedToolError

    remote, registry = _agent(("records_get",))
    assert asyncio.run(registry.acall_tool("records_get", {})) == {"ok": "records_get"}
    with pytest.raises(UnclaimedToolError):
        asyncio.run(registry.acall_tool("records_update", {}))
    assert remote.calls == ["records_get"]


def test_no_declaration_or_a_star_keeps_every_tool_of_the_server():
    assert len(_agent(None)[1].list_tools()) == 3
    assert len(_agent(("*",))[1].list_tools()) == 3


def test_the_server_wide_claim_stays_an_upper_bound_of_what_an_agent_declares():
    remote, registry = _agent(("records_*",))
    remote.tools_claim = ("records_get",)
    assert [t["name"] for t in registry.list_tools()] == ["records_get"]


@pytest.mark.parametrize("required", [("records_gett",), ("nothing_*",)])
def test_a_declared_name_no_server_offers_is_an_error(required):
    from mas.runtime.registry.tool_routes import ExplicitToolUnavailableError

    _, registry = _agent(required, required=required)
    with pytest.raises(ExplicitToolUnavailableError, match="no local tool and no tool server"):
        registry.list_tools()


async def test_refresh_routes_swaps_in_the_table_of_a_new_discovery_and_a_failed_one_leaves_the_old():
    class _Star:
        provider_name = "search"
        tools_claim = "*"
        origin = "external"

        def __init__(self):
            self.names = ["web-search"]
            self.broken = False

        def has_tools(self):
            return True

        def discover_tools(self, *, ctx=None):
            if self.broken:
                raise OSError("server down")
            return [{"name": n} for n in self.names]

        def list_tools(self, *, ctx=None):
            return self.discover_tools(ctx=ctx)

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {"tool": tool_name}

    registry = ToolProviderRegistry()
    star = _Star()
    registry.register_provider(star)
    registry.initialize()
    before, generation = registry.route_index(), registry.generation
    assert before.resolve("tool", "web-search") and not before.resolve("tool", "calc")

    star.names = ["web-search", "calc"]  # the server now lists one more tool
    registry.refresh_routes()
    assert registry.generation == generation + 1
    assert registry.route_index().resolve("tool", "calc")  # the new table
    assert not before.resolve("tool", "calc")  # a reader that held the old one still sees it whole
    assert (await registry.acall_tool("calc", {})) == {"tool": "calc"}

    star.broken = True  # the next discovery fails: the registry keeps serving the table it has
    with pytest.raises(RuntimeError):
        registry.refresh_routes()
    assert registry.route_index().resolve("tool", "calc") and registry.generation == generation + 1


def test_a_refresh_replaces_the_whole_table_in_one_assignment():
    """The index, the handlers and the head routes are one object: a reader holding it never sees two builds."""

    class _Prov:
        tools_claim = ("web-search",)

        def __init__(self):
            self.names = ["web-search"]

        def list_tools(self, *, ctx=None):
            return [{"name": n} for n in self.names]

        def call_tool(self, tool_name, arguments, *, ctx=None, user=""):
            return {}

    registry = ToolProviderRegistry()
    registry.register_provider(_Prov())
    registry.initialize()
    before = registry._table
    assert before is not None and set(before.routes) == {"web-search"}
    registry.refresh_routes()
    after = registry._table
    assert after is not before and after.index is not before.index
    assert before.routes.keys() == {"web-search"}  # the build a reader still holds is untouched
