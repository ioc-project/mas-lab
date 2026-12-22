"""``mas-ctl validate`` reports a tie between two explicit routes of a name, for models, tools and agents."""

from __future__ import annotations

from typing import Any

from mas.ctl.validate import validate_data


def _agent(**spec: Any) -> dict[str, Any]:
    return {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "desk"}, "spec": {"description": "d", **spec}}


def _errors(doc: dict[str, Any], kind: str) -> list[str]:
    return [
        i.message for i in validate_data(doc, kind=kind, strict=True, resolve_refs=False).issues if i.level == "error"
    ]


def test_a_model_named_through_two_protocols_is_a_tie() -> None:
    doc = _agent(
        models=[{"id": "a", "model": "gpt-4o", "kind": "openai"}, {"id": "b", "model": "gpt-4o", "kind": "azure"}]
    )

    assert any(
        "model 'gpt-4o' is claimed by two llm_provider plugins (openai and azure)" in m for m in _errors(doc, "agent")
    )


def test_the_same_model_through_one_protocol_is_not() -> None:
    doc = _agent(
        models=[{"id": "a", "model": "gpt-4o", "kind": "openai"}, {"id": "b", "model": "gpt-4o", "kind": "openai"}]
    )

    assert not [m for m in _errors(doc, "agent") if "claimed" in m]


def _infra(**spec: Any) -> dict[str, Any]:
    return {"apiVersion": "infra/v1", "kind": "ToolServerRegistry", "metadata": {"name": "tools"}, "spec": spec}


def test_a_tool_listed_by_two_servers_is_a_tie() -> None:
    doc = _infra(
        tool_servers=[
            {"id": "one", "protocol": "mcp", "url": "http://a", "tools": ["grep"]},
            {"id": "two", "protocol": "mcp", "url": "http://b", "tools": ["grep"]},
        ]
    )

    assert any(
        "tool 'grep' is claimed explicitly by both 'one' and 'two'" in m for m in _errors(doc, "ToolServerRegistry")
    )


def test_star_claims_are_left_to_the_run() -> None:
    doc = _infra(
        tool_servers=[
            {"id": "one", "protocol": "mcp", "url": "http://a", "tools": "*"},
            {"id": "two", "protocol": "mcp", "url": "http://b", "tools": "*"},
        ]
    )

    assert not [m for m in _errors(doc, "ToolServerRegistry") if "claimed" in m]


def _application(**rows: dict[str, Any]) -> dict[str, Any]:
    return {"apiVersion": "infra/v1", "kind": "Application", "metadata": {"name": "peers"}, "spec": {"endpoints": rows}}


def test_two_links_to_one_agent_at_one_priority_are_a_tie() -> None:
    doc = _application(
        ops={"protocol": "a2a", "url": "http://a", "links": ["ops-mcp"]},
        **{"ops-mcp": {"protocol": "mcp", "url": "http://b", "priority": 100}},
    )

    assert any("agent 'ops' has two routes" in m for m in _errors(doc, "Application"))


def test_links_ranked_by_the_order_listed_are_not() -> None:
    doc = _application(
        ops={"protocol": "a2a", "url": "http://a", "links": ["ops-mcp"]},
        **{"ops-mcp": {"protocol": "mcp", "url": "http://b"}},
    )

    assert not [m for m in _errors(doc, "Application") if "routes" in m]


def _leaf(tmp_path: Any, name: str, models: str) -> None:
    (tmp_path / f"{name}.yaml").write_text(
        "apiVersion: infra/v1\nkind: LLMProxy\nmetadata: {name: %s}\nspec:\n  protocol: openai\n"
        "  proxy: {api_base: 'https://%s.example/v1', api_key: {secret: k}}\n  models:\n%s" % (name, name, models),
        encoding="utf-8",
    )


def _bundle(*names: str) -> dict[str, Any]:
    return {
        "apiVersion": "infra/v1",
        "kind": "InfraBundle",
        "metadata": {"name": "stack"},
        "spec": {"includes": [f"{n}.yaml" for n in names]},
    }


def _bundle_errors(doc: dict[str, Any], tmp_path: Any) -> list[str]:
    result = validate_data(doc, kind="infra", strict=True, resolve_refs=False, base_dir=tmp_path)
    return [i.message for i in result.issues if i.level == "error"]


def test_two_llm_proxies_serving_one_model_name_are_a_tie(tmp_path: Any) -> None:
    _leaf(tmp_path, "east", "    served:\n      - {model: gemma4, alias: worker}\n")
    _leaf(tmp_path, "west", "    allowed: [gpt-4o, worker]\n")

    assert any("worker" in m and "claimed" in m for m in _bundle_errors(_bundle("east", "west"), tmp_path))


def test_llm_proxies_with_different_names_and_a_star_are_not(tmp_path: Any) -> None:
    _leaf(tmp_path, "east", "    served:\n      - {model: gemma4, alias: worker}\n")
    _leaf(tmp_path, "west", "    allowed: ['*']\n")

    assert not [m for m in _bundle_errors(_bundle("east", "west"), tmp_path) if "claimed" in m]


def test_a_registered_checker_reports_its_ties_with_the_others() -> None:
    from mas.ctl.validate import routes
    from mas.runtime.contracts.provider_directory import Listing

    def checker(spec: dict[str, Any], ctx: routes.TieContext) -> list[Listing]:
        return [Listing("p", "llm", ("x",), claim="explicit"), Listing("q", "llm", ("x",), claim="explicit")]

    routes.register_tie_checker(["probe-kind"], checker)
    try:
        assert routes.check_route_conflicts({"spec": {}}, "probe-kind")
        assert not routes.check_route_conflicts({"spec": {}}, "other-kind")
    finally:
        routes.TIE_CHECKERS.pop("probe-kind")


def _pipeline_doc(*steps: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "infra/v1",
        "kind": "InfraBundle",
        "metadata": {"name": "b"},
        "spec": {"pipeline": list(steps)},
    }


def test_a_shared_breaker_under_the_fallback_is_refused_before_a_run() -> None:
    fallback = {"layer": "fallback", "per": "all", "for": ["llm"]}
    under = {"layer": "circuit_breaker", "per": "all", "for": ["llm"], "priority": 60}

    assert any("must sit above 'fallback'" in m for m in _errors(_pipeline_doc(fallback, under), "InfraBundle"))
    assert not [
        m for m in _errors(_pipeline_doc(fallback, {**under, "priority": 95}), "InfraBundle") if "fallback" in m
    ]
    default = {"layer": "circuit_breaker", "per": "all", "for": ["llm"]}
    assert not [m for m in _errors(_pipeline_doc(fallback, default), "InfraBundle") if "fallback" in m]
