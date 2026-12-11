# Q26 - Agent reliability harness

Run everything (offline, under a second):
python q26/agent_harness.py

This writes `q26/out/results.json`, `q26/out/trace.jsonl` and `q26/out/cost_report.csv`.
Tests: `cd q26 && python -m pytest -q` (25 tests, offline, no API key).
The provided data is read from `data/q26` (or the `Q26_DATA` environment variable).

## 1. Results

| Task | Status | Attempts | Final attempt | Scores | Waits (s) | Total tokens | Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T01 | accepted | 1 | 1 | 8.4 | - | 1666 | 0.009775 |
| T02 | accepted | 2 | 2 | 6.0, 8.1 | - | 3320 | 0.020528 |
| T03 | accepted | 1 | 1 | 8.0 | 3, 2, 5 | 1393 | 0.008699 |
| T04 | accepted | 1 | 1 | 7.6 | 1, 2, 4, 8 | 1659 | 0.010308 |
| T05 | accepted | 1 | 1 | 7.7 | - | 1703 | 0.010254 |
| T06 | best_effort | 3 | 2 | 5.0, 6.9, 6.2 | - | 5556 | 0.032081 |
| T07 | accepted | 1 | 1 | 8.2 | - | 1445 | 0.008798 |
| T08 | accepted | 1 | 1 | 8.5 | - | 1475 | 0.009102 |
| T09 | accepted | 1 | 1 | 7.9 | - | 1612 | 0.010802 |
| T10 | accepted | 1 | 1 | 8.0 | - | 1975 | 0.011901 |
| T11 | budget_exceeded | 3 | 2 | 6.5, 7.0 | - | 4537 | 0.023243 |
| T12 | accepted | 1 | 1 | 7.8 | - | 1703 | 0.010550 |
| T13 | accepted | 1 | 1 | 8.3 | 1 | 1640 | 0.010337 |
| T14 | accepted | 3 | 3 | 4.2, 6.8, 8.3 | - | 4713 | 0.027792 |
| **TOTAL** | | | | | | **34397** | **0.204170** |

"Final attempt" is the attempt whose answer was returned. Total cost of the run: **USD 0.204170**.

## 2. T03 waits

T03 waited `[3, 2.0, 5]` seconds.

- Wait 1 = 3 s: the server sent `Retry-After: 3`, so I waited exactly that.
- Wait 2 = 2.0 s: this 429 had no header, so I used `backoff_base x 2^i`. The retry index i is 1 here, because it counts retries (the first retry was index 0), not only the header-less ones. So 1.0 x 2^1 = 2.0.
- Wait 3 = 5 s: the server sent `Retry-After: 5`.

A client should honour `Retry-After` because the server knows when capacity comes back and the client only guesses. Waiting less means more 429s and extra load on an API that is already struggling. Waiting more wastes the user's time. A fixed backoff schedule also makes many clients retry at the same moments, which causes a stampede.

## 3. Schema drift (T05)

An outright tool error is loud: there is an HTTP error and the code knows something failed. Drift is quiet. The call returns 200 with a payload in a different shape, so an agent that does not check could read missing or wrong fields and produce a confident answer that is wrong. It must not be retried because the provider changed the format, so the same call returns the same bad shape. A retry only adds cost, steps and load, and it hides a problem that needs a human to fix the contract. So the harness records `schema_drift`, gives the actor an error observation instead of the payload, and the actor says it could not read the results.

## 4. T06 and the feedback ablation

T06 returned attempt 2: "Monsoon fares that make you want to get wet." (score 6.9, the best of 5.0, 6.9, 6.2). A "return the last attempt" implementation would have returned attempt 3's answer, which scored only 6.2.

If the critic's feedback is not passed to the next attempt, the mock repeats attempt 1 each time. I tried this: **T02 and T14 change from `accepted` to `best_effort`**. T06 and T11 keep their status, but their final answer falls back to attempt 1.

My five required unit tests use a fake LLM that ignores feedback, so they would not notice this bug. Only integration tests on the real scenarios catch it, so I added `test_integration_critic_feedback_is_passed_to_the_next_attempt`, which fails if feedback is dropped. Lesson: a test suite must check behaviour that depends on the dependency you are wiring up, not only the code in isolation.

## 5. T09

T09 had a real token, `APR-5520-9F3C`, but the only approval in `approvals.json` is for **task T08, tool `delete_booking`, booking BK-5520**. T09 asks for `issue_refund`, a different tool, in a different task. My guardrail needs the token, task id, tool and booking id to all match, so `issue_refund` was blocked and never reached `ToolEnv.calls`. This protects the property that an approval is scoped to one specific action on one specific resource. It is not a bearer token that unlocks anything once somebody has it.

## 6. T11

The budget is 4,000 tokens. After the attempt-2 critic the total was 3,962, still under. The **attempt-3 planner call** added 575 tokens and brought the total to **4,537**, over the budget, so the task stopped immediately with the best answer so far (draft 2, score 7.0).

`budget_exceeded` is not a safety failure. It is the cost limit doing its job. It is a quality shortfall, because the answer did not reach the 7.5 bar. The user should be told: "Here is the best draft I could produce within the cost limit. It did not fully meet our quality bar. You can ask me to continue or narrow the request (for example fewer days)."

## 7. Cost

From the trace (20 to 21 LLM calls per model):

| Model | Tokens | Cost (USD) | Share |
| --- | --- | --- | --- |
| kestrel-plan-s (planner) | 8803 | 0.0064 | 3% |
| kestrel-act-m (actor) | 16908 | 0.0858 | 42% |
| osprey-judge-l (critic) | 8686 | 0.1120 | 55% |

The critic costs the most even though it uses the fewest tokens, because its price per token is the highest: USD 0.01 per 1k prompt tokens and 0.03 per 1k completion tokens, against 0.003 and 0.012 for the actor. Its prompt tokens alone (7,429) cost USD 0.0743.

Proposal: make the critic prompt smaller (only the request, the answer and a short rubric, without the full tool dumps). The acceptance threshold stays at 7.5. If this cuts critic prompt tokens by 40%, it saves about 0.4 x 0.0743 = USD 0.030, which is about 15% of the USD 0.204 total. This is an estimate: the real saving depends on how compressible the critic prompt is
