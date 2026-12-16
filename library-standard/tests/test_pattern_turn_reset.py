"""A pattern that keeps phase keys restarts from its first phase without touching a parent's keys."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.plan_execute import PlanExecutePlugin
from mas.library.standard.plugins.design_patterns.tree_of_thoughts import TreeOfThoughtsPlugin
from mas.runtime.kernel.state import QProduct


def test_plan_execute_restarts_from_the_plan_phase_and_keeps_foreign_keys() -> None:
    q = QProduct(dp_data={"phase": "SYNTH", "plan": [1], "executed_idx": 3, "failures": 2, "state_machine_child": "x"})
    PlanExecutePlugin().reset_turn(q)
    # Kills: a stale phase from the previous child (the second plan_execute child skipped planning), or a reset
    # that replaced the whole dict and wiped the parent state machine's keys.
    assert q.dp_data["phase"] != "SYNTH"
    assert q.dp_data["plan"] == [] and q.dp_data["executed_idx"] == 0 and q.dp_data["failures"] == 0
    assert q.dp_data["state_machine_child"] == "x"


def test_tree_of_thoughts_restarts_from_the_generate_phase_and_keeps_foreign_keys() -> None:
    q = QProduct(dp_data={"tot_phase": "FINALIZE", "tot_pass": 4, "best_score": 0.9, "state_machine_child": "x"})
    TreeOfThoughtsPlugin().reset_turn(q)
    assert q.dp_data["tot_phase"] == "GENERATE"
    assert q.dp_data["tot_pass"] == 0 and q.dp_data["best_score"] == 0.0
    assert q.dp_data["state_machine_child"] == "x"


def test_plan_execute_plans_again_for_a_steer_from_idle() -> None:
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.kernel.state import DpState
    from mas.runtime.schema.ingress import OperatorSteerReceived

    q = QProduct(dp=DpState.IDLE, dp_data={"phase": "SYNTH", "plan": [1], "executed_idx": 1})
    event = OperatorSteerReceived(steer_id="s1", context_text="go via Lyon")
    # Kills: a steer from idle that resumes the synthesis phase of the turn before, so it answers without planning.
    PlanExecutePlugin().on_steer(q, event, config=KernelConfig(pattern_plugin_id="plan_execute", agent_id="a"))
    assert q.dp_data["phase"] != "SYNTH" and q.dp_data["plan"] == []
