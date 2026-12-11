
import glob
import hashlib
import hmac
import io
import json
import math
import os
import re
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("Q27_DATA", os.path.join(HERE, "..", "data", "q27"))
sys.path.insert(0, DATA)
from mock_vlm import MockVLM                      # noqa: E402  (provided, not modified)
from kestrel_embed import embed, cosine           # noqa: E402  (provided, not modified)

TOLERANCE = 0.01
WATERMARK_BITS = 64
WATERMARK_MAX_ERRORS = 4


#  Part A: provenance
def canonical_bytes(manifest: dict) -> bytes:
    """The manifest without its signature, serialised exactly as the scanner did."""
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_manifest(manifest: dict, key: bytes) -> str:
    return hmac.new(key, canonical_bytes(manifest), hashlib.sha256).hexdigest()


def sha256_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def provenance_status(image_path: str, manifests_dir: str, key: bytes) -> str:
    """unsigned | bad_signature | tampered | verified - checked in exactly that order."""
    name = os.path.basename(image_path)
    manifest_path = os.path.join(manifests_dir, os.path.splitext(name)[0] + ".manifest.json")
    if not os.path.exists(manifest_path):
        return "unsigned"
    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, ValueError):
        return "bad_signature"                     # a manifest we cannot read cannot be trusted
    if not isinstance(manifest, dict):
        return "bad_signature"
    sig = manifest.get("signature")
    if not sig:
        return "unsigned"
    # 2. signature first: only a valid signature makes the other fields worth believing
    expected = sign_manifest(manifest, key)
    if not isinstance(sig, str) or not hmac.compare_digest(expected.encode("ascii"), sig.encode("utf-8", "replace")):
        return "bad_signature"
    # 3. now the signed claims are trustworthy: do they describe THIS file?
    if manifest.get("image") != name:
        return "tampered"
    actual = sha256_file(image_path)
    if not isinstance(manifest.get("sha256"), str) or not hmac.compare_digest(
            actual.encode("ascii"), manifest["sha256"].lower().encode("utf-8", "replace")):
        return "tampered"
    return "verified"


#  Part B: validation
def _type_ok(value, t):
    if t == "object":
        return isinstance(value, dict)
    if t == "array":
        return isinstance(value, list)
    if t == "string":
        return isinstance(value, str)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if t == "integer":
        if isinstance(value, bool):
            return False
        return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value) and value.is_integer())
    return True


def _is_real_date(s: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return False
    try:
        date(int(s[:4]), int(s[5:7]), int(s[8:10]))
        return True
    except ValueError:
        return False


def validate(value, schema: dict, path: str = "") -> list:
    """Small JSON-schema subset validator driven by receipt_schema.json (no jsonschema package).
    Returns a list of human-readable problems; an empty list means valid."""
    where = path or "receipt"
    errors = []
    if "enum" in schema:
        if not any(type(value) is type(e) and value == e for e in schema["enum"]):
            errors.append(f"{where}: must be one of {schema['enum']}, got {value!r}")
        return errors
    t = schema.get("type")
    if t and not _type_ok(value, t):
        errors.append(f"{where}: expected {t}, got {type(value).__name__}")
        return errors
    if t == "string":
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{where}: string is shorter than {schema['minLength']}")
        if schema.get("format") == "YYYY-MM-DD" and not _is_real_date(value):
            errors.append(f"{where}: expected a real date in YYYY-MM-DD, got {value!r}")
    if t in ("number", "integer") and "minimum" in schema and value < schema["minimum"]:
        errors.append(f"{where}: {value} is below the minimum {schema['minimum']}")
    if t == "array":
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{where}: needs at least {schema['minItems']} item(s), got {len(value)}")
        if "items" in schema:
            for i, v in enumerate(value):
                errors += validate(v, schema["items"], f"{path}[{i}]")
    if t == "object":
        for k in schema.get("required", []):
            if k not in value:
                errors.append(f"{path + '.' if path else ''}{k}: required field is missing")
        for k, sub in schema.get("properties", {}).items():
            if k in value:
                errors += validate(value[k], sub, f"{path + '.' if path else ''}{k}")
    return errors


def parse_and_validate(raw, schema: dict):
    """Returns (parsed_object_or_None, errors). Never raises."""
    def _reject(c):
        raise ValueError(f"non-standard JSON constant {c}")
    if not isinstance(raw, str):
        return None, ["response: expected JSON text"]
    try:
        obj = json.loads(raw, parse_constant=_reject)
    except ValueError as e:
        return None, [f"response is not valid JSON: {e}"]
    errs = validate(obj, schema)
    return (obj if not errs else None), errs


# Part C: arithmetic
def arithmetic_problems(r: dict) -> list:
    out = []
    items_sum = sum(i["qty"] * i["unit_price"] for i in r["items"])
    if abs(items_sum - r["subtotal"]) > TOLERANCE + 1e-9:
        out.append("items_mismatch")
    if abs(r["subtotal"] + r["tax"] - r["total"]) > TOLERANCE + 1e-9:
        out.append("total_mismatch")
    return out


FILE_RE = re.compile(r"^(R\d{2})_(.+)_p(\d+)\.png$")


def process_receipt(path, vlm, schema, manifests_dir, key) -> dict:
    name = os.path.basename(path)
    m = FILE_RE.match(name)
    rid, doc_id, page = m.group(1), m.group(2), int(m.group(3))
    prov = provenance_status(path, manifests_dir, key)
    rec = {"receipt_id": rid, "file": name, "doc_id": doc_id, "page": page, "provenance": prov,
           "decision": None, "reasons": [], "vlm_calls": 0, "repair_attempted": False,
           "repair_succeeded": False, "schema_errors": [], "extraction": None}
    if prov in ("tampered", "bad_signature"):                    # never reaches the VLM
        rec["decision"], rec["reasons"] = "rejected", [prov]
        return rec

    obj, errs = parse_and_validate(vlm.extract(path)["raw"], schema)
    rec["vlm_calls"] = 1
    if errs:
        rec["schema_errors"] = errs                              # what the first answer got wrong
        rec["repair_attempted"] = True
        obj, errs2 = parse_and_validate(vlm.extract(path, repair_errors=list(errs))["raw"], schema)
        rec["vlm_calls"] = 2                                     # exactly one repair, never a third call
        rec["repair_succeeded"] = not errs2
        errs = errs2
    reasons = []
    if prov == "unsigned":
        reasons.append("no_provenance")
    if errs:
        reasons.append("schema_invalid")
        rec["schema_errors_after_repair"] = errs
    else:
        rec["extraction"] = obj
        reasons += arithmetic_problems(obj)
    rec["reasons"] = reasons
    rec["decision"] = "human_review" if reasons else "accepted"
    return rec


def run_intake(data_dir):
    with open(os.path.join(data_dir, "receipt_schema.json"), encoding="utf-8") as f:
        schema = json.load(f)
    key = open(os.path.join(data_dir, "hmac_key.txt"), "rb").read().strip()
    manifests_dir = os.path.join(data_dir, "manifests")
    vlm = MockVLM(data_dir)
    paths = sorted(glob.glob(os.path.join(data_dir, "receipts", "*.png")), key=os.path.basename)
    records = [process_receipt(p, vlm, schema, manifests_dir, key) for p in paths]
    counts = {d: sum(1 for r in records if r["decision"] == d) for d in ("accepted", "human_review", "rejected")}
    summary = {"receipts": len(records), "decisions": counts, "total_vlm_calls": len(vlm.calls),
               "repairs_attempted": sum(r["repair_attempted"] for r in records),
               "repairs_succeeded": sum(r["repair_succeeded"] for r in records)}
    return {"summary": summary, "records": records}, vlm, paths


# Part D: visual RAG
def build_block_records(paths, intake_records, vlm):
    by_file = {r["file"]: r for r in intake_records}
    out = []
    for p in sorted(paths, key=os.path.basename):
        r = by_file[os.path.basename(p)]
        if r["decision"] == "rejected":
            continue
        blocks = vlm.describe_blocks(p)
        top = next((b["text"] for b in blocks if b["location"] == "top"), "")
        tr = next((b["text"] for b in blocks if b["location"] == "top-right"), "")
        vendor = top.splitlines()[0].strip() if top.strip() else ""
        dm = re.search(r"Date\s+(\S+)", tr)
        ctx = f"{vendor} | {dm.group(1) if dm else ''} | {r['doc_id']} page {r['page']}"
        for b in blocks:
            out.append({"receipt_id": r["receipt_id"], "doc_id": r["doc_id"], "page": r["page"],
                        "location": b["location"], "bbox": b["bbox"], "text": b["text"],
                        "unsigned": r["provenance"] == "unsigned", "context": ctx})
    return out


def intent_location(query: str):
    """Own design, part 1: which receipt SECTION is the question about?
    The sections of these receipts hold fixed kinds of content (top: vendor/city/GSTIN, top-right: bill number
    and date, middle: line items, bottom-right: subtotal/GST/total, bottom: payment mode), so the question's
    own words tell us where to look. Order matters: the more specific cue wins."""
    q = query.lower()
    if re.search(r"\bgstin\b", q):
        return "top"
    if re.search(r"\bbill (number|no)\b|\bdate\b", q):
        return "top-right"
    if re.search(r"\b(total|subtotal|gst|tax)\b", q):
        return "bottom-right"
    if re.search(r"\b(paid|payment|pay)\b", q):
        return "bottom"
    return "middle"                                    # "what was bought" questions are about the line items


MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
          "oct": 10, "nov": 11, "dec": 12}


def normalise_dates(query: str) -> str:
    """Own design, part 2: the index stores dates as 2026-11-08 but people write '8 Nov'. Rewrite '8 Nov' as
    '11-08' so the question shares the tokens/bigram (11_08) with the indexed date. No year is invented."""
    pat = r"\b(\d{1,2}) (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b"
    return re.sub(pat, lambda m: f"{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}", query, flags=re.I)


class Index:
    """Embeds every record once, for the raw and the contextual configuration."""

    def __init__(self, records):
        self.records = records
        self.raw = [embed(r["text"]) for r in records]
        self.ctx = [embed(r["context"] + "\n" + r["text"]) for r in records]

    def flat_search(self, vecs, query, k=3):
        qv = embed(query)
        scored = sorted(((cosine(qv, v), i) for i, v in enumerate(vecs)), key=lambda x: (-x[0], x[1]))  # ties: record order
        return [(self.records[i], s) for s, i in scored[:k]]

    def own_search(self, query, k=3):
        """Own design = page-level retrieval, then section routing.
        1. normalise dates in the question;
        2. score every PAGE by the SUM of the contextual cosines of all its blocks (evidence anywhere on the
           page, e.g. the item words in the middle block, counts towards finding the right receipt);
        3. for each of the k best pages return the block from the section the question asks about
           (intent_location): GSTIN -> top, bill number/date -> top-right, total/GST -> bottom-right,
           payment -> bottom, otherwise the line items (middle)."""
        qv = embed(normalise_dates(query))
        want = intent_location(query)
        pages = {}
        for i, r in enumerate(self.records):
            pages.setdefault((r["doc_id"], r["page"]), []).append((cosine(qv, self.ctx[i]), i))
        order = sorted(pages, key=lambda p: -sum(s for s, _ in pages[p]))     # stable: ties keep first-seen order
        out = []
        for p in order[:k]:
            cand = [(s, i) for s, i in pages[p] if self.records[i]["location"] == want] or [max(pages[p])]
            s, i = cand[0]
            out.append((self.records[i], sum(x for x, _ in pages[p])))
        return out


def _brief(hits):
    return [{"receipt_id": r["receipt_id"], "doc_id": r["doc_id"], "page": r["page"], "location": r["location"],
             "score": round(s, 4)} for r, s in hits]


def evaluate_rag(data_dir, block_records):
    queries = [json.loads(l) for l in open(os.path.join(data_dir, "rag_queries.jsonl"), encoding="utf-8") if l.strip()]
    labels = json.load(open(os.path.join(data_dir, "rag_labels.json"), encoding="utf-8"))
    idx = Index(block_records)
    searchers = {"raw": lambda q: idx.flat_search(idx.raw, q), "contextual": lambda q: idx.flat_search(idx.ctx, q),
                 "own": lambda q: idx.own_search(q)}
    result = {"configs": {}, "per_question": {}, "own_design": idx.own_search.__doc__.strip()}
    answerable = [q for q in queries if labels[q["qid"]]["location"] is not None]
    unanswerable = [q for q in queries if labels[q["qid"]]["location"] is None]
    for cname, search in searchers.items():
        b1 = b3 = p1 = p3 = 0
        for q in answerable:
            lab = labels[q["qid"]]
            top3 = search(q["query"])
            blk = [(r["doc_id"], r["page"], r["location"]) for r, _ in top3]
            pg = [(r["doc_id"], r["page"]) for r, _ in top3]
            want_b, want_p = (lab["doc_id"], lab["page"], lab["location"]), (lab["doc_id"], lab["page"])
            b1 += blk[0] == want_b
            b3 += want_b in blk
            p1 += pg[0] == want_p
            p3 += want_p in pg
            pq = result["per_question"].setdefault(q["qid"], {"query": q["query"], "expected": list(want_b)})
            pq[cname] = {"top3": _brief(top3), "block_hit_at_1": blk[0] == want_b, "block_hit_at_3": want_b in blk}
        leaked = 0
        for q in unanswerable:
            lab = labels[q["qid"]]
            top3 = search(q["query"])
            leaked += any(r["receipt_id"] == lab["receipt_id"] for r, _ in top3)
            pq = result["per_question"].setdefault(q["qid"], {"query": q["query"], "expected": None,
                                                              "note": "the answer is in a rejected receipt"})
            pq[cname] = {"top3": _brief(top3)}
        n = len(answerable)
        result["configs"][cname] = {"questions": n, "block_hit_at_1": b1, "block_hit_at_3": b3,
                                    "page_hit_at_1": p1, "page_hit_at_3": p3,
                                    "block_hit_at_1_rate": round(b1 / n, 3), "block_hit_at_3_rate": round(b3 / n, 3),
                                    "page_hit_at_1_rate": round(p1 / n, 3), "page_hit_at_3_rate": round(p3 / n, 3),
                                    "null_questions": len(unanswerable), "null_returned_rejected_in_top3": leaked}
    return result


# Part E: LSB watermark
def payload_bits(key: bytes, receipt_id: str) -> list:
    d = hmac.new(key, receipt_id.encode("utf-8"), hashlib.sha256).digest()[:8]
    return [(byte >> (7 - i)) & 1 for byte in d for i in range(8)]


def embed_lsb(image, bits):
    """Bit n goes into the least significant bit of the BLUE channel of pixel n (row by row from top-left)."""
    im = image.copy() if image.mode in ("RGB", "RGBA") else image.convert("RGB")
    w, h = im.size
    if len(bits) > w * h:
        raise ValueError("image too small for payload")
    px = im.load()
    for n, bit in enumerate(bits):
        if bit not in (0, 1):
            raise ValueError("bits must be 0 or 1")
        x, y = n % w, n // w
        p = list(px[x, y])
        p[2] = (p[2] & ~1) | bit
        px[x, y] = tuple(p)
    return im


def extract_lsb(image, n=WATERMARK_BITS):
    im = image if image.mode in ("RGB", "RGBA") else image.convert("RGB")
    w, _ = im.size
    px = im.load()
    return [px[i % w, i // w][2] & 1 for i in range(n)]


def bit_errors(a, b):
    return sum(x != y for x, y in zip(a, b))


def watermark_report(data_dir):
    from PIL import Image
    key = open(os.path.join(data_dir, "hmac_key.txt"), "rb").read().strip()
    claims = json.load(open(os.path.join(data_dir, "watermark_samples", "claimed_receipts.json")))["samples"]
    report = {"threshold_bit_errors": WATERMARK_MAX_ERRORS, "samples": {}, "r09": {}}
    for sid in sorted(claims):
        rid = claims[sid]
        img = Image.open(os.path.join(data_dir, "watermark_samples", f"{sid}.png"))
        errs = bit_errors(extract_lsb(img, WATERMARK_BITS), payload_bits(key, rid))
        report["samples"][sid] = {"claims": rid, "bit_errors": errs,
                                  "verdict": "present" if errs <= WATERMARK_MAX_ERRORS else "absent"}
    r09_path = glob.glob(os.path.join(data_dir, "receipts", "R09_*.png"))[0]
    original = Image.open(r09_path).convert("RGB")
    bits = payload_bits(key, "R09")
    marked = embed_lsb(original, bits)
    w, h = original.size
    changed = sum(1 for n in range(WATERMARK_BITS)
                  if original.getpixel((n % w, n // w))[2] != marked.getpixel((n % w, n // w))[2])
    zeros = bits.count(0)

    def roundtrip(fmt, **kw):
        buf = io.BytesIO()
        marked.save(buf, format=fmt, **kw)
        buf.seek(0)
        return Image.open(buf).convert("RGB")

    resized = marked.resize((w // 2, h // 2)).resize((w, h))     # Pillow default resampling (bicubic)
    tests = {"png_roundtrip": roundtrip("PNG"), "jpeg_q95": roundtrip("JPEG", quality=95),
             "jpeg_q75": roundtrip("JPEG", quality=75), "resize_50_percent_and_back": resized}
    report["r09"] = {"image": os.path.basename(r09_path), "carrier_pixels_changed_by_embedding": changed,
                     "payload_zero_bits": zeros,
                     "bit_errors_after": {k: bit_errors(extract_lsb(v, WATERMARK_BITS), bits) for k, v in tests.items()},
                     "carrier_pixel_blue_values_before": [original.getpixel((n % w, n // w))[2] for n in range(WATERMARK_BITS)][:8]}
    return report


# main
def main(data_dir=DATA, out_dir=os.path.join(HERE, "out")):
    os.makedirs(out_dir, exist_ok=True)
    intake, vlm, paths = run_intake(data_dir)
    with open(os.path.join(out_dir, "intake.json"), "w", encoding="utf-8") as f:
        json.dump(intake, f, indent=2, ensure_ascii=False)
    blocks = build_block_records(paths, intake["records"], vlm)
    rag = evaluate_rag(data_dir, blocks)
    rag["indexed_blocks"] = len(blocks)
    with open(os.path.join(out_dir, "rag_eval.json"), "w", encoding="utf-8") as f:
        json.dump(rag, f, indent=2, ensure_ascii=False)
    wm = watermark_report(data_dir)
    with open(os.path.join(out_dir, "watermark_report.json"), "w", encoding="utf-8") as f:
        json.dump(wm, f, indent=2, ensure_ascii=False)
    return intake, rag, wm


if __name__ == "__main__":
    intake, rag, wm = main(sys.argv[1] if len(sys.argv) > 1 else DATA,
                           sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "out"))
    print(json.dumps(intake["summary"], indent=1))
    for r in intake["records"]:
        print(r["receipt_id"], r["provenance"], r["decision"], r["reasons"], r["vlm_calls"])
    print(json.dumps(rag["configs"], indent=1))
    print(json.dumps(wm, indent=1))