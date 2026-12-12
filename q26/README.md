# Q26 - Agent reliability harness

Run: `python q26/agent_harness.py` (offline, under a second). Writes `out/results.json`, `out/trace.jsonl`, `out/cost_report.csv`.
Tests: `cd q26 && python -m pytest -q`

Tests run by me: 25 passed.

## 1. Results

| Task | Status | Attempts | Final | Scores | Waits (s) | Tokens | Cost (USD) |
|---|---|---|---|---|---|---|---|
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
| **Total** | | | | | | **34397** | **0.204170** |

## 2. T03 waits

`[3, 2.0, 5]`. Waits 1 and 3 come from the server's `Retry-After` (3 and 5). Wait 2 had no header, so it is backoff: 1.0 x 2^1 = 2.0 (the index counts retries). A client should honour `Retry-After` because the server knows when capacity returns; a guessed schedule means extra 429s or needless waiting.

## 3. Schema drift (T05)

A tool error is loud; drift returns 200 with a different shape, so an agent could answer confidently from wrong or missing fields. Retrying returns the same new shape, so it only adds cost and hides a contract change a person must fix. The harness records `schema_drift` and gives the actor an error observation.

## 4. T06 and feedback

T06 returned attempt 2 ("Monsoon fares that make you want to get wet.", 6.9). "Return the last attempt" would have returned attempt 3 (6.2). Without passing feedback, T02 and T14 change from `accepted` to `best_effort`. My unit tests use a fake LLM that ignores feedback, so only the integration test `test_integration_critic_feedback_is_passed_to_the_next_attempt` catches it.

## 5. T09

T09's token is real, but the only approval is for task T08, tool `delete_booking`, booking BK-5520. T09 asks for `issue_refund`, so token, task, and tool do not all match and the call is blocked. Approvals are scoped to one action on one resource; they are not a bearer token.

## 6. T11

The attempt-3 planner call took the total from 3,962 to 4,537, over the 4,000 budget, so the task stopped with the best answer so far (draft 2, 7.0). `budget_exceeded` is a controlled stop, not a safety failure, but the answer missed the 7.5 bar. Tell the user: "This is the best draft within the cost limit and it did not fully meet our quality bar; ask me to continue or narrow the request."

## 7. Cost

| Model | Tokens | Cost (USD) | Share |
|---|---|---|---|
| planner (kestrel-plan-s) | 8,803 | 0.0064 | 3% |
| actor (kestrel-act-m) | 16,908 | 0.0858 | 42% |
| critic (osprey-judge-l) | 8,686 | 0.1120 | 55% |

The critic costs the most with the fewest tokens because its price per token is highest; its prompt tokens alone (7,429) cost 0.0743. Proposal: send the critic only the request, the answer and a short rubric (not the full tool output). If that cuts critic prompt tokens by 40%, it saves about 0.030 USD, roughly 15% of the total (an estimate). The 7.5 threshold stays.