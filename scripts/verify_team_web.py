"""Verify team mode, member isolation and bounded retrieval records."""

from io import BytesIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
state = TemporaryDirectory()
os.environ["METAEYE_WEB_STATE"] = state.name
os.environ["METAEYE_TEAM_MODE"] = "1"
os.environ.pop("METAEYE_PUBLIC_HOST", None)

from webapp.server import TEAM, app


def sign_in(client, username):
    response = client.post("/api/team/login", json={"username": username, "password": username})
    assert response.status_code == 200, response.text


def image_bytes():
    handle = BytesIO()
    Image.new("RGB", (60, 120), "gray").save(handle, "PNG")
    return handle.getvalue()


class TeamWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.accounts = TEAM.seed((f"测试成员 {i}", f"fixture-{i}", f"fixture-{i}") for i in range(5))
        cls.first = TestClient(app)
        cls.second = TestClient(app)
        sign_in(cls.first, cls.accounts[0][1])
        sign_in(cls.second, cls.accounts[1][1])

    def test_01_sign_in_and_sign_out(self):
        client = TestClient(app)
        self.assertEqual(client.get("/", follow_redirects=False).headers["location"], "/login")
        self.assertEqual(client.get("/login").status_code, 200)
        self.assertEqual(client.get("/api/status").status_code, 401)
        self.assertEqual(client.post("/api/team/login", json={"username": self.accounts[2][1], "password": "wrong"}).status_code, 401)
        sign_in(client, self.accounts[2][1])
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.post("/api/team/logout").status_code, 204)
        self.assertEqual(client.get("/api/status").status_code, 401)

    def test_02_member_training_and_gallery_isolation(self):
        upload = self.first.post("/api/training/files", files={"file": ("example.zip", b"test bytes")})
        self.assertEqual(upload.status_code, 201, upload.text)
        item = upload.json()
        self.assertEqual(self.first.get("/api/training/files/" + item["id"]).content, b"test bytes")
        self.assertEqual(self.second.get("/api/training/files/" + item["id"]).status_code, 404)
        self.assertEqual(self.second.get("/api/training/files").json()["items"], [])
        photo = self.first.post("/api/images", data={"modality": "visible", "in_gallery": "true"},
                                files={"file": ("example.png", image_bytes(), "image/png")})
        self.assertEqual(photo.status_code, 200, photo.text)
        photo = photo.json()
        self.assertEqual(self.second.get(photo["url"]).status_code, 404)
        self.assertEqual(self.second.get("/api/gallery?source=local&modality=visible").json()["total"], 0)

    def test_03_record_retention_and_failed_queries(self):
        photo = self.first.post("/api/images", data={"modality": "visible"},
                                files={"file": ("query.png", image_bytes(), "image/png")}).json()
        for _ in range(91):
            response = self.first.post("/api/search", json={"query_id": photo["id"], "model_ids": ["missing"]})
            self.assertEqual(response.status_code, 409, response.text)
        records = self.first.get("/api/records").json()
        self.assertEqual(records["limit"], 90)
        self.assertEqual(len(records["items"]), 90)
        self.assertTrue(all(item["status"] == "failed" and item["type"] == "query" for item in records["items"]))
        self.assertEqual(self.second.get("/api/records").json()["items"], [])
        self.assertEqual(len(self.first.get("/api/export/json").json()["records"]), 90)
        self.assertIn("失败", self.first.get("/api/export/csv").text)

    def test_04_profiles_and_shared_messages(self):
        profile = self.first.get("/api/team/me").json()
        self.assertEqual(len(profile["members"]), 5)
        self.assertTrue(next(member for member in profile["members"] if member["id"] == profile["id"])["online"])
        update = self.first.post("/api/team/profile", data={"name": "测试成员"},
                                 files={"avatar": ("avatar.png", image_bytes(), "image/png")})
        self.assertEqual(update.status_code, 200, update.text)
        profile = self.second.get("/api/team/me").json()
        member = next(member for member in profile["members"] if member["name"] == "测试成员")
        self.assertEqual(self.second.get(member["avatar"]).headers["content-type"], "image/jpeg")
        posted = self.first.post("/api/team/messages", json={"text": "团队联调留言"})
        self.assertEqual(posted.status_code, 201, posted.text)
        self.assertEqual(self.second.get("/api/team/messages").json()["items"][-1], posted.json())
        self.assertEqual(TestClient(app).get("/api/team/messages").status_code, 401)

    def test_05_change_password_keeps_only_current_session(self):
        username = self.accounts[3][1]
        primary = TestClient(app)
        other_session = TestClient(app)
        sign_in(primary, username)
        sign_in(other_session, username)
        self.assertEqual(primary.get("/api/team/me").json()["username"], username)
        self.assertNotIn("username", primary.get("/api/team/me").json()["members"][0])
        changed = {"current_password": username, "new_password": "verification-only-93"}
        self.assertEqual(primary.post("/api/team/password", json=changed | {"current_password": "wrong"}).status_code, 400)
        self.assertEqual(primary.post("/api/team/password", json=changed | {"new_password": username}).status_code, 422)
        self.assertEqual(primary.post("/api/team/password", json=changed).status_code, 204)
        self.assertEqual(primary.get("/api/team/me").status_code, 200)
        self.assertEqual(other_session.get("/api/team/me").status_code, 401)
        new_session = TestClient(app)
        payload = {"username": username, "password": username}
        self.assertEqual(new_session.post("/api/team/login", json=payload).status_code, 401)
        self.assertEqual(new_session.post("/api/team/login", json=payload | {"password": changed["new_password"]}).status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
