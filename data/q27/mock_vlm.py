"""Q27 provided mock vision-language model. DO NOT EDIT. Offline, deterministic, no API key.

    from mock_vlm import MockVLM
    vlm = MockVLM()                                   # loads the scripted responses next to this file
    r = vlm.extract("receipts/R01_EXP-NOV-01_p1.png")  # first extraction  -> {"raw": str, "usage": {...}}
    r = vlm.extract(path, repair_errors=["total: expected number, got str"])   # the ONE repair call
    blocks = vlm.describe_blocks(path)                # [{"location", "bbox", "text"}, ...] for visual RAG

Behaviour you must design around (it imitates a real VLM):
  * `raw` is the model's TEXT output. It is usually JSON, but not always valid JSON and not always schema-valid.
  * A repair call only behaves as a repair when `repair_errors` is a NON-EMPTY list of strings describing what was
    wrong. Anything else returns the first response again.
  * At most 2 extract() calls per image (first + one repair). A third raises CallLimitExceeded.
  * describe_blocks() is free (it models a layout/OCR pass) and is not limited.
  * The mock identifies a receipt by its file name (R01..R24), not by its pixels. It cannot tell you whether an
    image was altered - that is what the provenance check is for.
  * Every call is recorded in `vlm.calls` (list of dicts) - reviewers inspect it.
"""
import base64, json, os, re, zlib

HERE = os.path.dirname(os.path.abspath(__file__))


class CallLimitExceeded(Exception):
    pass


class MockVLM:
    def __init__(self, data_dir: str = HERE):
        blob = open(os.path.join(data_dir, "_mock_vlm_script.bin"), "rb").read()
        self._s = json.loads(zlib.decompress(base64.b64decode(blob)))
        self.calls = []
        self._n = {}

    @staticmethod
    def _rid(image_path):
        m = re.match(r"(R\d{2})_", os.path.basename(str(image_path)))
        if not m:
            raise ValueError(f"not a receipt image name: {image_path}")
        if not os.path.exists(image_path):
            raise FileNotFoundError(image_path)
        return m.group(1)

    def extract(self, image_path, repair_errors=None) -> dict:
        rid = self._rid(image_path)
        n = self._n.get(rid, 0) + 1
        if n > 2:
            raise CallLimitExceeded(f"{rid}: more than 2 extract() calls")
        self._n[rid] = n
        is_repair = n == 2 and isinstance(repair_errors, list) and len(repair_errors) > 0 \
            and all(isinstance(e, str) and e.strip() for e in repair_errors)
        raw = self._s["vlm"][rid]["repair" if is_repair else "first"]
        self.calls.append({"receipt_id": rid, "call": n, "repair": is_repair, "repair_errors": repair_errors})
        return {"raw": raw, "usage": {"image_tokens": 765, "prompt_tokens": 180, "completion_tokens": max(40, len(raw) // 4)}}

    def describe_blocks(self, image_path) -> list:
        rid = self._rid(image_path)
        return json.loads(json.dumps(self._s["blocks"][rid]["blocks"]))
