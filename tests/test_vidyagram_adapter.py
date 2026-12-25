import base64
import unittest
from unittest.mock import patch

import studio_provider_adapters as adapters


class FakeResponse:
    def __init__(self, payload=None, status_code=200):
        self.payload = payload or {}
        self.status_code = status_code

    def json(self):
        return self.payload


class FakeVidyagramHTTP:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def post(self, url, json=None, **kwargs):
        self.calls.append(("POST", url, json))
        if url.endswith("/api/users/login") or url.endswith("/api/users/mobile-login"):
            return FakeResponse({
                "data": {
                    "token": "test-jwt",
                    "user": {"_id": "user-42"}
                }
            })
        raise AssertionError("Unexpected POST: " + url)

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url.endswith("/api/courses/active"):
            return FakeResponse({"data": [
                {"_id": "batch-1", "name": "Vidyagram Demo Batch"}
            ]})
        if url.endswith("/api/course-folders/batch-1"):
            return FakeResponse({"data": [
                {
                    "title": "Algebra Lecture",
                    "video_url": "https://cdn.example.test/algebra/master.m3u8?sig=valid"
                },
                {
                    "title": "Algebra Notes",
                    "pdf_url": "https://cdn.example.test/algebra/notes.pdf?sig=valid"
                }
            ]})
        if url.endswith("/api/ebooks/all"):
            return FakeResponse({"data": [
                {
                    "title": "Current Affairs E-Book",
                    "pdf_url": "https://cdn.example.test/books/current-affairs.pdf?sig=valid"
                }
            ]})
        raise AssertionError("Unexpected GET: " + url)


class VidyagramAdapterTests(unittest.TestCase):
    def test_email_login_uses_backend_json_api_and_stores_bearer_session(self):
        http = FakeVidyagramHTTP()
        with patch.object(adapters.requests, "Session", lambda: http):
            result = adapters.login(
                "vidyagram", username="student@example.test", password="test-password"
            )

        row = adapters._get(result["session_id"])
        self.assertEqual(row.slug, "vidyagram")
        self.assertEqual(row.kind, "vidyagram")
        self.assertEqual(row.user_id, "user-42")
        self.assertEqual(row.token, "test-jwt")
        self.assertEqual(row.http.headers.get("Authorization"), "Bearer test-jwt")
        self.assertTrue(http.calls[0][1].endswith("/api/users/login"))
        self.assertEqual(http.calls[0][2], {"email": "student@example.test", "password": "test-password"})
        self.assertEqual(http.headers.get("Origin"), "https://www.vidyagram.online")
        self.assertEqual(http.headers.get("Referer"), "https://www.vidyagram.online/")
        self.assertEqual(http.headers.get("Content-Type"), "application/json")
        adapters._SESSIONS.pop(result["session_id"], None)

    def test_numeric_id_password_login_uses_password_endpoint_not_otp_endpoint(self):
        http = FakeVidyagramHTTP()
        with patch.object(adapters.requests, "Session", lambda: http):
            result = adapters.login(
                "vidyagram", username="9876543210", password="test-password"
            )
        self.assertTrue(http.calls[0][1].endswith("/api/users/login"))
        self.assertNotIn("/api/users/mobile-login", http.calls[0][1])
        self.assertEqual(http.calls[0][2], {"email": "9876543210", "password": "test-password"})
        self.assertEqual(adapters._get(result["session_id"]).kind, "vidyagram")
        adapters._SESSIONS.pop(result["session_id"], None)

    def test_compact_id_password_login_uses_password_endpoint(self):
        http = FakeVidyagramHTTP()
        with patch.object(adapters.requests, "Session", lambda: http):
            result = adapters.login(
                "vidyagram", username="9876543210*test-password"
            )
        self.assertTrue(http.calls[0][1].endswith("/api/users/login"))
        self.assertEqual(http.calls[0][2], {"email": "9876543210", "password": "test-password"})
        adapters._SESSIONS.pop(result["session_id"], None)

    def test_mobile_login_surfaces_safe_backend_error_detail(self):
        class RejectingHTTP(FakeVidyagramHTTP):
            def post(self, url, json=None, **kwargs):
                self.calls.append(("POST", url, json))
                return FakeResponse({"message": "Mobile number is not registered"}, status_code=400)

        http = RejectingHTTP()
        with patch.object(adapters.requests, "Session", lambda: http):
            with self.assertRaisesRegex(ValueError, "Vidyagram login failed \\(HTTP 400\\): Mobile number is not registered"):
                adapters.login(
                    "vidyagram", username="9876543210", password="test-password"
                )

    def test_mobile_login_surfaces_field_validation_errors(self):
        class RejectingHTTP(FakeVidyagramHTTP):
            def post(self, url, json=None, **kwargs):
                self.calls.append(("POST", url, json))
                return FakeResponse({
                    "message": "Validation failed",
                    "errors": {"phoneNumber": ["phoneNumber is required"]}
                }, status_code=400)

        http = RejectingHTTP()
        with patch.object(adapters.requests, "Session", lambda: http):
            with self.assertRaisesRegex(ValueError, "phoneNumber: phoneNumber is required"):
                adapters.login(
                    "vidyagram", username="9876543210", password="test-password"
                )

    def test_active_catalog_includes_ebooks_pack(self):
        http = FakeVidyagramHTTP()
        row = adapters.ProviderSession(
            slug="vidyagram", kind="vidyagram", http=http,
            user_id="user-42", token="test-jwt", extra={}
        )
        result = adapters._vidyagram_catalog(row)
        self.assertEqual(result[0], {
            "id": "batch-1", "name": "Vidyagram Demo Batch"
        })
        self.assertTrue(any(x["id"] == "VG-EBOOKS-PACK" for x in result))

    def test_original_course_folder_and_class_playback_flow(self):
        class PathHTTP(FakeVidyagramHTTP):
            def post(self, url, json=None, **kwargs):
                self.calls.append(("POST", url, json))
                if url.endswith("/api/courses/by-id-2"):
                    return FakeResponse({"data": {"title": "Aditya Maths Batch"}})
                raise AssertionError("Unexpected POST: " + url)

            def get(self, url, params=None, **kwargs):
                self.calls.append(("GET", url, {"params": params}))
                if url.endswith("/api/courses/batch-1/folder"):
                    path = (params or {}).get("path")
                    if path:
                        return FakeResponse({"data": {"classes": [{
                            "classId": "class-2", "title": "Ratio Lecture",
                            "pdfUrl": "https://cdn.example.test/ratio-notes.pdf"
                        }]}})
                    return FakeResponse({"data": {"classes": [{
                        "classId": "class-1", "title": "Number System",
                        "pdfUrl": "https://cdn.example.test/number-notes.pdf"
                    }], "folders": [{"name": "Arithmetic"}]}})
                if url.endswith("/api/classes/class-1/playback"):
                    return FakeResponse({"data": {"url": "https://cdn.example.test/number/master.m3u8?sig=one"}})
                if url.endswith("/api/classes/class-2/playback"):
                    return FakeResponse({"data": {"url": "https://cdn.example.test/ratio/master.m3u8?sig=two"}})
                raise AssertionError("Unexpected GET: " + url)

        http = PathHTTP()
        row = adapters.ProviderSession(
            slug="vidyagram", kind="vidyagram", http=http,
            user_id="user-42", token="test-jwt",
            extra={"catalog": [{"_id": "batch-1", "name": "Vidyagram Demo Batch"}]}
        )
        result = adapters._vidyagram_path_extract(row, "batch-1", row.extra["catalog"][0])
        self.assertEqual(result["batch"]["name"], "Aditya Maths Batch")
        self.assertEqual(len([x for x in result["items"] if x["type"] == "video"]), 2)
        self.assertEqual(len([x for x in result["items"] if x["type"] == "pdf"]), 2)
        self.assertTrue(any(call[1].endswith("/api/courses/batch-1/folder") for call in http.calls))
        self.assertTrue(any(call[1].endswith("/api/classes/class-1/playback") for call in http.calls))

    def test_signed_bunny_path_url_and_base64_pdf_are_preserved(self):
        signed_hls = "https://vidyagram-recorded.b-cdn.net/bcdn_token=provider-issued&expires=9999999999&token_path=%2F781%2Fcourse%2Fhls%2F/781/course/hls/master.m3u8"

        class SignedHTTP(FakeVidyagramHTTP):
            def post(self, url, json=None, **kwargs):
                self.calls.append(("POST", url, json))
                if url.endswith("/api/courses/by-id-2"):
                    return FakeResponse({"data": {"title": "Signed URL Demo"}})
                raise AssertionError("Unexpected POST: " + url)

            def get(self, url, params=None, **kwargs):
                self.calls.append(("GET", url, {"params": params}))
                if url.endswith("/api/courses/batch-1/folder"):
                    encoded_pdf = base64.b64encode(
                        b"https://vidyagram-recorded.b-cdn.net/notes/lesson-1.pdf?token=provider-issued"
                    ).decode("ascii")
                    return FakeResponse({"data": {"classes": [{
                        "classId": "class-signed", "title": "Signed Lesson",
                        "pdfUrl": encoded_pdf
                    }]}})
                if url.endswith("/api/classes/class-signed/playback"):
                    return FakeResponse({"data": {"playbackUrl": signed_hls}})
                raise AssertionError("Unexpected GET: " + url)

        http = SignedHTTP()
        row = adapters.ProviderSession(
            slug="vidyagram", kind="vidyagram", http=http,
            user_id="user-42", token="test-jwt",
            extra={"catalog": [{"_id": "batch-1", "name": "Vidyagram Demo Batch"}]}
        )
        result = adapters._vidyagram_path_extract(row, "batch-1", row.extra["catalog"][0])
        videos = [x for x in result["items"] if x["type"] == "video"]
        pdfs = [x for x in result["items"] if x["type"] == "pdf"]
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]["url"], signed_hls)
        self.assertEqual(len(pdfs), 1)
        self.assertEqual(
            pdfs[0]["url"],
            "https://vidyagram-recorded.b-cdn.net/notes/lesson-1.pdf?token=provider-issued"
        )

    def test_playback_prefers_provider_issued_path_token_over_query_token(self):
        query_url = "https://vidyagram-recorded.b-cdn.net/781/course/hls/master.m3u8?token=query-issued&token_path=%2F781%2Fcourse%2Fhls%2F&expires=9999999999"
        path_url = "https://vidyagram-recorded.b-cdn.net/bcdn_token=path-issued&expires=9999999999&token_path=%2F781%2Fcourse%2Fhls%2F/781/course/hls/master.m3u8"

        class DualURLHTTP(FakeVidyagramHTTP):
            def post(self, url, json=None, **kwargs):
                if url.endswith("/api/courses/by-id-2"):
                    return FakeResponse({"data": {"title": "Dual URL Demo"}})
                raise AssertionError("Unexpected POST: " + url)

            def get(self, url, params=None, **kwargs):
                if url.endswith("/api/courses/batch-1/folder"):
                    return FakeResponse({"data": {"classes": [{
                        "classId": "class-dual", "title": "Dual URL Lesson"
                    }]}})
                if url.endswith("/api/classes/class-dual/playback"):
                    return FakeResponse({"data": {
                        "url": query_url,
                        "bcdnUrl": path_url
                    }})
                raise AssertionError("Unexpected GET: " + url)

        http = DualURLHTTP()
        row = adapters.ProviderSession(
            slug="vidyagram", kind="vidyagram", http=http,
            user_id="user-42", token="test-jwt",
            extra={"catalog": [{"_id": "batch-1", "name": "Dual URL Demo"}]}
        )
        result = adapters._vidyagram_path_extract(row, "batch-1", row.extra["catalog"][0])
        videos = [x for x in result["items"] if x["type"] == "video"]
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]["url"], path_url)

    def test_authenticated_batch_extracts_hls_and_pdf(self):
        http = FakeVidyagramHTTP()
        row = adapters.ProviderSession(
            slug="vidyagram", kind="vidyagram", http=http,
            user_id="user-42", token="test-jwt",
            extra={"catalog": [{"_id": "batch-1", "name": "Vidyagram Demo Batch"}]}
        )
        result = adapters._store(row)
        extracted = adapters.extract(result["session_id"], "batch-1")
        videos = [x for x in extracted["items"] if x["type"] == "video"]
        pdfs = [x for x in extracted["items"] if x["type"] == "pdf"]
        self.assertEqual(len(videos), 1)
        self.assertEqual(len(pdfs), 2)
        self.assertIn("master.m3u8", videos[0]["url"])
        self.assertTrue(any(x["url"].endswith(".pdf?sig=valid") for x in pdfs))
        self.assertTrue(any("current-affairs.pdf" in x["url"] and
                            x.get("source_kind") == "ebook" for x in pdfs))
        adapters._SESSIONS.pop(result["session_id"], None)

    def test_ebooks_endpoint_extracts_pdf_resources(self):
        http = FakeVidyagramHTTP()
        row = adapters.ProviderSession(
            slug="vidyagram", kind="vidyagram", http=http,
            user_id="user-42", token="test-jwt", extra={}
        )
        result = adapters._store(row)
        extracted = adapters.extract(result["session_id"], "VG-EBOOKS-PACK")
        self.assertEqual(len(extracted["items"]), 1)
        self.assertEqual(extracted["items"][0]["type"], "pdf")
        self.assertIn("current-affairs.pdf", extracted["items"][0]["url"])
        adapters._SESSIONS.pop(result["session_id"], None)


if __name__ == "__main__":
    unittest.main()
