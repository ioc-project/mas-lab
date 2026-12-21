"""A pattern that keeps phase keys restarts from its first phase without touching a parent's keys."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.plan_execute import PlanExecutePlugin
from mas.library.standard.plugins.design_patterns.tree_of_thoughts import TreeOfThoughtsPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import RunLedger
from mas.runtime.machines.design_pattern.decision import Turn
from mas.runtime.schema.ingress import OperatorSteerReceived, UserInputReceived

_CONFIG = KernelConfig(pattern_plugin_id="plan_execute", agent_id="a")


def _started(plugin, data: dict) -> dict:
    return dict(plugin.start(Turn(data, RunLedger(), _CONFIG), UserInputReceived(text="go", user_turn_id="u1")))


def test_plan_execute_restarts_from_the_plan_phase_and_keeps_foreign_keys() -> None:
    data = _started(
        PlanExecutePlugin(),
        {"phase": "SYNTH", "plan": [1], "executed_idx": 3, "failures": 2, "state_machine_child": "x"},
    )
    # Kills: a stale phase from the previous child (the second plan_execute child skipped planning), or a reset
    # that replaced the whole dict and wiped the parent state machine's keys.
    assert data["phase"] != "SYNTH"
    assert data["plan"] == [] and data["executed_idx"] == 0 and data["failures"] == 0
    assert data["state_machine_child"] == "x"


def test_tree_of_thoughts_restarts_from_the_generate_phase_and_keeps_foreign_keys() -> None:
    data = _started(
        TreeOfThoughtsPlugin(), {"tot_phase": "FINALIZE", "tot_pass": 4, "best_score": 0.9, "state_machine_child": "x"}
    )
    assert data["tot_phase"] == "GENERATE"
    assert data["tot_pass"] == 0 and data["best_score"] == 0.0
    assert data["state_machine_child"] == "x"


def test_plan_execute_plans_again_for_a_steer_from_idle() -> None:
    data = {"phase": "SYNTH", "plan": [1], "executed_idx": 1}
    event = OperatorSteerReceived(steer_id="s1", context_text="go via Lyon")
    # Kills: a steer from idle that resumes the synthesis phase of the turn before, so it answers without planning.
    data = dict(PlanExecutePlugin().steer(Turn(data, RunLedger(), _CONFIG), event))
    assert data["phase"] != "SYNTH" and data["plan"] == []
