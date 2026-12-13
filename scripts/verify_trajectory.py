"""Verify trajectory routing, time filtering, deduplication, review and account boundaries."""

from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
state = TemporaryDirectory()
os.environ["METAEYE_WEB_STATE"] = state.name
os.environ["METAEYE_TEAM_MODE"] = "1"
os.environ.pop("METAEYE_PUBLIC_HOST", None)

from webapp import server
from webapp.trajectory import create_router


PREFIX = "/api/trajectory"
MODEL_BYTES = b"test only"
MODEL_HASH = hashlib.sha256(MODEL_BYTES).hexdigest()
START = "2026-12-05T15:00:00+08:00"
END = "2026-12-05T15:01:00+08:00"
VECTOR = np.eye(1, 768, dtype=np.float32)[0]


def picture():
    content = BytesIO()
    Image.new("RGB", (96, 144), "gray").save(content, "JPEG")
    return content.getvalue()


def package(camera, modality, key, segments, checksum=MODEL_HASH):
    content = BytesIO()
    tracks = []
    with ZipFile(content, "w") as output:
        for index, (start, end) in enumerate(segments):
            image = f"tracks/{index}.jpg"
            output.writestr(image, picture())
            tracks.append({"start": start, "end": end, "snapshot": (start + end) / 2,
                           "image": image, "embedding": VECTOR.tolist()})
        output.writestr("manifest.json", json.dumps(
            {"version": 1, "id": key * 64, "camera": camera, "modality": modality, "source_name": f"{camera}.mp4",
             "model_sha256": checksum, "start": START, "duration": 30, "tracks": tracks}))
    return content.getvalue()


class TrajectoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.encoder = Path(state.name) / "encoder"
        cls.encoder.mkdir()
        (cls.encoder / "inference.json").write_text(json.dumps({"model_sha256": MODEL_HASH}))
        (cls.encoder / "inference.onnx").write_bytes(MODEL_BYTES)
        models = [
            {"ready": True, "id": "test-cpu", "backend": "onnx", "name": "Fixture", "stage": "Testing",
             "run_path": cls.encoder}
        ]
        cls.app = FastAPI()
        cls.app.middleware("http")(server.local_boundary)
        cls.app.include_router(server.TEAM.router)
        cls.app.include_router(create_router(server.workspace, lambda: models, lambda entry, path: VECTOR))
        server.TEAM.seed([("Fixture A", "fixture-a", "verification-a"), ("Fixture B", "fixture-b", "verification-b")])
        cls.owner, cls.other = TestClient(cls.app), TestClient(cls.app)
        for client, user in [(cls.owner, "a"), (cls.other, "b")]:
            response = client.post("/api/team/login", json={"username": f"fixture-{user}", "password": f"verification-{user}"})
            assert response.status_code == 200, response.text

    def upload(self, key, camera, modality, segments, checksum=MODEL_HASH):
        return self.owner.post(PREFIX + "/bundles",
                               files={"file": (f"{camera}.zip", package(camera, modality, key, segments, checksum))})

    def search(self, scope="all", start=START, end=END):
        response = self.owner.post(PREFIX + "/search", data={
            "model": "test-cpu", "start": start, "end": end, "modality": "visible", "scope": scope,
        }, files={"file": ("fixture.jpg", picture())})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_trajectory_workflow(self):
        self.assertEqual(TestClient(self.app).get(PREFIX + "/setup").status_code, 401)
        self.assertEqual(self.owner.get(PREFIX + "/models/test-cpu/inference.json").status_code, 200)
        response = self.owner.post(PREFIX + "/plan", files={"file": ("plan.jpg", picture())})
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(self.other.get(PREFIX + "/plan").status_code, 404)

        for camera, mode, x in [("CAM-A", "visible", 0.2), ("CAM-B", "thermal", 0.8)]:
            response = self.owner.put(PREFIX + "/cameras",
                                      json={"id": camera, "modality": mode, "name": camera, "x": x, "y": 0.4})
            self.assertEqual(response.status_code, 200, response.text)
        response = self.owner.put(PREFIX + "/links", json={"source": "CAM-A", "target": "CAM-B",
                                                           "min_seconds": 5, "max_seconds": 12, "bidirectional": False})
        self.assertEqual(response.status_code, 200, response.text)
        a = self.upload("1", "CAM-A", "visible", [(2, 4)])
        self.assertEqual(a.status_code, 201, a.text)
        self.assertTrue(self.upload("1", "CAM-A", "visible", [(2, 4)]).json()["duplicate"])
        self.assertEqual(self.upload("3", "CAM-B", "thermal", [(12, 14)], checksum="b" * 64).status_code, 409)
        b = self.upload("2", "CAM-B", "thermal", [(6, 8), (12, 14)])
        self.assertEqual(b.status_code, 201, b.text)
        self.assertEqual(self.other.get(PREFIX + "/setup").json()["bundles"], [])

        result = self.search()
        route = [a.json()["id"] + "-0", b.json()["id"] + "-1"]
        self.assertEqual(result["route"], route)
        self.assertEqual(result["searched"], 3)
        self.assertEqual(len(result["coverage"]), 2)
        self.assertEqual(result["candidates"][-1]["offset"], 13)
        self.assertEqual(self.search("cross")["searched"], 2)
        self.assertEqual(self.search(start="2026-12-05T15:02:00+08:00", end="2026-12-05T15:03:00+08:00")["searched"], 0)

        url = PREFIX + "/queries/" + result["id"]
        evidence = PREFIX + "/tracks/" + route[1] + "/image"
        self.assertEqual(self.owner.get(evidence).headers["content-type"], "image/jpeg")
        self.assertEqual(self.other.get(evidence).status_code, 404)
        self.assertEqual(self.owner.get(url + "/image").status_code, 200)
        self.assertEqual(self.other.get(url).status_code, 404)
        self.assertEqual(self.other.get(url + "/image").status_code, 404)
        response = self.owner.post(url + "/review", json={"track": route[1], "decision": "rejected"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(route[1], response.json()["route"])
        self.assertEqual(self.owner.get(url).json()["reviews"][route[1]], "rejected")
        self.assertEqual(self.other.get(PREFIX + "/queries").json()["items"], [])
        for _ in range(89):
            self.search(start="2026-12-05T15:02:00+08:00", end="2026-12-05T15:03:00+08:00")
        self.assertEqual(len(self.owner.get(PREFIX + "/queries").json()["items"]), 90)
        self.assertEqual(self.owner.get(url).status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
