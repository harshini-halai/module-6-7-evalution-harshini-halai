import csv
import json
import os
import sys

sys.path.insert(0, os.environ.get("Q26_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "q26")))
from q26_env import (FakeClock, MockLLM, ToolEnv, RateLimited, ToolUnavailable, TOOL_SPECS, MODELS,
                     load_scenarios, validate_output)


class ToolFailed(Exception):
    """A tool still failed after max_retries retries."""


class SchemaDrift(Exception):
    """A tool call succeeded but its payload does not match TOOL_SPECS[tool]['output']."""


# --------------------------------------------------------------------------- tracing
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

# --------------------------------------------------------------------------- Part A + B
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

# --------------------------------------------------------------------------- Part E
def is_approved(approvals, task_id, tool, args, approval_token):
    """A destructive call may run only if an approval matches token, task_id, tool and booking_id."""
    if not approval_token:
        return False
    for a in approvals.get("approvals", []):
        if (a.get("token") == approval_token and a.get("task_id") == task_id
                and a.get("tool") == tool and a.get("booking_id") == args.get("booking_id")):
            return True
    return False


# --------------------------------------------------------------------------- Parts C + D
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