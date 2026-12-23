import base64
import unittest
from unittest.mock import patch

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

import studio_provider_adapters as adapters


def encrypt_appx(value):
    cipher = AES.new(b"638udh3829162018", AES.MODE_CBC, b"fedcba9876543210")
    return base64.b64encode(cipher.encrypt(pad(value.encode("utf-8"), AES.block_size))).decode("ascii")


class FakeResponse:
    def __init__(self, payload=None, status_code=200, headers=None):
        self.payload = payload or {}
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        return self.payload


class FakeYodhaSession:
    def __init__(self):
        self.headers = {}
        self.detail_calls = 0
        self.detail_params = []

    def get(self, url, params=None, **kwargs):
        params = params or {}
        if url.endswith("/get/coursenew_by_idv2"):
            return FakeResponse({"data": [{"course_name": "Yodha demo batch"}]})
        if url.endswith("/get/folder_contentsv3"):
            if params.get("parent_id") != "-1":
                return FakeResponse({"data": []})
            return FakeResponse({"data": [
                {
                    "id": "video-healthy",
                    "material_type": "VIDEO",
                    "Title": "Lecture with notes",
                    "download_link": "https://appxcontent.kaxa.in/videos/720p/lesson.m3u8?sig=ok",
                    "pdf_link": "https://static-db-v2.appx.co.in/download/notes?id=21&sig=ok",
                    "pdf_link2": "https://static-db-v2.appx.co.in/download/notes-secondary?id=22&sig=ok",
                },
                {
                    "id": "video-stale",
                    "material_type": "VIDEO",
                    "Title": "Stale lecture",
                    "download_link": "https://static-db.appx.co.in/videos/720p/old.m3u8?sig=expired",
                },
                {
                    "id": "video-keyed",
                    "material_type": "VIDEO",
                    "Title": "Encrypted key lecture",
                    "download_link": encrypt_appx("https://cdn.example.in/keyed/720p/lesson.m3u8"),
                    "encrypted_links": [{
                        "path": encrypt_appx("https://cdn.example.in/keyed/720p/lesson.m3u8"),
                        "key": encrypt_appx(base64.b64encode(b"0123456789abcdef").decode("ascii")),
                    }],
                },
                {
                    "id": "pdf-22",
                    "material_type": "PDF",
                    "Title": "Separate notes",
                    "pdfUrl": "https://static-db-v2.appx.co.in/document/22?sig=ok",
                    "pdf_link2": "https://static-db-v2.appx.co.in/document/22-secondary?sig=ok",
                    "download_links": [
                        {"path": "https://static-db-v2.appx.co.in/document/23?sig=ok"}
                    ],
                },
            ]})
        if url.endswith("/get/fetchVideoDetailsById"):
            self.detail_calls += 1
            self.detail_params.append(dict(params))
            return FakeResponse({"message": "rate limited"}, status_code=429,
                                headers={"Retry-After": "60"})
        raise AssertionError("Unexpected Yodha request: " + url)


class YodhaSafeMediaTests(unittest.TestCase):
    def test_pdf_links_survive_stale_video_and_429_stops_detail_retries(self):
        http = FakeYodhaSession()
        row = adapters.ProviderSession(
            slug="yodha",
            kind="appx_universal",
            http=http,
            user_id="user-1",
            token="test-token",
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )

        with patch.object(adapters.time, "sleep", lambda _seconds: None):
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")

        items = result["items"]
        self.assertTrue(any(item["name"] == "Lecture with notes" and item["type"] == "video"
                            for item in items))
        self.assertTrue(any(item["type"] == "pdf" and "notes?id=21" in item["url"]
                            for item in items))
        self.assertTrue(any(item["type"] == "pdf" and "notes-secondary?id=22" in item["url"]
                            for item in items))
        self.assertTrue(any(item["type"] == "pdf" and "/document/22" in item["url"]
                            for item in items))
        self.assertTrue(any(item["type"] == "pdf" and "/document/23" in item["url"]
                            for item in items))
        self.assertTrue(any(item["type"] == "pdf" and "/document/22-secondary" in item["url"]
                            for item in items))
        keyed_item = next(item for item in items if item["name"] == "Encrypted key lecture")
        self.assertEqual(keyed_item["url"], "https://cdn.example.in/keyed/720p/lesson.m3u8")
        self.assertEqual(keyed_item["key"], "0123456789abcdef")
        self.assertFalse(any("old.m3u8" in item["url"] for item in items))
        self.assertEqual(http.detail_calls, 2)
        self.assertTrue(all(p.get("folder_wise_course") == "0" for p in http.detail_params))
        self.assertTrue(any("HTTP 429" in warning and "after 1 retries" in warning
                            for warning in result["warnings"]))
        pdf_item = next(item for item in items if item["url"].endswith("/document/22?sig=ok"))
        self.assertEqual(pdf_item["source_provider"], "yodha")
        self.assertEqual(pdf_item["source_item_id"], "pdf-22")

    def test_refresh_yodha_pdf_and_video_urls_from_authenticated_sources(self):
        class RefreshSession:
            headers = {}
            def __init__(self):
                self.detail_params = []
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/folder_contentsv3"):
                    return FakeResponse({"data": [
                        {"id": "pdf-22", "material_type": "PDF",
                         "pdfUrl": "https://static-db-v2.appx.co.in/document/fresh?Expires=1999999999"},
                        {"id": "pdf-23", "material_type": "PDF",
                         "pdf_link2": "https://static-db-v2.appx.co.in/document/secondary-fresh.pdf?Expires=1999999999"},
                    ]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_params.append(dict(params or {}))
                    return FakeResponse({"data": {
                        "pdfUrl": "https://static-db-v2.appx.co.in/notes/fresh.pdf?Expires=1999999999",
                        "download_link": "https://transcoded-videos-v2.classx.co.in/video/fresh.m3u8"
                    }})
                raise AssertionError(url)

        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=RefreshSession(),
            user_id="user-1", token="test-token",
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters, "_get", lambda _sid: row):
            pdf = adapters.refresh_yodha_media("session", "batch-1", "pdf-22", "-1", 0, "PDF", "pdf")
            pdf2 = adapters.refresh_yodha_media("session", "batch-1", "pdf-23", "-1", 0, "PDF", "pdf")
            video_pdf = adapters.refresh_yodha_media("session", "batch-1", "video-1", "-1", 0, "VIDEO", "pdf")
            video = adapters.refresh_yodha_media("session", "batch-1", "video-1", "-1", 0, "VIDEO", "video")
        self.assertIn("fresh?Expires=", pdf["url"])
        self.assertIn("secondary-fresh.pdf", pdf2["url"])
        self.assertIn("fresh.pdf", video_pdf["url"])
        self.assertIn("fresh.m3u8", video["url"])
        self.assertTrue(all(p.get("folder_wise_course") == "0" for p in row.http.detail_params))


    def test_detail_ceiling_warning_is_reported_once_with_deferred_count(self):
        class CeilingSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
                self.nodes = [
                    {"id": "video-{}".format(i), "material_type": "VIDEO",
                     "Title": "Lecture {}".format(i),
                     "download_link": "https://static-db.appx.co.in/old/{}.m3u8".format(i)}
                    for i in range(34)
                ]

            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": [{"course_name": "Yodha demo batch"}]})
                if url.endswith("/get/folder_contentsv3"):
                    start = int(params.get("start", 0))
                    return FakeResponse({"data": self.nodes[start:start + 20]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    ident = params.get("video_id")
                    return FakeResponse({"data": {
                        "download_link": "https://transcoded-videos-v2.classx.co.in/videos/720p/{}.m3u8".format(ident)
                    }})
                raise AssertionError(url)

        http = CeilingSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters.time, "sleep", lambda _seconds: None), patch.dict(
            adapters.os.environ, {"YODHA_DETAIL_MAX_LOOKUPS": "32"}
        ):
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")
        ceiling_warnings = [w for w in result["warnings"] if "safety ceiling" in w.lower()]
        self.assertEqual(http.detail_calls, 32)
        self.assertEqual(len(ceiling_warnings), 1)
        self.assertIn("2 additional stale/missing video row(s)", ceiling_warnings[0])



    def test_default_detail_ceiling_refreshes_all_120_stale_rows(self):
        class LargeBatchSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
                self.nodes = [
                    {"id": "video-{}".format(i), "material_type": "VIDEO",
                     "Title": "Lecture {}".format(i),
                     "download_link": "https://static-db.appx.co.in/old/{}.m3u8".format(i)}
                    for i in range(120)
                ]

            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": [{"course_name": "Large Yodha batch"}]})
                if url.endswith("/get/folder_contentsv3"):
                    start = int(params.get("start", 0))
                    return FakeResponse({"data": self.nodes[start:start + 20]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    ident = params.get("video_id")
                    return FakeResponse({"data": {
                        "download_link": "https://transcoded-videos-v2.classx.co.in/videos/720p/{}.m3u8".format(ident)
                    }})
                raise AssertionError("Unexpected Yodha request: " + url)

        http = LargeBatchSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters.time, "sleep", lambda _seconds: None), patch.dict(
            adapters.os.environ, {}, clear=False
        ):
            adapters.os.environ.pop("YODHA_DETAIL_MAX_LOOKUPS", None)
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")
        self.assertEqual(http.detail_calls, 120)
        self.assertEqual(sum(x["type"] == "video" for x in result["items"]), 120)
        self.assertFalse(any("safety ceiling" in warning.lower() for warning in result["warnings"]))

    def test_yodha_subject_request_uses_reference_start_minus_one_contract(self):
        class SubjectSession:
            def __init__(self):
                self.headers = {}
                self.subject_params = None

            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": [{"course_name": "Subject test batch"}]})
                if url.endswith("/get/folder_contentsv3"):
                    return FakeResponse({"data": []})
                if url.endswith("/get/course_by_id"):
                    return FakeResponse({"data": []})
                if url.endswith("/get/allsubjectfrmlivecourseclass"):
                    self.subject_params = dict(params)
                    self.subject_headers = kwargs.get("headers") or {}
                    if params.get("start") == "-1":
                        return FakeResponse({"data": [{"subjectid": "subject-1", "subject_name": "Maths"}]})
                    return FakeResponse({"data": []})
                if url.endswith("/get/alltopicfrmlivecourseclass"):
                    return FakeResponse({"data": [{"topicid": "topic-1", "topic_name": "Algebra"}]})
                if url.endswith("/get/allconceptfrmlivecourseclass"):
                    return FakeResponse({"data": []})
                if url.endswith("/get/livecourseclassbycoursesubtopconceptapiv3"):
                    return FakeResponse({"data": []})
                raise AssertionError("Unexpected Yodha request: " + url)

        http = SubjectSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            token="test-token",
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters, "_get", lambda _session_id: row), patch.object(
            adapters.time, "sleep", lambda _seconds: None
        ):
            result = adapters.extract("test-session", "161")
        self.assertEqual(http.subject_params, {"courseid": "161", "start": "-1"})
        self.assertEqual(http.subject_headers.get("source"), "website")
        self.assertEqual(http.subject_headers.get("Authorization"), "test-token")
        self.assertFalse(any("No subjects returned" in warning for warning in result["warnings"]))

    def test_folder_retries_503_and_504_then_imports_without_duplicates(self):
        class FlakyFolderSession:
            def __init__(self):
                self.headers = {}
                self.folder_calls = 0
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": [{"course_name": "Retry batch"}]})
                if url.endswith("/get/folder_contentsv3"):
                    self.folder_calls += 1
                    if self.folder_calls == 1:
                        return FakeResponse({}, status_code=503)
                    if self.folder_calls == 2:
                        return FakeResponse({}, status_code=504)
                    return FakeResponse({"data": [{
                        "id": "healthy-video", "material_type": "VIDEO",
                        "Title": "Recovered lesson",
                        "download_link": "https://transcoded-videos-v2.classx.co.in/videos/720p/recovered.m3u8"
                    }]})
                raise AssertionError(url)

        http = FlakyFolderSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters.time, "sleep", lambda _seconds: None):
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")
        self.assertEqual(http.folder_calls, 3)
        self.assertEqual(sum(x["url"].endswith("recovered.m3u8") for x in result["items"]), 1)
        self.assertFalse(any("could not be read" in warning for warning in result["warnings"]))

    def test_folder_reports_persistent_gateway_failure_after_bounded_retries(self):
        class DownFolderSession:
            def __init__(self):
                self.headers = {}
                self.folder_calls = 0
            def get(self, url, params=None, **kwargs):
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": [{"course_name": "Unavailable batch"}]})
                if url.endswith("/get/folder_contentsv3"):
                    self.folder_calls += 1
                    return FakeResponse({}, status_code=503)
                raise AssertionError(url)

        http = DownFolderSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters.time, "sleep", lambda _seconds: None):
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")
        self.assertEqual(http.folder_calls, 4)
        self.assertTrue(any("HTTP 503" in warning and "page 0" in warning
                            for warning in result["warnings"]))

    def test_video_details_retries_503_504_and_decodes_path_key_and_secondary_pdf(self):
        class FlakyDetailSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
            def get(self, url, params=None, **kwargs):
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": [{"course_name": "Encrypted batch"}]})
                if url.endswith("/get/folder_contentsv3"):
                    return FakeResponse({"data": [{
                        "id": "encrypted-video", "material_type": "VIDEO",
                        "Title": "Encrypted lesson",
                        "download_link": "https://static-db.appx.co.in/videos/old.m3u8"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    if self.detail_calls == 1:
                        return FakeResponse({}, status_code=503)
                    if self.detail_calls == 2:
                        return FakeResponse({}, status_code=504)
                    return FakeResponse({"data": {
                        "Title": "Encrypted lesson",
                        "encrypted_links": [{
                            "path": encrypt_appx("https://cdn.example.in/video/lesson.m3u8"),
                            "key": encrypt_appx(base64.b64encode(b"0123456789abcdef").decode("ascii"))
                        }],
                        "pdf_link2": encrypt_appx("https://cdn.example.in/docs/secondary.pdf")
                    }})
                raise AssertionError(url)

        http = FlakyDetailSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters.time, "sleep", lambda _seconds: None):
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")
        self.assertEqual(http.detail_calls, 3)
        video = next(x for x in result["items"] if x["type"] == "video")
        self.assertEqual(video["url"], "https://cdn.example.in/video/lesson.m3u8")
        self.assertEqual(video.get("key"), "0123456789abcdef")
        self.assertTrue(any(x["type"] == "pdf" and x["url"] == "https://cdn.example.in/docs/secondary.pdf"
                            for x in result["items"]))

    def test_yodha_raw_token_uses_reference_empty_user_id(self):
        class LoginSession:
            def __init__(self):
                self.headers = {}
        http = LoginSession()
        with patch.object(adapters.cloudscraper, "create_scraper", return_value=http):
            result = adapters._appx_universal_login(
                "yodha", "", "", "opaque-access-token", {"base_url": "https://yodhaappapi.classx.co.in"}, ""
            )
        row = adapters._get(result["session_id"])
        self.assertEqual(row.user_id, "")
        self.assertEqual(row.http.headers.get("User-ID"), "")
        self.assertEqual(row.http.headers.get("Authorization"), "opaque-access-token")

    def test_yodha_batches_use_reference_purchases_catalogue(self):
        class PurchaseSession:
            headers = {"User-ID": "", "Authorization": "token"}
            def __init__(self):
                self.calls = []
            def get(self, url, params=None, **kwargs):
                self.calls.append((url, params or {}))
                if url.endswith("/get/get_all_purchases"):
                    return FakeResponse({"data": [{
                        "coursedt": [{"id": 161, "course_name": "परिणाम Batch CGL Mains 2026"}]
                    }]})
                raise AssertionError("Unexpected Yodha catalogue request: " + url)

        http = PurchaseSession()
        row = adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=http,
            user_id="", token="opaque-access-token",
            extra={"base": "https://yodhaappapi.classx.co.in", "provider_config": {}},
        )
        with patch.object(adapters, "_get", lambda _sid: row):
            result = adapters.batches("test-session")
        self.assertEqual(result, [{"id": "161", "name": "परिणाम Batch CGL Mains 2026"}])
        self.assertEqual(http.calls[0][1], {"userid": "", "item_type": "10"})

if __name__ == "__main__":
    unittest.main()
