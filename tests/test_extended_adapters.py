import unittest
from unittest.mock import patch

import studio_extended_adapters
import studio_provider_adapters


class FakeResponse:
    status_code = 200
    def __init__(self, payload): self.payload = payload
    def json(self): return self.payload


class MoodleSession:
    def __init__(self):
        self.headers = {}
        self.calls = []
    def post(self, url, data=None, timeout=None):
        self.calls.append((url, dict(data or {})))
        if url.endswith("/login/token.php"):
            return FakeResponse({"token": "moodle-test-token"})
        if data.get("wsfunction") == "core_enrol_get_users_courses":
            return FakeResponse([{"id": 23, "fullname": "Demo Moodle Course"}])
        if data.get("wsfunction") == "core_course_get_contents":
            return FakeResponse([{"name": "Week 1", "modules": [
                {"name": "Lesson 1", "contents": [
                    {"filename": "lecture.mp4", "fileurl": "https://lms.example.in/webservice/pluginfile.php/1/video.mp4"},
                    {"filename": "notes.pdf", "fileurl": "https://lms.example.in/webservice/pluginfile.php/2/notes.pdf"}
                ]}
            ]}])
        raise AssertionError(data)


class KgsSession:
    def __init__(self):
        self.headers = {}
    def get(self, url, params=None, timeout=None):
        if url.endswith("/cms/all-courses"):
            return FakeResponse({"data": [{"id": 91, "title": "KGS Demo"}]})
        if url.endswith("/v1/courses/91"):
            return FakeResponse({"data": {"title": "KGS Demo", "video_url": "https://cdn.example.in/kgs.m3u8",
                                          "pdf_url": "https://cdn.example.in/notes.pdf"}})
        raise AssertionError(url)


class ExtendedAdapterTests(unittest.TestCase):
    def tearDown(self):
        for sid in list(studio_provider_adapters._SESSIONS):
            if sid.startswith(""):
                studio_provider_adapters.logout(sid)

    def test_moodle_login_course_list_and_file_extraction(self):
        fake = MoodleSession()
        with patch.object(studio_extended_adapters.requests, "Session", lambda: fake):
            login = studio_provider_adapters.login("moodle", username="student",
                password="test-password", provider_config={"base_url": "https://lms.example.in"})
            sid = login["session_id"]
            self.assertEqual(fake.calls[0][0], "https://lms.example.in/login/token.php")
            batches = studio_provider_adapters.batches(sid)
            self.assertEqual(batches, [{"id": "23", "name": "Demo Moodle Course"}])
            result = studio_provider_adapters.extract(sid, "23")
            self.assertEqual(result["count"], 2)
            self.assertIn("token=moodle-test-token", result["items"][0]["url"])
            self.assertEqual({x["type"] for x in result["items"]}, {"video", "pdf"})

    def test_moodle_existing_token_does_not_send_password(self):
        fake = MoodleSession()
        with patch.object(studio_extended_adapters.requests, "Session", lambda: fake):
            login = studio_provider_adapters.login("moodle", token="already-issued",
                provider_config={"base_url": "https://lms.example.in"})
            self.assertEqual(fake.calls, [])
            self.assertEqual(studio_provider_adapters._get(login["session_id"]).token, "already-issued")

    def test_kgs_public_catalog_and_course_manifest(self):
        fake = KgsSession()
        with patch.object(studio_extended_adapters.requests, "Session", lambda: fake):
            login = studio_provider_adapters.login("kgs", provider_config={})
            sid = login["session_id"]
            self.assertEqual(studio_provider_adapters.batches(sid),
                             [{"id": "91", "name": "KGS Demo"}])
            result = studio_provider_adapters.extract(sid, "91")
            self.assertEqual(result["title"], "KGS Demo")
            self.assertEqual({x["type"] for x in result["items"]}, {"video", "pdf"})


if __name__ == "__main__":
    unittest.main()
