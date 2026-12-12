# Modules 6 and 7 Evaluation

Needs Python 3.10+ and `pip install pytest pillow`. Offline, no API key.

| Question | Run | Output | Tests |
|---|---|---|---|
| Q26 agent harness | `python q26/agent_harness.py` | `q26/out/` | `cd q26 && python -m pytest -q` |
| Q27 receipt intake | `python q27/run_intake.py` | `q27/out/` | `cd q27 && python -m pytest -q` |

Provided data is in `data/` (not modified). Answers: `q26/README.md`, `q27/README.md`. Notes: `q26/q26_notes.md`, `q27/q27_notes.md`.

Tests run by me (Windows, fresh clone): Q26 25 passed, Q27 30 passed.