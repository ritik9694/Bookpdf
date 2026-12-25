import unittest
from unittest.mock import patch
from urllib.parse import unquote

import studio_provider_adapters as adapters


class FakeResponse:
    def __init__(self, payload=None, status_code=200):
        self.payload = payload or {}
        self.status_code = status_code

    def json(self):
        return self.payload


class FakeVidyagramSession:
    def __init__(self):
        self.headers = {"Authorization": "Bearer test-token"}
        self.folder_params = []
        self.playback_calls = []

    def post(self, url, json=None, **kwargs):
        if url.endswith("/courses/by-id-2"):
            assert json == {"userId": "user-42", "id": "course-1"}
            return FakeResponse({"ok": True, "data": {"title": "Vidyagram Demo"}})
        raise AssertionError("Unexpected POST: " + url)

    def get(self, url, params=None, **kwargs):
        params = params or {}
        if url.endswith("/courses/course-1/folder"):
            self.folder_params.append(dict(params))
            path = params.get("path", "[]")
            if path == "[]":
                return FakeResponse({"ok": True, "data": {
                    "classes": [{
                        "classId": "class-root",
                        "title": "Introduction",
                        "pdfUrl": "https://cdn.example.test/intro.pdf?sig=valid",
                    }],
                    "folders": [{"name": "Mathematics", "position": 1}],
                }})
            if path == '["Mathematics"]':
                return FakeResponse({"ok": True, "data": {
                    "classes": [{
                        "classId": "class-maths",
                        "title": "Algebra Lecture",
                    }],
                    "folders": [],
                }})
            raise AssertionError("Unexpected folder path: " + str(path))
        if url.endswith("/classes/class-root/playback"):
            self.playback_calls.append("class-root")
            return FakeResponse({"ok": True, "data": {
                "url": "https://media.example.test/root/master.m3u8?token=one"
            }})
        if url.endswith("/classes/class-maths/playback"):
            self.playback_calls.append("class-maths")
            return FakeResponse({"ok": True, "data": {
                "url": "https://media.example.test/maths/lesson.mp4?token=two"
            }})
        raise AssertionError("Unexpected GET: " + url)


class VidyagramAdapterTests(unittest.TestCase):
    def test_bearer_login_preserves_explicit_user_id(self):
        class TokenSession:
            def __init__(self):
                self.headers = {}
        with patch.object(adapters.cloudscraper, "create_scraper", TokenSession):
            result = adapters.login("vidyagram", token="Bearer test-token",
                                    user_id="explicit-user-9")
        row = adapters._get(result["session_id"])
        self.assertEqual(row.slug, "vidyagram")
        self.assertEqual(row.kind, "appx_universal")
        self.assertEqual(row.user_id, "explicit-user-9")
        self.assertEqual(row.token, "test-token")
        self.assertEqual(row.http.headers.get("Authorization"), "test-token")
        self.assertEqual({k.lower(): v for k, v in row.http.headers.items()}.get("user-id"), "explicit-user-9")
        self.assertEqual(row.extra["base"], "https://vidyabiharapi.teachx.in")
        adapters._SESSIONS.pop(result["session_id"], None)

    def test_login_uses_only_original_endpoint_and_reports_safe_500(self):
        class ErrorResponse:
            status_code = 500
            def json(self):
                return {"message": "Internal Server Error"}

        class ErrorSession:
            def __init__(self):
                self.headers = {}
                self.calls = []
            def post(self, url, data=None, headers=None, **kwargs):
                self.calls.append((url, dict(data or {}), dict(headers or {})))
                return ErrorResponse()

        fake = ErrorSession()
        with patch.object(adapters.cloudscraper, "create_scraper", lambda: fake):
            with self.assertRaisesRegex(ValueError, r"Vidyagram login failed \(HTTP 500\)"):
                adapters.login("vidyagram", username="8115597456",
                               password="8115597456")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][0],
                         "https://vidyabiharapi.teachx.in/post/userLogin")
        self.assertEqual(fake.calls[0][1], {
            "email": "8115597456", "password": "8115597456"
        })
        self.assertEqual(fake.calls[0][2].get("Content-Type"),
                         "application/x-www-form-urlencoded")

    def test_authenticated_course_folder_traversal_and_playback_resolution(self):
        http = FakeVidyagramSession()
        row = adapters.ProviderSession(
            slug="vidyagram",
            kind="vidyagram",
            http=http,
            user_id="user-42",
            token="test-token",
            extra={"catalog": []},
        )
        result = adapters._vidyagram_path_extract(
            row, "course-1", {"id": "course-1", "name": "Catalog title"}
        )

        self.assertEqual(result["batch"]["name"], "Vidyagram Demo")
        videos = [item for item in result["items"] if item["type"] == "video"]
        pdfs = [item for item in result["items"] if item["type"] == "pdf"]
        self.assertEqual(len(videos), 2)
        self.assertEqual(len(pdfs), 1)
        self.assertTrue(any(item["url"].endswith("master.m3u8?token=one")
                            for item in videos))
        self.assertTrue(any(item["url"].endswith("lesson.mp4?token=two")
                            for item in videos))
        self.assertEqual(pdfs[0]["url"],
                         "https://cdn.example.test/intro.pdf?sig=valid")
        self.assertEqual(http.playback_calls, ["class-root", "class-maths"])
        self.assertEqual(len(http.folder_params), 2)
        self.assertEqual(http.folder_params[0]["userId"], "user-42")
        self.assertEqual(http.folder_params[1]["path"], '["Mathematics"]')
        self.assertFalse(result["warnings"])


if __name__ == "__main__":
    unittest.main()
