# Q26 notes

## 1. AI & Resource Usage

- Used Claude (claude.ai) to write the first versions of `agent_harness.py`, `tests/test_harness.py` and the READMEs, from the assignment text and the provided q26 files.
- I ran the harness and all tests myself and checked the results against the assignment rules (waits, step counting, budget exception, approvals). I set up the repo and commits.
- Other resources: the assignment and the docstrings in `q26_env.py`.

## Tests run by me

- `python q26/agent_harness.py`: wrote the three output files.
- `cd q26 && python -m pytest -q`: 25 passed. Also ran on a second laptop after a fresh clone.

## 2. Design reasoning

- **A (retries):** wait `retry_after` if present, else `base * 2**i`; at most 4 retries, then `ToolFailed`, which becomes an observation. Hardest: `i` counts every retry, even when the header was used (T03's second wait is 2.0, not 1.0).
- **B (drift):** validate after a successful call; `SchemaDrift` is raised outside the retry loop so it is never retried.
- **C (loop):** accept the first score >= 7.5, pass the critic's exact feedback string to the next attempt (the mock needs it), keep the best score with strict `>` so ties keep the earliest.
- **D (bounding):** order is allow-list, guardrail, step limit; only calls that really ran count as steps; the budget is checked after every LLM call, with the critic-pass exception.
- **E (guardrail):** a destructive call runs only if token, task id, tool and booking id all match an approval; otherwise it never reaches `ToolEnv`.
- **F (traces):** task -> attempt -> llm/tool/guard spans; every retried 429 is its own tool span.

## 3. A request that gets through my guardrail

A task allows `issue_refund`, an admin approves the refund of BK-5520 (real amount INR 5,320), and the task has the matching token. The agent then plans `issue_refund(booking_id="BK-5520", amount=5000000)`. My check compares token, task id, tool and booking id, all of which match, so it runs and a much larger refund is made. The approval has no amount field, so I never compare the amount. An approval is also not single-use, so the same call could be repeated in attempt 2.

I would add the amount (or a maximum) to the approval, make approvals single-use with an expiry, and show the approver the exact call. The trade-off: stricter matching means more re-approvals for the admin, but it removes silent over-spend.