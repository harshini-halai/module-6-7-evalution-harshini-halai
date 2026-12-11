
import io
import json
import os
import sys

import pytest
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import run_intake as ri

DATA = ri.DATA
KEY = b"unit-test-key"
SCHEMA = json.load(open(os.path.join(DATA, "receipt_schema.json"), encoding="utf-8"))


# helpers
def good_receipt(**over):
    r = {"vendor": "Chai Point", "date": "2026-11-21", "currency": "INR",
         "items": [{"desc": "Samosa", "qty": 2, "unit_price": 10.0}, {"desc": "Tea", "qty": 1, "unit_price": 5.5}],
         "subtotal": 25.5, "tax": 1.5, "total": 27.0}
    r.update(over)
    return r


def make_signed(tmp_path, name="R99_EXP-TEST_p1.png", size=(64, 64)):
    """Write a white PNG plus a correctly signed manifest; return (image_path, manifests_dir, manifest_path)."""
    img_dir, man_dir = tmp_path / "receipts", tmp_path / "manifests"
    img_dir.mkdir(exist_ok=True)
    man_dir.mkdir(exist_ok=True)
    path = img_dir / name
    Image.new("RGB", size, (255, 255, 255)).save(path)
    m = {"image": name, "sha256": ri.sha256_file(str(path)), "issuer": "scanner-test",
         "created": "2026-11-01T10:00:00+05:30", "model": "scan-pipeline v2.4"}
    m["signature"] = ri.sign_manifest(m, KEY)
    mp = man_dir / (os.path.splitext(name)[0] + ".manifest.json")
    mp.write_text(json.dumps(m))
    return str(path), str(man_dir), mp


# Part A
def test_correctly_signed_image_is_verified(tmp_path):
    path, man_dir, _ = make_signed(tmp_path)
    assert ri.provenance_status(path, man_dir, KEY) == "verified"


def test_one_pixel_change_makes_image_tampered(tmp_path):
    path, man_dir, _ = make_signed(tmp_path)
    img = Image.open(path).convert("RGB")
    img.putpixel((10, 10), (254, 255, 255))                    # a single pixel, a single bit
    img.save(path)
    assert ri.provenance_status(path, man_dir, KEY) == "tampered"


def test_edited_manifest_field_is_bad_signature(tmp_path):
    path, man_dir, mp = make_signed(tmp_path)
    m = json.loads(mp.read_text())
    m["issuer"] = "finance-team-upload"                        # signature no longer matches
    mp.write_text(json.dumps(m))
    assert ri.provenance_status(path, man_dir, KEY) == "bad_signature"


def test_signature_is_checked_before_the_hash(tmp_path):
    path, man_dir, mp = make_signed(tmp_path)
    m = json.loads(mp.read_text())
    m["sha256"] = "0" * 64                                     # wrong hash AND broken signature
    mp.write_text(json.dumps(m))
    assert ri.provenance_status(path, man_dir, KEY) == "bad_signature"


def test_missing_manifest_or_signature_is_unsigned(tmp_path):
    path, man_dir, mp = make_signed(tmp_path)
    m = json.loads(mp.read_text())
    del m["signature"]
    mp.write_text(json.dumps(m))
    assert ri.provenance_status(path, man_dir, KEY) == "unsigned"
    mp.unlink()
    assert ri.provenance_status(path, man_dir, KEY) == "unsigned"


def test_valid_manifest_of_another_image_is_tampered(tmp_path):
    """The R22 case: a genuinely signed manifest copied next to a different image."""
    path_a, man_dir, mp_a = make_signed(tmp_path, "R97_EXP-TEST_p1.png")
    path_b = os.path.join(os.path.dirname(path_a), "R98_EXP-TEST_p2.png")
    Image.new("RGB", (64, 64), (255, 255, 255)).save(path_b)   # identical pixels, different file
    (tmp_path / "manifests" / "R98_EXP-TEST_p2.manifest.json").write_text(mp_a.read_text())
    assert ri.provenance_status(path_b, man_dir, KEY) == "tampered"


# Part B
@pytest.mark.parametrize("change, fragment", [
    ({"total": "27.00"}, "total"),                                           # string instead of number
    ({"date": "21/11/2026"}, "date"),                                        # DD/MM/YYYY
    ({"date": "2026-02-30"}, "date"),                                        # does not exist
    ({"items": [{"desc": "x", "qty": 0, "unit_price": 1.0}]}, "qty"),        # below minimum
    ({"items": [{"desc": "x", "qty": 1.5, "unit_price": 1.0}]}, "qty"),      # not an integer
    ({"tax": True}, "tax"),                                                  # a boolean is not a number
    ({"currency": "Rs"}, "currency"),
    ({"tax": -1.0}, "tax"),
    ({"items": []}, "items"),
    ({"vendor": ""}, "vendor"),
])
def test_validator_rejects_bad_objects(change, fragment):
    errs = ri.validate(good_receipt(**change), SCHEMA)
    assert errs and any(fragment in e for e in errs)


def test_validator_accepts_good_object_and_reports_missing_field():
    assert ri.validate(good_receipt(), SCHEMA) == []
    r = good_receipt()
    del r["currency"]
    assert any("currency" in e for e in ri.validate(r, SCHEMA))


def test_parse_failures_are_reported_not_raised():
    for raw in ['{"vendor": "x"', "```json\n{}\n```", "NaN", "[1, 2]", None]:
        obj, errs = ri.parse_and_validate(raw, SCHEMA)
        assert obj is None and errs


class FakeVLM:
    """Always returns garbage, even for the repair; records calls like MockVLM."""
    def __init__(self):
        self.calls = []

    def extract(self, path, repair_errors=None):
        self.calls.append({"path": path, "repair_errors": repair_errors})
        return {"raw": "not json", "usage": {}}


def test_exactly_one_repair_call_with_nonempty_error_strings(tmp_path):
    path, man_dir, _ = make_signed(tmp_path)
    vlm = FakeVLM()
    rec = ri.process_receipt(path, vlm, SCHEMA, man_dir, KEY)
    assert len(vlm.calls) == 2 and vlm.calls[0]["repair_errors"] is None
    assert vlm.calls[1]["repair_errors"] and all(isinstance(e, str) and e for e in vlm.calls[1]["repair_errors"])
    assert rec["decision"] == "human_review" and rec["reasons"] == ["schema_invalid"]
    assert rec["repair_attempted"] and not rec["repair_succeeded"]


# Part C
def test_arithmetic_check_on_a_tiny_receipt():
    assert ri.arithmetic_problems(good_receipt()) == []                           # 2*10 + 5.5 = 25.5 ; 25.5 + 1.5 = 27
    assert ri.arithmetic_problems(good_receipt(subtotal=30.0, total=31.5)) == ["items_mismatch"]
    assert ri.arithmetic_problems(good_receipt(total=28.0)) == ["total_mismatch"]
    assert ri.arithmetic_problems(good_receipt(subtotal=30.0, total=99.0)) == ["items_mismatch", "total_mismatch"]


def test_tolerance_is_one_paisa_inclusive():
    assert ri.arithmetic_problems(good_receipt(total=27.01)) == []
    assert ri.arithmetic_problems(good_receipt(total=27.02)) == ["total_mismatch"]


def test_unsigned_receipt_is_processed_but_never_accepted(tmp_path):
    path, man_dir, mp = make_signed(tmp_path)
    mp.unlink()

    class GoodVLM:
        calls = []
        def extract(self, p, repair_errors=None):
            return {"raw": json.dumps(good_receipt())}
    rec = ri.process_receipt(path, GoodVLM(), SCHEMA, man_dir, KEY)
    assert rec["decision"] == "human_review" and rec["reasons"] == ["no_provenance"]


# real data
@pytest.fixture(scope="module")
def real(tmp_path_factory):
    if not os.path.exists(os.path.join(DATA, "receipts")):
        pytest.skip("provided data folder not found")
    intake, vlm, paths = ri.run_intake(DATA)
    return intake, vlm, paths


def test_rejected_receipts_produce_zero_vlm_calls(real):
    intake, vlm, _ = real
    rejected = {r["receipt_id"] for r in intake["records"] if r["decision"] == "rejected"}
    assert rejected == {"R05", "R16", "R20", "R22"}
    assert not rejected & {c["receipt_id"] for c in vlm.calls}
    assert all(r["vlm_calls"] == 0 for r in intake["records"] if r["decision"] == "rejected")


def test_never_a_third_call_and_repairs_carry_errors(real):
    intake, vlm, _ = real
    assert all(r["vlm_calls"] <= 2 for r in intake["records"])
    assert all(c["repair_errors"] for c in vlm.calls if c["repair"])
    s = intake["summary"]
    assert s["total_vlm_calls"] == len(vlm.calls) == sum(r["vlm_calls"] for r in intake["records"])
    assert s["decisions"] == {"accepted": 15, "human_review": 5, "rejected": 4}


def test_schema_valid_but_wrong_receipt_is_caught_by_arithmetic(real):
    rec = {r["receipt_id"]: r for r in real[0]["records"]}
    assert rec["R08"]["schema_errors"] == [] and rec["R08"]["reasons"] == ["total_mismatch"]
    assert rec["R12"]["reasons"] == ["items_mismatch"]
    assert rec["R11"]["provenance"] == "unsigned" and rec["R11"]["reasons"] == ["no_provenance"]


def test_rag_own_design_beats_raw_and_never_returns_rejected(real):
    intake, vlm, paths = real
    blocks = ri.build_block_records(paths, intake["records"], vlm)
    assert len(blocks) == 5 * 20 and not {b["receipt_id"] for b in blocks} & {"R05", "R16", "R20", "R22"}
    assert [b["receipt_id"] for b in blocks][:5] == ["R01"] * 5 and [b["unsigned"] for b in blocks if b["receipt_id"] == "R11"] == [True] * 5
    rag = ri.evaluate_rag(DATA, blocks)["configs"]
    assert rag["own"]["block_hit_at_1"] > rag["raw"]["block_hit_at_1"]
    assert rag["contextual"]["block_hit_at_3"] >= rag["raw"]["block_hit_at_3"]
    assert all(c["null_returned_rejected_in_top3"] == 0 for c in rag.values())


def test_intent_routing():
    assert ri.intent_location("GSTIN of the Decathlon store") == "top"
    assert ri.intent_location("Bill number for the stay") == "top-right"
    assert ri.intent_location("Total paid on the Ola toll receipt") == "bottom-right"
    assert ri.intent_location("How was the bill paid?") == "bottom"
    assert ri.intent_location("Silk stole and kurta bought at FabIndia") == "middle"
    assert ri.normalise_dates("bill of 8 Nov and 13 November") == "bill of 11-08 and 11-13"


# Part E
def test_lsb_roundtrip_through_png():
    key = b"k"
    bits = ri.payload_bits(key, "R09")
    assert len(bits) == 64 and bits == ri.payload_bits(key, "R09") and bits != ri.payload_bits(key, "R10")
    img = Image.new("RGB", (40, 40), (200, 120, 90))
    marked = ri.embed_lsb(img, bits)
    buf = io.BytesIO()
    marked.save(buf, format="PNG")
    buf.seek(0)
    assert ri.extract_lsb(Image.open(buf), 64) == bits


def test_embed_touches_only_the_blue_lsb_of_the_first_64_pixels():
    img = Image.new("RGB", (20, 20), (10, 20, 30))
    marked = ri.embed_lsb(img, [1] * 64)
    for n in range(400):
        x, y = n % 20, n // 20
        a, b = img.getpixel((x, y)), marked.getpixel((x, y))
        if n < 64:
            assert b[:2] == a[:2] and b[2] == (a[2] | 1)
        else:
            assert a == b


def test_watermark_report_on_provided_samples():
    if not os.path.exists(os.path.join(DATA, "watermark_samples")):
        pytest.skip("provided data folder not found")
    rep = ri.watermark_report(DATA)
    assert rep["samples"]["S1"]["verdict"] == "present" and rep["samples"]["S1"]["bit_errors"] == 0
    assert all(rep["samples"][s]["verdict"] == "absent" for s in ("S2", "S3", "S4"))
    r09 = rep["r09"]
    assert r09["bit_errors_after"]["png_roundtrip"] == 0
    assert r09["bit_errors_after"]["jpeg_q95"] == r09["carrier_pixels_changed_by_embedding"]