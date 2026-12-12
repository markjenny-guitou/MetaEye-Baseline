"""HTTP workflow checks using an isolated local state directory; no training."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
TEMP = tempfile.TemporaryDirectory(prefix="metaeye-web-check-")
os.environ["METAEYE_WEB_STATE"] = TEMP.name

from fastapi.testclient import TestClient
from PIL import Image
from webapp import server


class WebWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(server.app)

    def upload(self, modality="visible", gallery=False, label="验证图像"):
        buffer = io.BytesIO()
        Image.new("RGB", (32, 64), (74, 93, 110)).save(buffer, format="PNG")
        response = self.client.post("/api/images", data={"modality": modality, "in_gallery": str(gallery).lower(), "label": label}, files={"file": ("person.png", buffer.getvalue(), "image/png")})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_01_page_and_real_status(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn("玄瞳 MetaEye", self.client.get("/").text)
        status = self.client.get("/api/status").json()
        self.assertFalse(status["automatic_detection"])
        self.assertTrue(any(model["id"] == "rahsm" for model in status["models"]))
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)

    def test_02_upload_is_not_implicitly_gallery(self):
        item = self.upload()
        image = self.client.get(item["url"])
        self.assertEqual(image.headers["content-type"], "image/jpeg")
        self.assertTrue(Image.open(io.BytesIO(image.content)).size[0] > 0)
        self.assertEqual(self.client.get("/api/gallery?source=local&modality=visible").json()["total"], 0)
        self.assertEqual(self.client.post(f"/api/gallery/{item['id']}").status_code, 200)
        self.assertEqual(self.client.get("/api/gallery?source=local&modality=visible").json()["total"], 1)

    def test_03_rejects_bad_images_and_modality(self):
        for modality, content in (("visible", b"not an image"), ("invented", b"not an image")):
            response = self.client.post("/api/images", data={"modality": modality}, files={"file": ("bad.png", content, "image/png")})
            self.assertEqual(response.status_code, 422)
        oversized = self.client.post("/api/images", data={"modality": "visible"}, files={"file": ("big.png", b"x" * (server.MAX_UPLOAD + 1), "image/png")})
        self.assertEqual(oversized.status_code, 413)

    def test_04_local_origin_boundary_and_ids(self):
        self.assertEqual(self.client.post("/api/gallery/unknown", headers={"origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.client.get("/api/status", headers={"host": "other.example"}).status_code, 403)
        self.assertEqual(self.client.get("/api/image/not-a-real-image").status_code, 404)
        self.assertEqual(self.client.get("/api/gallery?modality=invalid").status_code, 422)

    def test_05_unavailable_model_never_returns_demo_ranking(self):
        item = self.upload()
        response = self.client.post("/api/search", json={"query_id": item["id"], "model_ids": ["unknown"]})
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("outputs", response.json())

    def test_06_search_review_and_export_roundtrip(self):
        query, candidate = self.upload(label="=formula"), self.upload("thermal", True)
        original_engine, original_models = server.engine, server.models

        class FixtureEngine:
            lock = threading.Lock()

            def search(self, query, entry, source, top_k, device="auto"):
                return {"model_id": entry["id"], "model_name": "测试夹具模型", "stage": "HTTP 业务验证",
                        "checkpoint_sha256": "a" * 64, "epoch": 0, "gallery_size": 1,
                        "gallery_signature": "b" * 64, "device": "fixture",
                        "results": [candidate | {"rank": 1, "score": 0.5}],
                        "timing": {"feature_ms": 1, "ranking_ms": 1, "total_ms": 2}}

        try:
            server.engine = FixtureEngine()
            server.models = lambda: [{"id": "fixture", "name": "测试夹具模型", "ready": True}]
            response = self.client.post("/api/search", json={"query_id": query["id"], "model_ids": ["fixture"], "gallery": "local"})
            self.assertEqual(response.status_code, 200, response.text)
            record = response.json()
            self.assertEqual(record["target_modality"], "thermal")
            self.assertEqual(self.client.patch(f"/api/records/{record['id']}/review", json={"decision": "candidate", "image_id": "unknown"}).status_code, 422)
            reviewed = self.client.patch(f"/api/records/{record['id']}/review", json={"decision": "candidate", "image_id": candidate["id"]})
            self.assertEqual(reviewed.json()["review"]["image_id"], candidate["id"])
            records = self.client.get("/api/records").json()["items"]
            self.assertEqual(records[0]["id"], record["id"])
            self.assertEqual(self.client.get("/api/export/json").json()["records"][0]["review"]["decision"], "candidate")
            exported = self.client.get("/api/export/csv")
            self.assertTrue(exported.content.startswith(b"\xef\xbb\xbf"))
            self.assertIn("'=formula", exported.content.decode("utf-8-sig"))
        finally:
            server.engine, server.models = original_engine, original_models

    def test_07_actual_log_metadata(self):
        response = self.client.get("/api/diagnostics")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["verification"]["real_regdb_training_in_this_verification"])


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        TEMP.cleanup()
