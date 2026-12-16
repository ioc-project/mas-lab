#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""experiment.yaml schema: canonical keys pass, removed keys fail, deprecated keys warn.

Note: ``mas:`` is intentionally NOT included among the removed-key cases below.
It is a soft-deprecated alias of ``application:`` for one more release (see
``docs/schemas/lab/experiment.schema.yaml``'s ``mas:`` def — ``deprecated: true``
but not schema-rejected — and ``lab.deprecations.NOTICES["experiment.mas"]``).
Its warn-but-validate behavior is covered by
``test_deprecations.py::test_legacy_mas_key_warns``.
"""

from __future__ import annotations

import pytest
import yaml
from mas.ctl.validate.deprecations import collect_experiment_deprecations
from mas.ctl.validate.schemas import load_schema
from mas.lab.manifests.validator import ManifestValidationError, validate_manifest


def _canonical() -> dict:
    return yaml.safe_load(
        """
experiment:
  name: canonical
  application:
    app: trip-planner
    configs_dir: ./overlays
  scenarios:
    - id: baseline
  dataset:
    name: queries
  run:
    n_runs: 1
  item:
    post:
      - name: gather-item
        type: gather_level
  post:
    - name: gather-experiment
      type: gather_level
"""
    )


def test_canonical_experiment_validates_without_deprecations() -> None:
    warnings = validate_manifest(
        _canonical(),
        source="experiment.yaml",
        kind="experiment",
        strict=True,
        resolve_refs=False,
    )
    assert warnings == []


@pytest.mark.parametrize(
    "removed_key,payload",
    [
        ("pipeline_bind", "run"),
        ("pipeline", []),
        ("plots", {}),
        ("flavours", []),
        ("output_dir", "./out"),
    ],
)
def test_removed_experiment_keys_fail_schema(removed_key: str, payload) -> None:
    data = _canonical()
    data["experiment"][removed_key] = payload
    with pytest.raises(ManifestValidationError, match=removed_key) as exc:
        validate_manifest(
            data,
            source="experiment.yaml",
            kind="experiment",
            strict=True,
            resolve_refs=False,
        )
    joined = " ".join(exc.value.violations)
    assert "not a valid property" in joined or "removed" in joined


def test_deprecated_applications_and_test_warn_but_validate() -> None:
    data = _canonical()
    exp = data["experiment"]
    exp["applications"] = [exp.pop("application")]
    exp["test"] = exp.pop("item")
    warnings = validate_manifest(
        data,
        source="experiment.yaml",
        kind="experiment",
        strict=True,
        resolve_refs=False,
    )
    joined = " ".join(warnings)
    assert "applications" in joined
    assert "test" in joined


def test_application_as_pipeline_level_is_spotted() -> None:
    data = _canonical()
    data["experiment"]["application"] = {"post": [{"name": "gather-experiment", "type": "gather_level"}]}
    schema = load_schema("experiment")
    warnings = collect_experiment_deprecations(data, schema)
    assert any("pipeline level" in msg for msg in warnings)


def test_environment_block_validates() -> None:
    data = _canonical()
    data["experiment"]["environment"] = {
        "clock": {"kind": "virtual"},
        "triggers": [
            {
                "id": "revoke-after-2",
                "when": {"on": "tool_result", "tool": "pay_fare", "occurrence": 2},
                "do": [{"type": "http_call", "config": {"fixture": "issuer", "path": "/admin/revoke"}}],
            }
        ],
        "fixtures": [
            {
                "name": "issuer",
                "kind": "process",
                "command": ["python3", "fixtures/issuer.py"],
                "port": "auto",
            }
        ],
    }
    warnings = validate_manifest(
        data,
        source="experiment.yaml",
        kind="experiment",
        strict=True,
        resolve_refs=False,
    )
    assert warnings == []


def test_session_checkpoints_and_resume_from_validate() -> None:
    data = _canonical()
    data["experiment"]["session_checkpoints"] = [
        {
            "id": "after-pay-2",
            "when": {"on": "tool_result", "tool": "pay_fare", "occurrence": 2},
        }
    ]
    data["experiment"]["scenarios"] = [
        {
            "id": "producer",
            "overlays": {"logic": [], "control": [], "infra": []},
            "produce_checkpoints": ["after-pay-2"],
        },
        {
            "id": "fork",
            "overlays": {"logic": [], "control": [], "infra": []},
            "depends_on": ["producer"],
            "resume_from": "after-pay-2",
        },
    ]
    warnings = validate_manifest(
        data,
        source="experiment.yaml",
        kind="experiment",
        strict=True,
        resolve_refs=False,
    )
    assert warnings == []


def test_non_loopback_http_call_rejected_unless_allowlisted() -> None:
    from mas.lab.benchmark.environment.limits import assert_url_allowed

    with pytest.raises(ValueError, match="loopback"):
        assert_url_allowed("http://example.com/x")
    assert_url_allowed("http://evil.test/x", allow_network=("evil.test",))


def test_unknown_environment_variable_fails() -> None:
    from mas.lab.benchmark.environment.variables import Variables

    with pytest.raises(ValueError, match="unknown environment variable"):
        Variables().interpolate("${nope}")


def test_dataset_path_without_name_validates() -> None:
    data = _canonical()
    data["experiment"]["dataset"] = {"path": "./datasets/queries.yaml"}
    warnings = validate_manifest(
        data,
        source="experiment.yaml",
        kind="experiment",
        strict=True,
        resolve_refs=False,
    )
    assert warnings == []


def test_former_and_canonical_dataset_items_validate() -> None:
    former = {
        "apiVersion": "lab/v1",
        "kind": "Dataset",
        "metadata": {"name": "sre-triage-incidents"},
        "spec": {
            "app": "sre-triage@^v2",
            "items": [
                {
                    "id": "routing-policy-rollback",
                    "prompt": "Triage the edge-gateway regression.",
                    "expectations": {
                        "correct_action": {
                            "service": "edge-gateway",
                            "action": "rollback",
                        }
                    },
                }
            ],
        },
    }
    modern = {
        "apiVersion": "lab/v1",
        "kind": "Dataset",
        "metadata": {"name": "sre-triage-incidents"},
        "spec": {
            "app": "sre-triage@^v2",
            "items": [
                {
                    "id": "routing-policy-rollback",
                    "inputs": {"user": "Triage the edge-gateway regression."},
                    "expectations": {
                        "details": {
                            "correct_action": {
                                "service": "edge-gateway",
                                "action": "rollback",
                            }
                        }
                    },
                }
            ],
        },
    }
    validate_manifest(former, source="former.yaml", kind="dataset", strict=True, resolve_refs=False)
    warnings = validate_manifest(modern, source="modern.yaml", kind="dataset", strict=True, resolve_refs=False)
    assert warnings == []


def test_schedule_max_attempts_validates() -> None:
    data = _canonical()
    data["experiment"]["schedule"] = {"max_attempts": 3, "retry_backoff_s": 2.0}
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings


def test_retry_block_validates() -> None:
    data = _canonical()
    data["experiment"]["retry"] = {"plugin": "native", "params": {"max_attempts": 3, "backoff_s": 2.0}}
    data["experiment"]["analyzer"] = {"plugin": "native"}
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings == []


def test_executor_refuses_max_attempts() -> None:
    data = _canonical()
    data["experiment"]["executor"] = {"plugin": "native", "max_attempts": 3}
    with pytest.raises(ManifestValidationError):
        validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)


def test_schedule_plugin_validates() -> None:
    data = _canonical()
    data["experiment"]["schedule"] = {"plugin": "coverage", "params": {}}
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings == []


def test_legacy_schedule_ordering_still_validates() -> None:
    data = _canonical()
    data["experiment"]["schedule"] = {"ordering": "depth"}
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings
    assert all("deprecated" in msg.lower() for msg in warnings)


def test_execution_max_attempts_zero_fails_schema() -> None:
    data = _canonical()
    data["experiment"]["execution"] = {"max_attempts": 0}
    with pytest.raises(ManifestValidationError, match="minimum of 1"):
        validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)


def test_one_factor_design_validates_on_canonical_and_legacy_execution() -> None:
    design = {
        "plugin": "one_factor",
        "params": {
            "pin_scenarios": ["baseline"],
            "vary": {"axis": "item", "values": ["item-1"]},
        },
    }
    canonical = _canonical()
    canonical["experiment"]["design"] = design
    assert (
        validate_manifest(canonical, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False) == []
    )
    legacy = _canonical()
    legacy["experiment"]["execution"] = {"design": design}
    warnings = validate_manifest(legacy, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert any("experiment.execution" in msg for msg in warnings)


def test_legacy_design_mode_still_validates() -> None:
    data = _canonical()
    data["experiment"]["design"] = {
        "mode": "one_factor",
        "pin_scenarios": ["baseline"],
        "vary": {"axis": "item", "values": ["item-1"]},
    }
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings
    assert all("deprecated" in msg.lower() for msg in warnings)


def test_one_factor_vary_rejects_unknown_axis() -> None:
    data = _canonical()
    data["experiment"]["design"] = {
        "mode": "one_factor",
        "vary": {"axis": "overlay", "values": ["x"]},
    }
    with pytest.raises(ManifestValidationError, match="overlay"):
        validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)


def test_dead_pin_key_fails_schema() -> None:
    data = _canonical()
    data["experiment"]["design"] = {"plugin": "cartesian", "pin": {"scenarios": ["baseline"]}}
    with pytest.raises(ManifestValidationError, match="pin"):
        validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)


def test_design_plugin_params_validate() -> None:
    data = _canonical()
    data["experiment"]["design"] = {"plugin": "cartesian", "max_executions": 10, "params": {}}
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings == []


def test_environment_fixture_env_and_timer_keys_validate() -> None:
    data = _canonical()
    data["experiment"]["environment"] = {
        "fixtures": [
            {
                "name": "issuer",
                "command": ["python3", "fixtures/issuer.py"],
                "env": {"MODE": "strict"},
                "passthrough": ["ISSUER_TOKEN"],
                "health": {"path": "health"},
            }
        ],
        "triggers": [{"id": "a", "when": {"on": "tool_call"}, "do": []}],
        "timers": [{"id": "b", "after": "a", "delay": "5s", "do": []}],
    }
    warnings = validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
    assert warnings == []


def test_experiment_seed_validates_and_must_be_an_integer() -> None:
    data = _canonical()
    data["experiment"]["seed"] = 7
    assert validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False) == []
    data["experiment"]["seed"] = "seven"
    with pytest.raises(ManifestValidationError):
        validate_manifest(data, source="experiment.yaml", kind="experiment", strict=True, resolve_refs=False)
