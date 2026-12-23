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
        self.assertEqual(http.detail_calls, 1)
        self.assertTrue(any("HTTP 429" in warning for warning in result["warnings"]))
        pdf_item = next(item for item in items if item["url"].endswith("/document/22?sig=ok"))
        self.assertEqual(pdf_item["source_provider"], "yodha")
        self.assertEqual(pdf_item["source_item_id"], "pdf-22")

    def test_refresh_yodha_pdf_and_video_urls_from_authenticated_sources(self):
        class RefreshSession:
            headers = {}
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
        with patch.object(adapters.time, "sleep", lambda _seconds: None):
            result = adapters._yodha_folder_extract(row, "batch-1", "Demo")
        ceiling_warnings = [w for w in result["warnings"] if "safety ceiling" in w.lower()]
        self.assertEqual(http.detail_calls, 32)
        self.assertEqual(len(ceiling_warnings), 1)
        self.assertIn("2 additional stale/missing video row(s)", ceiling_warnings[0])


if __name__ == "__main__":
    unittest.main()
