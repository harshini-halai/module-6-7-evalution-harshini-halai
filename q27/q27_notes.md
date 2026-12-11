# Q27 notes

## 1. AI & Resource Usage

- Used Claude (claude.ai) to help write `run_intake.py`, `tests/test_intake.py`, the README and these notes. I uploaded the provided q27 files so the code matched the real mock and data.
- I ran the code and the tests myself, and I checked the results against the rules in the assignment (the provenance order, one repair, the tolerance, the table in the README).
- Resources: the assignment text and the docstrings in `mock_vlm.py` and `kestrel_embed.py`. Python docs for `hmac.compare_digest`, `hashlib` and Pillow's `Image`.
- [EDIT: add what you personally looked up or asked Claude to explain, and anything you changed yourself.]

## 2. Design reasoning

**Part A.** The checks run in the required order: no manifest or no signature (unsigned), then HMAC (bad_signature), then the manifest's `image` name and the SHA-256 of the file's bytes (tampered), else verified. I compare with `hmac.compare_digest` and sign the manifest minus `signature`, serialised with sorted keys and compact separators. The line that keeps rejected receipts away from the model is in `process_receipt`: for `tampered` and `bad_signature` it returns before the first `vlm.extract` call.

**Part B.** I wrote a small validator driven by `receipt_schema.json` (types, required, enum, minimums, a real calendar date). A boolean is not a number or an integer. One repair call at most, with the validator's messages as the non-empty `repair_errors` list. Fenced JSON is not stripped: strict parsing sends it to repair.

**Part C.** Tolerance 0.01, inclusive (with a tiny float margin). Rejected, then human_review in the required reason order, else accepted.

**Part D.** Records come from `describe_blocks` for non-rejected receipts, in file-name order. The first version of my own config added a flat bonus for the block section a question asks about, but it lowered page hit@1, so I changed it to: normalise dates, score the page by summing its block scores, then pick the section block.

**Part E.** Bit n goes in the blue LSB of pixel n, row by row from the top-left. The payload is the first 8 bytes of HMAC-SHA256(key, "R09"), MSB first.

[EDIT: say in your own words which bit was genuinely hardest for you. For me it was Part D, the own design, and understanding why the JPEG errors equal 37.]

## 3. A way my provenance check says "verified" for an image that should not be trusted

A genuine receipt can be submitted twice. Suppose an employee submits R01's image together with its real manifest in November's report, and then again in December's report (same bytes, same file name, same manifest). My check recomputes the same valid signature and the same hash, so both copies come out `verified`. The arithmetic passes both times, and both can be `accepted`, so the company pays the same expense twice. My check only proves that these bytes came from the scanner unchanged. It says nothing about whether this receipt was already claimed, and it never looks at `issuer` or `created` (a manifest with a strange issuer or a future date that was signed with the key would also pass).

What would catch it: keep a ledger of the SHA-256 (and also vendor, bill number, date and total) of every receipt already accepted, reject or flag duplicates, check that `issuer` is on an allow-list and `created` is inside the report period.

The trade-off: this needs central state and a place to store it, and it creates false positives when someone legitimately resubmits a corrected report, so duplicates should go to human review, not be rejected automatically. A second weak point is the shared HMAC key: anyone who has it can sign a forged receipt, and no check in my code could tell.