"""Q26 starter - copy this into your repo as q26/agent_harness.py and fill it in.
The function names, the result fields and the three output files are FIXED: reviewers run checks against them.
Read the assignment's Q26 section for the exact rules (retry waits, step counting, budget check, approvals)."""
import os, sys
sys.path.insert(0, os.environ.get("Q26_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "q26")))
from q26_env import (FakeClock, MockLLM, ToolEnv, RateLimited, ToolUnavailable, TOOL_SPECS, MODELS,
                     load_scenarios, validate_output)


class ToolFailed(Exception): ...
class SchemaDrift(Exception): ...


def call_tool_with_retry(env, clock, tracer, task_id, tool, args, parent, max_retries=4, base=1.0):
    """Part A + B."""
    raise NotImplementedError


def run_task(task_id, sc, approvals, prices, clock, llm, env, tracer) -> dict:
    """Parts C, D, E. Must return a dict with at least these keys:
    task_id, status ('accepted' | 'best_effort' | 'budget_exceeded'), attempts_used, final_attempt, final_answer,
    scores (list), tool_calls_executed, denied (list of tool names), blocked (list), skipped_step_limit (int),
    tool_errors (list of {'tool', 'error': 'tool_failed' | 'schema_drift'}), sleeps (list of seconds),
    tokens ({'planner','actor','critic','total'}), cost_usd (float)."""
    raise NotImplementedError


def run_all(data_dir, out_dir):
    """Run every task in sorted task_id order on ONE shared FakeClock, MockLLM and ToolEnv, then write
    out/results.json, out/trace.jsonl and out/cost_report.csv (Part F)."""
    raise NotImplementedError


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    run_all(os.environ.get("Q26_DATA", os.path.join(here, "..", "data", "q26")), os.path.join(here, "out"))
