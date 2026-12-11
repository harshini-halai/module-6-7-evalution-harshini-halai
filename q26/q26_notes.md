# Q26 notes

## 1. AI & Resource Usage

- Used Claude (claude.ai) to help write `agent_harness.py`, `tests/test_harness.py`, the README and these notes. I uploaded the provided q26 files so the code used the real payload keys and exceptions.
- I ran the code and the tests myself and checked the outputs against the rules in the assignment (waits, step counting, budget exception, approvals).
- Resources: the assignment PDF and the docstrings in `q26_env.py`. No other internet sources.
- [EDIT: add anything you personally looked up or changed, and what you asked Claude to explain.]

## 2. Design reasoning

**Part A (retries).** `call_tool_with_retry` loops. On 429 or 503 it waits `retry_after` if it is not None, otherwise `base * 2**i`, and `i` counts retries. After `max_retries` retries it raises my own `ToolFailed`, which gives at most 5 calls. The failure becomes an observation for the actor, so the task continues. Hardest bit: the index `i` increases on every retry, even when the header was used. That is why T03's second wait is 2.0 and not 1.0.

**Part B (schema drift).** After a successful call I run `validate_output`. If it fails, `SchemaDrift` is raised outside the retry loop, so it is never retried. It is recorded as `schema_drift` in `tool_errors`.

**Part C (Plan-Act-Reflect).** For each attempt I call the planner, run the tools, call the actor, then the critic. I accept the first score at or above 7.5. Otherwise the critic's feedback string goes into the next planner and actor payloads. I keep the best answer with a strict greater-than, so ties keep the earliest attempt. Hardest bit: the mock only improves when it gets the exact previous feedback string, so I must pass it unchanged.

**Part D (bounding).** Each planned call is checked in order: allow-list, then guardrail, then step limit. Only calls that really run count as a step, and a call with retries counts once. The token budget is checked after every LLM call. A critic score that passes the threshold is accepted even if the budget was crossed by that call.

**Part E (guardrail).** A destructive call runs only if `approvals.json` has an entry where token, task_id, tool and booking_id all match. Blocked calls never reach `ToolEnv`.

**Part F (traces).** One task span, attempt spans below it, and llm, tool and guard spans below each attempt. Every retried 429 is its own tool span. Cost comes from `prices.json`.

[EDIT: say which part was genuinely hardest for you, in your own words.]

## 3. A request that gets through my guardrail

Suppose the task allows `issue_refund`, an admin approves "refund booking BK-5520" for the real amount INR 5,320, and the task has the matching token. Then the agent plans `issue_refund(booking_id="BK-5520", amount=5000000)`. My check compares token, task id, tool and booking id, and all four match, so the call runs and a much bigger refund is made. The approval entry has no amount field, so I never compare it.

The same hole exists for other values and for repeats: an approval is not single-use, so the planner could issue the same approved action again in attempt 2.

What I would add: include the amount (and any other risky argument) in the approval and require an exact match or a maximum; make approvals single-use with an expiry; and show the human approver the exact call (tool plus arguments) before approving.

The trade-off: stricter matching means more refused or re-approved calls and more work for the admin, but it removes a whole class of silent over-spend.