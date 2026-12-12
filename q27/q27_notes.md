# Q27 notes

## 1. AI & Resource Usage

- Used Claude (claude.ai) to write the first versions of `run_intake.py`, `tests/test_intake.py` and the READMEs, from the assignment text and the provided q27 files.
- I ran the pipeline and all tests myself and checked the results against the assignment rules (check order, one repair, tolerance, tables). I set up the repo, commits and the fresh-clone run.
- Other resources: the assignment, the docstrings in `mock_vlm.py` and `kestrel_embed.py`, Python docs for `hmac.compare_digest` and Pillow.

## Tests run by me

- `python q27/run_intake.py` on a fresh clone (Windows): 15 accepted, 5 human_review, 4 rejected, 28 VLM calls, same as the README.
- `cd q27 && python -m pytest -q`: 30 passed.

## 2. Design reasoning

- **A (provenance):** unsigned, then HMAC (`compare_digest`), then manifest image name and file SHA-256, else verified. The line that stops rejected receipts from reaching the VLM is the early `return` in `process_receipt`.
- **B (validation):** a small validator driven by `receipt_schema.json`; a boolean is not a number; one repair with the error list.
- **C (routing):** tolerance 0.01; rejected, then human_review (reasons in the required order), else accepted.
- **D (RAG):** records come from `describe_blocks` for non-rejected receipts. My first own design (a flat bonus for the right section) lowered page hit@1, so I changed it to page-level scoring first, then the section block. This was the hardest part.
- **E (watermark):** bit n goes in the blue LSB of pixel n; payload is the first 8 bytes of HMAC-SHA256(key, "R09"), MSB first. The JPEG errors equal the 37 zero bits because the carrier pixels are white.

## 3. A way my provenance check says "verified" for an image that should not be trusted

A genuine receipt submitted twice. If someone submits R01's real image and manifest in November's report and again in December's report (same bytes, same name), both pass: valid signature, matching hash, correct arithmetic, so both can be `accepted` and the expense is paid twice. My check only proves that these bytes came from the scanner unchanged; it never asks whether the receipt was already claimed, and it ignores `issuer` and `created`.

What would catch it: a ledger of accepted receipt hashes and (vendor, bill number, date, total) to flag duplicates, an allow-list for `issuer`, and a check that `created` is inside the report period. The trade-off: it needs central state, and legitimate resubmissions (a corrected report) become false positives, so duplicates should go to human review, not be rejected automatically.