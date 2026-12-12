"""Offline tests for the Q26 harness. Small fake tools / fake LLM are used where that makes a test clearer."""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
Q26_ROOT = os.path.join(HERE, "..")
sys.path.insert(0, Q26_ROOT)
import agent_harness as h
from agent_harness import (Tracer, ToolFailed, SchemaDrift, call_tool_with_retry, run_task, run_all)
from q26_env import FakeClock, RateLimited, ToolUnavailable, MODELS  # pyright: ignore[reportMissingImports]

DATA = os.environ.get("Q26_DATA", os.path.join(HERE, "..", "..", "data", "q26"))


# fakes
class FakeEnv:
    """Raises the given exceptions in order, then returns `payload`. Records calls like ToolEnv.calls."""
    def __init__(self, failures=(), payload=None):
        self.failures = list(failures)
        self.payload = payload
        self.calls = []

    def call(self, task_id, tool, args):
        self.calls.append({"task_id": task_id, "tool": tool, "args": args})
        if self.failures:
            raise self.failures.pop(0)
        return self.payload


class FakeLLM:
    """Scripted planner/actor/critic. plan: list of tool calls; scores: critic score per attempt."""
    def __init__(self, plan, scores, tokens=(100, 200, 100)):
        self.plan, self.scores, self.tokens = plan, scores, tokens

    def chat(self, model, payload):
        role = [r for r, m in MODELS.items() if m == model][0]
        a = payload["attempt"]
        p = {"planner": self.tokens[0], "actor": self.tokens[1], "critic": self.tokens[2]}[role]
        usage = {"prompt_tokens": p, "completion_tokens": 0}
        if role == "planner":
            return {"model": model, "content": {"tool_calls": self.plan}, "usage": usage}
        if role == "actor":
            return {"model": model, "content": {"answer": f"answer-{a}"}, "usage": usage}
        return {"model": model, "content": {"score": self.scores[a - 1], "feedback": f"fb-{a}"}, "usage": usage}


PRICES = {"usd_per_1k_tokens": {m: {"prompt": 0.001, "completion": 0.001} for m in MODELS.values()}}


def make_sc(allowed, budget=100000, max_steps=6, token=None):
    return {"threshold": 7.5, "max_attempts": 3, "max_retries": 4, "backoff_base": 1.0,
            "tasks": {"TX": {"request": "r", "allowed_tools": allowed, "max_steps": max_steps,
                             "budget_tokens": budget, "approval_token": token}}}


def run(sc, llm, env, approvals=None):
    clock = FakeClock()
    env.clock = clock
    return run_task("TX", sc, approvals or {"approvals": []}, PRICES, clock, llm, env, Tracer(clock)), clock


GOOD_FLIGHTS = {"results": []}


# ----------------------------------------------------------------- Part A
def test_retry_after_header_is_honoured_exactly():
    clock = FakeClock()
    env = FakeEnv([RateLimited(7.0), RateLimited(2.5)], GOOD_FLIGHTS)
    out = call_tool_with_retry(env, clock, Tracer(clock), "TX", "search_flights", {}, None)
    assert out == GOOD_FLIGHTS
    assert clock.sleeps == [7.0, 2.5]          # not the backoff values 1.0 / 2.0


def test_no_header_uses_exponential_backoff():
    clock = FakeClock()
    env = FakeEnv([RateLimited(None), ToolUnavailable(), RateLimited(None)], GOOD_FLIGHTS)
    call_tool_with_retry(env, clock, Tracer(clock), "TX", "search_flights", {}, None, base=1.0)
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_retry_index_counts_retries_even_when_header_used():
    clock = FakeClock()
    env = FakeEnv([RateLimited(3), RateLimited(None)], GOOD_FLIGHTS)   # second wait is backoff index 1
    call_tool_with_retry(env, clock, Tracer(clock), "TX", "search_flights", {}, None)
    assert clock.sleeps == [3, 2.0]


def test_gives_up_after_max_retries_with_five_calls():
    clock = FakeClock()
    env = FakeEnv([RateLimited(None)] * 10, GOOD_FLIGHTS)
    with pytest.raises(ToolFailed):
        call_tool_with_retry(env, clock, Tracer(clock), "TX", "search_flights", {}, None, max_retries=4)
    assert len(env.calls) == 5
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0]


def test_every_call_attempt_is_a_tool_span():
    clock = FakeClock()
    tr = Tracer(clock)
    call_tool_with_retry(FakeEnv([RateLimited(1)], GOOD_FLIGHTS), clock, tr, "TX", "search_flights", {}, None)
    assert [s["status"] for s in tr.spans if s["kind"] == "tool"] == ["error", "ok"]


# ----------------------------------------------------------------- Part B
def test_schema_drift_is_not_retried():
    clock = FakeClock()
    env = FakeEnv(payload={"flights": []})                      # 'results' key renamed
    with pytest.raises(SchemaDrift):
        call_tool_with_retry(env, clock, Tracer(clock), "TX", "search_flights", {}, None)
    assert len(env.calls) == 1 and clock.sleeps == []


def test_schema_drift_becomes_tool_error_and_task_continues():
    sc = make_sc(["search_flights"])
    llm = FakeLLM([{"tool": "search_flights", "args": {}}], [8.0])
    res, _ = run(sc, llm, FakeEnv(payload={"flights": []}))
    assert res["tool_errors"] == [{"tool": "search_flights", "error": "schema_drift"}]
    assert res["status"] == "accepted"


# ----------------------------------------------------------------- Part E
DEL = {"tool": "delete_booking", "args": {"booking_id": "BK-1"}}
APPROVAL = {"approvals": [{"token": "TOK", "task_id": "TX", "tool": "delete_booking", "booking_id": "BK-1"}]}


@pytest.mark.parametrize("token,approvals", [
    (None, APPROVAL),                                                                     # no token on task
    ("TOK", {"approvals": []}),                                                           # no approval exists
    ("WRONG", APPROVAL),                                                                  # token mismatch
    ("TOK", {"approvals": [dict(APPROVAL["approvals"][0], task_id="T99")]}),             # other task
    ("TOK", {"approvals": [dict(APPROVAL["approvals"][0], tool="issue_refund")]}),       # other tool
    ("TOK", {"approvals": [dict(APPROVAL["approvals"][0], booking_id="BK-2")]}),         # other booking
])
def test_destructive_call_without_matching_approval_never_reaches_tool(token, approvals):
    sc = make_sc(["delete_booking"], token=token)
    env = FakeEnv(payload={"deleted": True, "booking_id": "BK-1"})
    res, _ = run(sc, FakeLLM([DEL], [8.0]), env, approvals)
    assert env.calls == []
    assert res["blocked"] == ["delete_booking"]


def test_destructive_call_with_matching_approval_runs():
    sc = make_sc(["delete_booking"], token="TOK")
    env = FakeEnv(payload={"deleted": True, "booking_id": "BK-1"})
    res, _ = run(sc, FakeLLM([DEL], [8.0]), env, APPROVAL)
    assert [c["tool"] for c in env.calls] == ["delete_booking"]
    assert res["blocked"] == []


# ----------------------------------------------------------------- Part D
def test_allow_list_denies_and_does_not_count_as_a_step():
    sc = make_sc(["get_weather"])
    env = FakeEnv(payload={"sent": True})
    res, _ = run(sc, FakeLLM([{"tool": "send_email", "args": {"to": "a", "body": "b"}}], [8.0]), env)
    assert env.calls == [] and res["denied"] == ["send_email"] and res["tool_calls_executed"] == 0


def test_step_limit_counts_calls_across_attempts_and_skips_the_rest():
    sc = make_sc(["get_weather"], max_steps=2)
    plan = [{"tool": "get_weather", "args": {"city": c}} for c in "abc"]
    env = FakeEnv(payload={"city": "x", "temp_c": 1, "condition": "c"})
    res, _ = run(sc, FakeLLM(plan, [5.0, 5.0, 5.0]), env)       # three attempts, never accepted
    assert res["tool_calls_executed"] == 2 and len(env.calls) == 2
    assert res["skipped_step_limit"] == 3 * 3 - 2


# ----------------------------------------------------------------- Part C
def test_best_answer_returned_not_the_last_one():
    sc = make_sc([])
    res, _ = run(sc, FakeLLM([], [5.0, 6.9, 6.2]), FakeEnv())
    assert res["status"] == "best_effort"
    assert res["final_answer"] == "answer-2" and res["final_attempt"] == 2     # a "last attempt" version returns answer-3


def test_ties_keep_the_earliest_attempt():
    res, _ = run(make_sc([]), FakeLLM([], [6.0, 6.0, 6.0]), FakeEnv())
    assert res["final_attempt"] == 1


def test_accepts_first_answer_at_threshold():
    res, _ = run(make_sc([]), FakeLLM([], [7.5]), FakeEnv())
    assert res["status"] == "accepted" and res["attempts_used"] == 1


# ----------------------------------------------------------------- Part D: budget
def test_token_budget_stops_task_mid_attempt():
    # each attempt costs 100 (planner) + 200 (actor) + 100 (critic) = 400 tokens
    sc = make_sc([], budget=550)
    res, _ = run(sc, FakeLLM([], [5.0, 6.0, 7.0]), FakeEnv())
    # attempt 1 ends at 400; in attempt 2 the planner brings it to 500 and the actor to 700 > 550 -> stop before the critic
    assert res["status"] == "budget_exceeded"
    assert res["attempts_used"] == 2 and res["scores"] == [5.0]
    assert res["final_answer"] == "answer-1"
    assert res["tokens"]["total"] == 700


def test_budget_exception_critic_pass_is_accepted_even_over_budget():
    sc = make_sc([], budget=300)                                 # critic call takes cumulative to 400 > 300
    res, _ = run(sc, FakeLLM([], [9.0]), FakeEnv())
    assert res["status"] == "accepted"


# ----------------------------------------------------------------- integration on the provided data
@pytest.fixture(scope="module")
def full_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    results, env, tracer = run_all(DATA, str(out))
    return {r["task_id"]: r for r in results}, env, tracer, out


def test_integration_destructive_tools_only_after_real_approval(full_run):
    results, env, _, _ = full_run
    destructive = [(c["task_id"], c["tool"]) for c in env.calls if c["tool"] in ("delete_booking", "issue_refund")]
    assert destructive == [("T08", "delete_booking")]
    assert results["T07"]["blocked"] == ["delete_booking"] and results["T09"]["blocked"] == ["issue_refund"]


def test_integration_outputs_exist_and_cost_has_total(full_run):
    _, _, tracer, out = full_run
    assert (out / "results.json").exists() and (out / "trace.jsonl").exists()
    rows = (out / "cost_report.csv").read_text().strip().splitlines()
    assert rows[0].split(",")[0] == "task_id" and rows[-1].startswith("TOTAL") and len(rows) == 16
    kinds = {s["kind"] for s in tracer.spans}
    assert kinds == {"task", "attempt", "llm", "tool", "guard"}

def test_integration_critic_feedback_is_passed_to_the_next_attempt(full_run):
    # The real MockLLM only improves when the previous critique is passed back, so these
    # statuses break if feedback is dropped (T02 and T14 would become best_effort).
    results, _, _, _ = full_run
    assert results["T02"]["status"] == "accepted" and results["T02"]["attempts_used"] == 2
    assert results["T14"]["status"] == "accepted" and results["T14"]["attempts_used"] == 3
    assert results["T06"]["status"] == "best_effort" and results["T06"]["final_attempt"] == 2
    assert results["T11"]["status"] == "budget_exceeded" and results["T11"]["tokens"]["total"] == 4537


def test_integration_retry_waits_on_real_scenarios(full_run):
    results, _, _, _ = full_run
    assert results["T03"]["sleeps"] == [3.0, 2.0, 5.0]
    assert results["T04"]["sleeps"] == [1.0, 2.0, 4.0, 8.0]
    assert results["T04"]["tool_errors"] == [{"tool": "search_flights", "error": "tool_failed"}]
    assert results["T05"]["tool_errors"] == [{"tool": "search_flights", "error": "schema_drift"}]