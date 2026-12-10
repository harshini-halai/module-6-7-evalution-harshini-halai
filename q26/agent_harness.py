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