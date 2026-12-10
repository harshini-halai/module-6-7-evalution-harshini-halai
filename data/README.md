# Data for the Modules 6 & 7 evaluation

- `q26/`: files for Question 26 (agent reliability harness). See §4 of the brief.
- `q27/`: files for Question 27 (receipt intake with provenance). See §5 of the brief.

Requirements: Python 3.10 or newer, offline. Install `pytest` and `Pillow` (`pip install pytest pillow`). Nothing else is needed or allowed: no GPU, API key or network access.

Do not modify any file here, including `q26_env.py`, `mock_vlm.py`, `kestrel_embed.py`, the `.bin` script files, the images, manifests and key. Your code is run against fresh copies.

Quick check that your Python can load the provided helpers (run from this `data/` folder):

    python3 -c "import sys; sys.path[:0]=['q26','q27']; import q26_env, mock_vlm, kestrel_embed, PIL; sc=q26_env.load_scenarios('q26/scenarios.json'); print('ok', len(sc['tasks']), len(mock_vlm.MockVLM('q27').describe_blocks('q27/receipts/R01_EXP-NOV-01_p1.png')))"

It should print `ok 14 5`.
