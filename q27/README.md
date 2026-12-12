# Q27 - Receipt intake with provenance

Run: `python q27/run_intake.py` (offline). Writes `out/intake.json`, `out/rag_eval.json`, `out/watermark_report.json`.
Tests: `cd q27 && python -m pytest -q`

Tests run by me: 30 passed. The run on a fresh clone gave the same results as below.

## 1. Summary and receipts

24 receipts: accepted 15, human_review 5, rejected 4. VLM calls 28 (20 first + 8 repairs); repairs attempted 8, succeeded 6.

| Receipt | Provenance | Decision | Reasons | VLM calls |
|---|---|---|---|---|
| R01 | verified | accepted | - | 1 |
| R02 | verified | accepted | - | 2 |
| R03 | verified | accepted | - | 1 |
| R04 | verified | accepted | - | 2 |
| R05 | tampered | rejected | tampered | 0 |
| R06 | verified | human_review | schema_invalid | 2 |
| R07 | verified | accepted | - | 1 |
| R08 | verified | human_review | total_mismatch | 1 |
| R09 | verified | accepted | - | 1 |
| R10 | verified | accepted | - | 2 |
| R11 | unsigned | human_review | no_provenance | 1 |
| R12 | verified | human_review | items_mismatch | 1 |
| R13 | verified | accepted | - | 1 |
| R14 | verified | accepted | - | 2 |
| R15 | verified | accepted | - | 1 |
| R16 | bad_signature | rejected | bad_signature | 0 |
| R17 | verified | accepted | - | 1 |
| R18 | verified | human_review | schema_invalid | 2 |
| R19 | verified | accepted | - | 1 |
| R20 | bad_signature | rejected | bad_signature | 0 |
| R21 | verified | accepted | - | 2 |
| R22 | tampered | rejected | tampered | 0 |
| R23 | verified | accepted | - | 2 |
| R24 | verified | accepted | - | 1 |

## 2. Non-verified receipts

- **R05 (tampered):** valid signature, but the SHA-256 of the image differs from the signed hash (edited after scanning).
- **R16, R20 (bad_signature):** the signature does not match the manifest (R16's issuer is `finance-team-upload`, not the scanner).
- **R22 (tampered):** its signature is valid because the manifest is a copy of R21's (`image` says R21, hash is R21's). It is a genuine signed manifest attached to a different image (a replay attack), caught by the "is this manifest about this file" check.
- **R11 (unsigned):** no manifest; processed but sent to human review.

The signature is checked before the hash because the manifest is untrusted until its signature is verified. An attacker can rewrite `sha256` to match an edited image; checking the signature first turns that rewrite into `bad_signature`.

## 3. Schema validation and repair

R08 passed schema validation, but its total is 378.75 while subtotal + tax is 275.00 + 13.75 = 288.75. A schema-only pipeline would have accepted it; the arithmetic check sent it to review. Repair fixed R02 (markdown fence), R04 (string total), R10 (DD/MM/YYYY date), R14 (qty 0), R21 (negative tax), R23 (currency "Rs"). It did not fix R06 (currency still missing) or R18 (JSON still cut off), so they went to review. I stop at one repair because every call costs money and the second answer already had the exact errors; a person is the better next step.

## 4. Visual RAG

| Config | block hit@1 | block hit@3 | page hit@1 | page hit@3 |
|---|---|---|---|---|
| raw | 3/15 | 5/15 | 11/15 | 15/15 |
| contextual | 3/15 | 8/15 | 11/15 | 15/15 |
| own | 14/15 | 15/15 | 14/15 | 15/15 |

Rejected receipts returned in the top 3 for the null-location questions: 0 for all configs.

**Own design:** (1) rewrite "8 Nov" as "11-08" to match the indexed date; (2) score each page by the sum of its blocks' contextual cosines; (3) return the block from the section the question asks about (GSTIN -> top, bill number/date -> top-right, total/GST -> bottom-right, payment -> bottom, else middle). Its one miss is V02 (two Chai Point bills; R13 beat R01 by 1.7309 vs 1.7254).

**Context raises hit@3 but not hit@1:** context is added to all 5 blocks of a page, so they all score high together and fill the top 3, but nothing says which block holds the answer.

**V04:** raw's top hit R06 (0.3411) ties exactly with the next record R14 (0.3411), because the two FabIndia receipts have identical item text; record order decided it, so it is not evidence that raw works. Contextual then ranks R14 (0.3794) above R06 (0.3733): the question says "8 Nov" but the index holds "2026-11-08", so dates cannot match, and the small gap is noise.

**V16, V17:** the answers are in rejected receipts, so my system returns wrong receipts (V16: R04, R12, R19; V17: R12, R19, R23). A production assistant should say it found no verified matching receipt.

## 5. Watermark samples

| Sample | Claims | Bit errors | Verdict |
|---|---|---|---|
| S1 | R01 | 0 | present |
| S2 | R03 | 43 | absent |
| S3 | R07 | 32 | absent |
| S4 | R09 | 23 | absent |

S4 has a genuine platform watermark, but not in the LSB layer this detector reads. "Absent" means the 64-bit LSB payload is not there (23 errors > 4), not that the image is unmarked.

## 6. JPEG bit errors

The embedding changed 37 of 64 carrier pixels (the 37 zero bits). After PNG: 0 errors; JPEG q95, q75 and resize 50%: 37 errors each. The carrier pixels are white (blue = 255, LSB already 1): a 1 bit changes nothing, a 0 bit makes 254. Lossy compression smooths flat white back to 255, so every 0 bit reads as 1 and errors equal the changed pixels. LSB marks do not survive lossy edits. The layer meant to survive is the robust model-level watermark (SynthID-style); I am assuming that is what IM 58 means.

## 7. Shared HMAC key

HMAC is symmetric, so anyone with `hmac_key.txt` can also sign: edit an image, recompute its hash, write and sign a new manifest, and it would be `verified`. C2PA uses public-key signatures: only the issuer holds the private key; everyone else verifies with the public certificate and cannot forge. A certificate chain ties the signature to an identity and can be revoked.