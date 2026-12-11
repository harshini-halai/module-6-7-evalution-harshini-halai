# Q27 - Receipt intake with provenance

Run (offline, a second or two):

```
python q27/run_intake.py
```

It writes `q27/out/intake.json`, `q27/out/rag_eval.json` and `q27/out/watermark_report.json`.
Tests: `cd q27 && python -m pytest -q` (30 tests, offline, no API key; needs `pytest` and `Pillow`).
The provided data is read from `data/q27` (or the `Q27_DATA` environment variable).

## 1. Summary and receipts

```
receipts: 24
accepted: 15   human_review: 5   rejected: 4
total VLM calls: 28 (20 first calls + 8 repairs)
repairs attempted: 8   repairs succeeded: 6
```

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

## 2. Which check caught each non-verified receipt

- **R05 (tampered):** the manifest's signature is valid and names this file, but the SHA-256 of the image bytes differs from the signed `sha256`. The image was changed after it was scanned.
- **R16 and R20 (bad_signature):** the signature does not match the HMAC of the manifest under the key. R16's issuer is `finance-team-upload`, not the scanner. The manifest was written or edited by someone who does not hold the key.
- **R22 (tampered):** its manifest has a perfectly valid signature, but it is a copy of R21's manifest: the `image` field says `R21_EXP-NOV-03_p5.png` and the hash is R21's. The signature is valid because the signed content was never changed. It is just attached to the wrong image. Rule 3 catches it because the manifest is about a different file. This is a manifest transplant (replay) attack: take a genuine signed manifest and put it next to a different image.
- **R11 (unsigned):** there is no manifest at all. It is processed but cannot be accepted automatically, so it goes to human review.

The signature check comes before the hash check because the manifest is untrusted input until its signature is verified. If I compared the hash first, I would be trusting a `sha256` field that an attacker could rewrite to match their edited image. Checking the signature first means a rewritten field gives `bad_signature`, and only a manifest that we know is authentic is allowed to say what the image should hash to.

## 3. Schema validation, repair, and R08

R08 passed schema validation: every field has the right type. But its total is 378.75 while subtotal + tax is 275.00 + 13.75 = 288.75, a difference of 90.00. A pipeline that relied on schema enforcement alone would have accepted and booked it. The arithmetic cross-check marks it `total_mismatch` and sends it to a person. R12 is the same kind of problem: valid JSON, but `items_mismatch` (qty 2 x 1,200 is not the 1,200 subtotal). Valid JSON is not the same as correct values.

The one repair call fixed 6 of 8 receipts:

| Receipt | First answer's problem | Repair |
|---|---|---|
| R02 | answer wrapped in a markdown code fence, so not valid JSON | fixed |
| R04 | `total` was a string | fixed |
| R10 | date as `04/11/2026` | fixed |
| R14 | `qty` was 0 | fixed |
| R21 | `tax` was -17.5 | fixed |
| R23 | currency `Rs` | fixed |
| R06 | `currency` missing | **not fixed** (still missing) |
| R18 | JSON cut off mid-string | **not fixed** (still truncated) |

R06 and R18 go to human review as `schema_invalid`. I stop at one repair because each call costs money and the second answer already had the exact error list. A model that cannot fix a named error once is unlikely to fix it on a third try, and it could "fix" the format by changing values. The repaired output is also checked by the same validator and the same arithmetic. A person is the right next step. (The mock raises an error on a third call anyway.)

## 4. Visual RAG

| Config | block hit@1 | block hit@3 | page hit@1 | page hit@3 |
|---|---|---|---|---|
| raw | 3/15 | 5/15 | 11/15 | 15/15 |
| contextual | 3/15 | 8/15 | 11/15 | 15/15 |
| own | 14/15 | 15/15 | 14/15 | 15/15 |

For the two null-location questions, the number of rejected receipts returned in the top 3 is **0** for all three configs. The rejected receipts are never indexed.

**Own design.** (1) Questions are normalised so "8 Nov" becomes "11-08", which shares a token and a bigram with the indexed date `2026-11-08`. (2) Each page is scored by the sum of the contextual cosines of all its blocks, so evidence anywhere on the page (for example item names in the middle block) helps find the right receipt. (3) For each of the 3 best pages, I return the block from the section the question asks about (GSTIN -> top, bill number or date -> top-right, total or GST -> bottom-right, payment -> bottom, otherwise middle). My first attempt added a flat location bonus to every block. It raised block hit@1 but lowered page hit@1 to 10/15 (it pulled blocks of other receipts to the top), so I changed to page-first, then section.

**Why context raises hit@3 but not hit@1.** Context is added to every block of a page, so all 5 blocks of the right receipt get the same vendor, date and document words and score high together. They fill the top 3 (hit@3 5 -> 8). But nothing in the context tells which block of that page holds the answer, so which one comes first is arbitrary, and hit@1 stays 3/15.

**V04.** In raw, the top hit R06 middle (cosine 0.3411) is correct, but the next record is R14 middle, also 0.3411. The two FabIndia receipts have identical item text, so it is an exact tie that only the record order resolved. That is not evidence that raw retrieval works. In contextual, R14 middle (0.3794) beats R06 middle (0.3733). The question says "8 Nov" but the index holds `2026-11-08`, so the date words cannot match, and the shared context words ("nov" from the document ids) appear in both receipts' contexts. The small gap is noise, not date matching. My date normalisation fixes this in the own config.

**V16 and V17.** The answers are in rejected receipts (R16, R20), so nothing correct exists in the index. My system still returns confident-looking wrong results: V16 gives R04, R12, R19 (bottom-right blocks of other receipts) and V17 gives R12, R19, R23 (middle blocks). It does not leak the rejected receipts, but it should not answer. A production assistant should say "I could not find a verified receipt that matches this" (for example when the best score is low or the vendor and item do not both match), and if it knows that a matching document was rejected, say that it is waiting for review, without quoting its content.

**Miss.** The one own-config miss is V02: R13 (0.5 chai bill) beat R01 by a hair (1.7309 vs 1.7254) because both are Chai Point bills and only the middle block of R01 contains "samosa".

## 5. Watermark samples (S1 to S4)

| Sample | Claims | Bit errors (of 64) | Verdict |
|---|---|---|---|
| S1 | R01 | 0 | present |
| S2 | R03 | 43 | absent |
| S3 | R07 | 32 | absent |
| S4 | R09 | 23 | absent |

The rule is at most 4 bit errors. S4 does carry a genuine platform watermark, but it is not this scheme. My detector only reads the 64-bit blue-channel LSB payload for the claimed receipt, and S4's mark lives in a different layer that this extractor cannot see. So "absent" is the correct verdict for this check: the LSB mark for R09 is not there (23 errors is far above 4, and an accidental match within 4 errors is about 4 in 10^14). It does not mean the image has no watermark at all.

R09 embedding test: the embedding changed 37 of the 64 carrier pixels (the 37 zero bits). Bit errors after: PNG save and reload 0, JPEG q95 37, JPEG q75 37, resize to 50% and back 37.

## 6. Why the JPEG errors equal the number of changed pixels

The first pixels of these receipts are white background, so blue = 255, whose LSB is already 1. A 1 bit leaves the pixel at 255. A 0 bit makes it 254, so exactly the 37 zero bits changed a pixel. JPEG compression (and the resize) smooths flat white areas back to 255, so every 254 becomes 255 again and every 0 bit reads as 1. The errors are exactly the zero bits, 37, and none of the 1 bits are lost. A lossless PNG round trip keeps all 64 bits.

This shows that LSB watermarks sit in the noise floor that any lossy compression or resampling rewrites, so they do not survive ordinary sharing. The layer meant to survive this is the robust, invisible model-level watermark embedded in the pixel content during generation (SynthID-style), not metadata and not LSB. (I am assuming this is what "the layer from IM 58" refers to; check it against your IM 58 notes.)

## 7. The shared HMAC key

HMAC is symmetric: the same key that verifies a manifest can also sign one. Anyone holding `hmac_key.txt` can edit a receipt image, recompute its SHA-256, write a manifest claiming the scanner as issuer, sign it, and my pipeline would mark it `verified`. Every verifier is also a possible forger, and a leaked key compromises everything with no way to tell who signed.

C2PA uses public-key signatures. Only the issuer (the scanner or tool) holds the private key; everyone else holds only the public certificate, so they can verify but not forge. A certificate chain ties the signature to an identity and can be revoked, and the manifest is bound to the content by a hash and records an edit history. It still cannot protect against a stolen private key, and the manifest can be stripped from a file (then you simply have no provenance).