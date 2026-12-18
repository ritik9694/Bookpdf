import base64
import os
import tempfile
import unittest

os.environ["STUDIO_ADMIN_TOKEN"] = "test-admin-secret"

import studio_api
from fastapi.testclient import TestClient
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad


class StudioApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        studio_api.STORE = __import__("pathlib").Path(self.temp.name) / "providers.json"
        self.client = TestClient(studio_api.app)
        self.auth = {"Authorization": "Bearer test-admin-secret"}

    def tearDown(self):
        self.temp.cleanup()

    def test_seed_registry_and_admin_crud(self):
        initial = self.client.get("/api/providers")
        self.assertEqual(initial.status_code, 200)
        self.assertGreaterEqual(len(initial.json()["providers"]), 1)

        payload = {
            "name": "Quantum Academy",
            "slug": "quantum-academy",
            "adapter": "custom_rest",
            "base_url": "https://api.example.in",
            "login_path": "/login",
            "batches_path": "/batches",
            "contents_path": "/contents",
            "auth_mode": "login_token",
            "resource_types": ["video", "pdf"],
            "notes": "Integration test"
        }
        denied = self.client.post("/api/providers", json=payload)
        self.assertEqual(denied.status_code, 401)

        created = self.client.post("/api/providers", json=payload, headers=self.auth)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["provider"]["status"], "configuration_only")

        duplicate = self.client.post("/api/providers", json=payload, headers=self.auth)
        self.assertEqual(duplicate.status_code, 409)

        deleted = self.client.delete("/api/providers/quantum-academy", headers=self.auth)
        self.assertEqual(deleted.status_code, 200)

    def test_mgconcept_decode_endpoint(self):
        key = b"638udh3829162018"
        iv = b"0123456789abcdef"
        cipher = AES.new(key, AES.MODE_CBC, iv)
        ciphertext = cipher.encrypt(pad(b"https://cdn.example.in/video.m3u8", AES.block_size))
        payload = base64.b64encode(ciphertext).decode() + ":" + base64.b64encode(iv).decode()
        response = self.client.post("/api/decode/mgconcept", json={"payload": payload})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["decoded"], "https://cdn.example.in/video.m3u8")


if __name__ == "__main__":
    unittest.main()
