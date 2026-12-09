# No silent changes

MAS Lab never changes what the model sees, or what a tool receives, without saying so. A result is only worth quoting if you can tell what the model was given.

| Rule | Where it shows | Test |
| --- | --- | --- |
| A tool call cut off by the token limit is not run, and neither is any other call of that reply. The model call fails and says why (`on_truncation: ignore` keeps the old behaviour). | The error of the call | `test_a_tool_call_cut_at_max_tokens_is_not_run`, `test_when_the_last_of_several_tool_calls_is_cut_none_runs`, `test_the_cut_call_error_says_what_to_do_for_the_policy_in_force` |
| Dropped messages are counted. The token budget warns once, then again only when more is dropped. | Log | `test_trimming_context_warns_with_the_numbers_then_only_when_more_is_dropped` |
| The count is also recorded with the context event (`context_usage.trimmed`: dropped messages, budget, window, token scale), and is empty when nothing was dropped. | Trace | `test_the_trim_is_recorded_with_the_context_event_and_not_kept_when_nothing_drops` |
| A `max_messages` cap that evicts history warns once per agent session. | Log | `test_a_message_cap_that_drops_history_warns_once_per_agent_session` |
| The size estimate is corrected, per model, by the provider's own prompt token count of the last call (clamped to 0.25..4). | `context_usage.trimmed.token_scale` | `test_the_provider_token_count_corrects_the_estimate_per_model`, `test_the_budget_is_divided_by_the_models_token_scale` |
| The final answer of an agent is its last model reply. A turn that ends on an empty reply (for example cut at the token limit) ends with `finish_reason: error` and says so; the last tool output is never returned as the answer. | The reply to the caller or delegator | `runtime/tests/test_final_answer.py`, `library-standard/tests/test_react_final_answer.py` |

Tests named without a path are in `tests/tutorials/test_silent_changes.py`.

The fallback context window (a model the catalog does not list gets 128,000 tokens) is logged at INFO, so it shows with `-v`: it would otherwise be one line on every run of such a model. What is always loud is the moment it drops messages (the trim warning above). Set `context_window` on the model to remove the fallback.

## Adding a feature that edits context

1. Log a warning the first time it changes anything in a run.
2. Put the numbers in the context event, not only in the log.
3. Add a test that makes it fire and checks both.
