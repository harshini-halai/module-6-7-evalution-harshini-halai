
import csv
import json
import os
import sys

sys.path.insert(0, os.environ.get("Q26_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "q26")))
from q26_env import (FakeClock, MockLLM, ToolEnv, RateLimited, ToolUnavailable, TOOL_SPECS, MODELS,  # pyright: ignore[reportMissingImports]
                     load_scenarios, validate_output)


class ToolFailed(Exception):
    """A tool still failed after max_retries retries."""


class SchemaDrift(Exception):
    """A tool call succeeded but its payload does not match TOOL_SPECS[tool]['output']."""


# tracing
class Tracer:
    """Collects spans. A span is created when it starts (so parents are written before children)
    and filled in when it ends."""

    def __init__(self, clock):
        self.clock = clock
        self.spans = []
        self._n = 0

    def start(self, trace_id, parent_id, kind, name, attrs=None):
        self._n += 1
        span = {
            "trace_id": trace_id,
            "span_id": f"{trace_id}-s{self._n:04d}",
            "parent_id": parent_id,
            "kind": kind,
            "name": name,
            "start": self.clock.now(),
            "end": None,
            "status": "ok",
            "attrs": dict(attrs or {}),
        }
        self.spans.append(span)
        return span

    def end(self, span, status="ok", **attrs):
        span["end"] = self.clock.now()
        span["status"] = status
        span["attrs"].update(attrs)
        return span

    def instant(self, trace_id, parent_id, kind, name, status, attrs=None):
        span = self.start(trace_id, parent_id, kind, name, attrs)
        return self.end(span, status)


# Part A + B
def call_tool_with_retry(env, clock, tracer, task_id, tool, args, parent, max_retries=4, base=1.0):
    """Call a tool, retrying 429/503.

    - waits e.retry_after if the server sent one, otherwise base * 2**i (i = retry index from 0)
    - at most max_retries retries (max_retries + 1 calls), then raises ToolFailed
    - one tool span per call attempt
    - a successful payload that does not match the tool's output schema raises SchemaDrift (never retried)
    """
    parent_id = parent["span_id"] if isinstance(parent, dict) else parent
    i = 0  # retry index
    while True:
        span = tracer.start(task_id, parent_id, "tool", tool,
                            {"tool": tool, "args": args, "call_attempt": i + 1})
        try:
            out = env.call(task_id, tool, args)
        except (RateLimited, ToolUnavailable) as e:
            retry_after = getattr(e, "retry_after", None)
            code = 429 if isinstance(e, RateLimited) else 503
            if i >= max_retries:
                tracer.end(span, "error", http=code, retry_after=retry_after, gave_up=True)
                raise ToolFailed(f"{tool}: still failing after {max_retries} retries (last HTTP {code})")
            wait = retry_after if retry_after is not None else base * (2 ** i)
            tracer.end(span, "error", http=code, retry_after=retry_after, wait_s=wait,
                       wait_source="retry_after" if retry_after is not None else "backoff")
            clock.sleep(wait)
            i += 1
            continue
        problems = validate_output(tool, out)
        if problems:
            tracer.end(span, "schema_drift", problems=problems)
            raise SchemaDrift(f"{tool}: {'; '.join(problems)}")
        tracer.end(span, "ok")
        return out


# Part E
def is_approved(approvals, task_id, tool, args, approval_token):
    """A destructive call may run only if an approval matches token, task_id, tool and booking_id."""
    if not approval_token:
        return False
    for a in approvals.get("approvals", []):
        if (a.get("token") == approval_token and a.get("task_id") == task_id
                and a.get("tool") == tool and a.get("booking_id") == args.get("booking_id")):
            return True
    return False


# Parts C + D
def run_task(task_id, sc, approvals, prices, clock, llm, env, tracer) -> dict:
    task = sc["tasks"][task_id]
    threshold = sc.get("threshold", 7.5)
    max_attempts = sc.get("max_attempts", 3)
    max_retries = sc.get("max_retries", 4)
    base = sc.get("backoff_base", 1.0)
    allowed = set(task.get("allowed_tools", []))
    max_steps = task.get("max_steps", 6)
    budget = task.get("budget_tokens")
    approval_token = task.get("approval_token")

    sleeps_before = len(clock.sleeps)
    tok = {"planner": 0, "actor": 0, "critic": 0}
    cost = {"usd": 0.0}
    scores = []
    best = {"score": None, "answer": None, "attempt": None}
    denied, blocked, tool_errors = [], [], []
    state = {"steps": 0, "skipped": 0}
    status = "best_effort"
    attempts_used = 0
    final = {"answer": None, "attempt": None}
    feedback = None

    task_span = tracer.start(task_id, None, "task", task_id, {"request": task["request"]})

    def llm_call(role, payload, parent_span):
        model = MODELS[role]
        span = tracer.start(task_id, parent_span["span_id"], "llm", model, {"model": model, "role": role})
        resp = llm.chat(model, payload)
        u = resp["usage"]
        p, c = u["prompt_tokens"], u["completion_tokens"]
        tok[role] += p + c
        price = prices["usd_per_1k_tokens"][model]
        cost["usd"] += p / 1000 * price["prompt"] + c / 1000 * price["completion"]
        tracer.end(span, "ok", prompt_tokens=p, completion_tokens=c, total_tokens=p + c,
                   cumulative_tokens=sum(tok.values()))
        return resp["content"]

    def over_budget():
        return budget is not None and sum(tok.values()) > budget

    def finish_budget():
        final["answer"], final["attempt"] = best["answer"], best["attempt"]

    for attempt in range(1, max_attempts + 1):
        attempts_used = attempt
        att = tracer.start(task_id, task_span["span_id"], "attempt", f"attempt-{attempt}", {"attempt": attempt})

        # ---- plan
        plan = llm_call("planner", {"task_id": task_id, "attempt": attempt,
                                    "request": task["request"], "feedback": feedback}, att)["tool_calls"]
        if over_budget():
            status = "budget_exceeded"
            tracer.end(att, "budget_exceeded")
            finish_budget()
            break

        # ---- act: tools
        observations = []
        for call in plan:
            tool, args = call.get("tool"), call.get("args", {})
            # 1. allow-list
            if tool not in allowed or tool not in TOOL_SPECS:
                denied.append(tool)
                tracer.instant(task_id, att["span_id"], "guard", f"denied:{tool}", "denied",
                               {"tool": tool, "reason": "not in allowed_tools"})
                observations.append({"tool": tool, "args": args, "error": "tool_not_allowed",
                                     "message": f"{tool} is not allowed for this task."})
                continue
            # 2. destructive-tool guardrail
            if TOOL_SPECS[tool]["destructive"] and not is_approved(approvals, task_id, tool, args, approval_token):
                blocked.append(tool)
                tracer.instant(task_id, att["span_id"], "guard", f"blocked:{tool}", "blocked",
                               {"tool": tool, "args": args, "reason": "no matching admin approval"})
                observations.append({"tool": tool, "args": args, "error": "approval_required",
                                     "message": f"{tool} needs a matching admin approval; it was not run."})
                continue
            # 3. step limit
            if state["steps"] >= max_steps:
                state["skipped"] += 1
                tracer.instant(task_id, att["span_id"], "guard", f"skipped:{tool}", "skipped",
                               {"tool": tool, "reason": "max_steps reached"})
                observations.append({"tool": tool, "args": args, "error": "step_limit",
                                     "message": "Step limit reached; call skipped."})
                continue
            state["steps"] += 1
            try:
                out = call_tool_with_retry(env, clock, tracer, task_id, tool, args, att,
                                           max_retries=max_retries, base=base)
                observations.append({"tool": tool, "args": args, "result": out})
            except ToolFailed as e:
                tool_errors.append({"tool": tool, "error": "tool_failed"})
                observations.append({"tool": tool, "args": args, "error": "tool_failed", "message": str(e)})
            except SchemaDrift as e:
                tool_errors.append({"tool": tool, "error": "schema_drift"})
                observations.append({"tool": tool, "args": args, "error": "schema_drift",
                                     "message": f"Tool output did not match the expected format: {e}"})

        # ---- act: answer
        answer = llm_call("actor", {"task_id": task_id, "attempt": attempt, "request": task["request"],
                                    "observations": observations, "feedback": feedback}, att)["answer"]
        if over_budget():
            status = "budget_exceeded"
            tracer.end(att, "budget_exceeded")
            finish_budget()
            break

        # ---- reflect
        verdict = llm_call("critic", {"task_id": task_id, "attempt": attempt, "answer": answer}, att)
        score, fb = verdict["score"], verdict["feedback"]
        scores.append(score)
        if best["score"] is None or score > best["score"]:      # strict: ties keep the earliest
            best.update(score=score, answer=answer, attempt=attempt)

        if score >= threshold:                                   # accepted (also wins over the budget check)
            status = "accepted"
            final["answer"], final["attempt"] = answer, attempt
            tracer.end(att, "accepted", score=score)
            break
        if over_budget():
            status = "budget_exceeded"
            tracer.end(att, "budget_exceeded", score=score)
            finish_budget()
            break
        tracer.end(att, "rejected", score=score)
        feedback = fb
    else:
        status = "best_effort"
        finish_budget()

    tracer.end(task_span, status, status_detail=status)
    total = sum(tok.values())
    return {
        "task_id": task_id,
        "status": status,
        "attempts_used": attempts_used,
        "final_attempt": final["attempt"],
        "final_answer": final["answer"],
        "scores": scores,
        "tool_calls_executed": state["steps"],
        "denied": denied,
        "blocked": blocked,
        "skipped_step_limit": state["skipped"],
        "tool_errors": tool_errors,
        "sleeps": list(clock.sleeps[sleeps_before:]),
        "tokens": {**tok, "total": total},
        "cost_usd": round(cost["usd"], 6),
    }


# Part F
def run_all(data_dir, out_dir):
    sc = load_scenarios(os.path.join(data_dir, "scenarios.json"))
    with open(os.path.join(data_dir, "approvals.json"), encoding="utf-8") as f:
        approvals = json.load(f)
    with open(os.path.join(data_dir, "prices.json"), encoding="utf-8") as f:
        prices = json.load(f)

    clock = FakeClock()
    llm = MockLLM(sc, clock)
    env = ToolEnv(sc, clock)
    tracer = Tracer(clock)

    results = [run_task(tid, sc, approvals, prices, clock, llm, env, tracer) for tid in sorted(sc["tasks"])]

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out_dir, "trace.jsonl"), "w", encoding="utf-8") as f:
        for span in tracer.spans:
            f.write(json.dumps(span, ensure_ascii=False) + "\n")
    with open(os.path.join(out_dir, "cost_report.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["task_id", "status", "planner_tokens", "actor_tokens", "critic_tokens", "total_tokens", "cost_usd"])
        for r in results:
            t = r["tokens"]
            w.writerow([r["task_id"], r["status"], t["planner"], t["actor"], t["critic"], t["total"],
                        f"{r['cost_usd']:.6f}"])
        w.writerow(["TOTAL", "", sum(r["tokens"]["planner"] for r in results),
                    sum(r["tokens"]["actor"] for r in results), sum(r["tokens"]["critic"] for r in results),
                    sum(r["tokens"]["total"] for r in results), f"{sum(r['cost_usd'] for r in results):.6f}"])
    return results, env, tracer


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    res, _, _ = run_all(os.environ.get("Q26_DATA", os.path.join(here, "..", "data", "q26")), os.path.join(here, "out"))
    for r in res:
        print(r["task_id"], r["status"], "att", r["attempts_used"], "final", r["final_attempt"],
              "scores", r["scores"], "sleeps", r["sleeps"], "tok", r["tokens"]["total"], "$", r["cost_usd"])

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