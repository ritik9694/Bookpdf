import base64
import os
import tempfile
import unittest

os.environ["STUDIO_ADMIN_TOKEN"] = "test-admin-secret"

import studio_api
from fastapi.testclient import TestClient
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from unittest.mock import patch
import studio_adapters
import studio_provider_adapters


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


    def test_mgconcept_live_adapter_flow(self):
        def encrypted(url):
            iv = b"0123456789abcdef"
            cipher = AES.new(b"638udh3829162018", AES.MODE_CBC, iv)
            raw = base64.b64encode(cipher.encrypt(pad(url.encode(), AES.block_size))).decode()
            return raw + ":" + base64.b64encode(iv).decode()

        class FakeResponse:
            status_code = 200
            def __init__(self, payload):
                self.payload = payload
            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
            def post(self, url, **kwargs):
                return FakeResponse({"data": {"userid": "u1", "token": "t1"}})
            def get(self, url, params=None, **kwargs):
                if url.endswith("/get/mycourse"):
                    return FakeResponse({"data": [{"id": "b1", "course_name": "Demo batch"}]})
                if url.endswith("/get/course_by_id"):
                    return FakeResponse({"data": [{"course_name": "Demo batch"}]})
                if url.endswith("/get/allsubjectfrmlivecourseclass"):
                    return FakeResponse({"data": [{"subjectid": "s1", "subject_name": "Maths"}]})
                if url.endswith("/get/alltopicfrmlivecourseclass"):
                    return FakeResponse({"data": [{"topicid": "t1", "topic_name": "Algebra"}]})
                if url.endswith("/get/livecourseclassbycoursesubtopconceptapiv3"):
                    return FakeResponse({"data": [
                        {"Title": "Lecture 1", "download_link": encrypted("https://cdn.example.in/lesson.m3u8"),
                         "pdf_link": encrypted("https://cdn.example.in/notes.pdf")}
                    ]})
                raise AssertionError("Unexpected provider URL: " + url)

        with patch.object(studio_adapters.cloudscraper, "create_scraper", FakeSession):
            login = self.client.post("/api/adapters/mgconcept/login",
                                     json={"email": "user@example.in", "password": "not-saved"})
            self.assertEqual(login.status_code, 200)
            session_id = login.json()["session_id"]
            batch_list = self.client.post("/api/adapters/mgconcept/batches",
                                          json={"session_id": session_id})
            self.assertEqual(batch_list.json()["batches"][0]["id"], "b1")
            result = self.client.post("/api/adapters/mgconcept/extract",
                                      json={"session_id": session_id, "batch_id": "b1"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual([x["type"] for x in result.json()["items"]], ["video", "pdf"])
            self.assertEqual(result.json()["items"][0]["url"], "https://cdn.example.in/lesson.m3u8")
            logout = self.client.post("/api/adapters/mgconcept/logout",
                                      json={"session_id": session_id})
            self.assertTrue(logout.json()["ok"])
            expired = self.client.post("/api/adapters/mgconcept/batches",
                                       json={"session_id": session_id})
            self.assertEqual(expired.status_code, 400)

    def test_vidyagram_authenticated_adapter_flow(self):
        import base64
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad

        def encrypted_url(url):
            cipher = AES.new(b"638udh3829162018", AES.MODE_CBC, b"fedcba9876543210")
            return base64.b64encode(cipher.encrypt(pad(url.encode(), AES.block_size))).decode()

        class FakeResponse:
            status_code = 200
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.login_request = None
                self.content_params = []

            def post(self, url, data=None, headers=None, **kwargs):
                self.login_request = (url, dict(data or {}), dict(headers or {}))
                return FakeResponse({"data": {"userid": "vg-user-1", "token": "vg-appx-token"}})

            def get(self, url, params=None, headers=None, **kwargs):
                params = params or {}
                if url.endswith("/get/mycourse"):
                    self.assert_batch_user = params.get("userid")
                    return FakeResponse({"data": [
                        {"id": "vg-batch-1", "course_name": "CALCULATION KING"}
                    ]})
                if url.endswith("/get/allsubjectfrmlivecourseclass"):
                    self.subject_params = dict(params)
                    return FakeResponse({"data": [
                        {"subjectid": "vg-sub-1", "subject_name": "Maths"}
                    ]})
                if url.endswith("/get/alltopicfrmlivecourseclass"):
                    self.topic_params = dict(params)
                    return FakeResponse({"data": [
                        {"topicid": "vg-topic-1", "topic_name": "Algebra"}
                    ]})
                if url.endswith("/get/livecourseclassbycoursesubtopconceptapiv3"):
                    self.content_params.append(dict(params))
                    return FakeResponse({"data": [{
                        "Title": "Lecture 1",
                        "download_link": encrypted_url("https://cdn.example.in/lecture.m3u8"),
                        "pdf_link": encrypted_url("https://cdn.example.in/notes.pdf"),
                    }]})
                if url.endswith("/get/allconceptfrmlivecourseclass"):
                    raise AssertionError("Original Vidyagram flow must not request concept IDs")
                raise AssertionError("Unexpected Vidyagram URL: " + url)

        fake = FakeSession()
        with patch.object(studio_provider_adapters.cloudscraper, "create_scraper", lambda: fake):
            # Match the original bot's supported ID*Password input format.
            login = self.client.post("/api/adapters/vidyagram/login", json={
                "username": "9876543210*test-password"
            })
            self.assertEqual(login.status_code, 200)
            self.assertEqual(fake.login_request[0],
                             "https://vidyabiharapi.teachx.in/post/userLogin")
            self.assertEqual(fake.login_request[1], {
                "email": "9876543210", "password": "test-password"
            })
            self.assertEqual(next(v for k, v in fake.login_request[2].items() if k.lower() == "user-id"), "-2")
            self.assertEqual(fake.login_request[2].get("Auth-Key"), "appxapi")

            session_id = login.json()["session_id"]
            listed = self.client.post("/api/adapters/vidyagram/batches",
                                      json={"session_id": session_id})
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(listed.json()["batches"][0]["id"], "vg-batch-1")
            self.assertEqual(fake.assert_batch_user, "vg-user-1")

            extracted = self.client.post("/api/adapters/vidyagram/extract", json={
                "session_id": session_id, "batch_id": "vg-batch-1"
            })
            self.assertEqual(extracted.status_code, 200)
            items = extracted.json()["items"]
            self.assertEqual({x["type"] for x in items}, {"video", "pdf"})
            self.assertIn("https://cdn.example.in/lecture.m3u8", [x["url"] for x in items])
            self.assertIn("https://cdn.example.in/notes.pdf", [x["url"] for x in items])
            self.assertEqual(fake.content_params[0], {
                "courseid": "vg-batch-1", "subjectid": "vg-sub-1",
                "topicid": "vg-topic-1", "start": "-1"
            })
            self.client.post("/api/adapters/vidyagram/logout", json={"session_id": session_id})


    def test_universal_appx_host_login_batches_and_extraction(self):
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad
        import base64
        iv = b"fedcba9876543210"
        cipher = AES.new(b"638udh3829162018", AES.MODE_CBC, iv)
        encrypted = base64.b64encode(cipher.encrypt(pad(b"https://cdn.example.in/lecture.m3u8", AES.block_size))).decode()
        class FakeResponse:
            status_code = 200
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload
        class FakeSession:
            def __init__(self): self.headers = {}
            def post(self, url, **kwargs):
                return FakeResponse({"data":{"userid":"u77","token":"appx-jwt"}})
            def get(self, url, params=None, **kwargs):
                if url.endswith("/get/mycoursev2"):
                    return FakeResponse({"data":[{"id":"b77","course_name":"Demo batch"}]})
                if url.endswith("/get/course_by_id"):
                    return FakeResponse({"data":[{"course_name":"Demo batch"}]})
                if url.endswith("/get/allsubjectfrmlivecourseclass"):
                    return FakeResponse({"data":[{"subjectid":"s1","subject_name":"Maths"}]})
                if url.endswith("/get/alltopicfrmlivecourseclass"):
                    return FakeResponse({"data":[{"topicid":"t1","topic_name":"Algebra"}]})
                if url.endswith("/get/allconceptfrmlivecourseclass"):
                    return FakeResponse({"data":[{"conceptid":"c1"}]})
                if url.endswith("/get/livecourseclassbycoursesubtopconceptapiv3"):
                    return FakeResponse({"data":[{"Title":"Lecture","download_link":encrypted,"pdf_link":""}]})
                raise AssertionError(url)
        with patch.object(studio_provider_adapters.cloudscraper,"create_scraper",FakeSession):
            login=self.client.post("/api/adapters/parmar-academy/login",json={"username":"9876543210","password":"secret"})
            self.assertEqual(login.status_code,200)
            sid=login.json()["session_id"]
            batches=self.client.post("/api/adapters/parmar-academy/batches",json={"session_id":sid})
            self.assertEqual(batches.json()["batches"][0]["id"],"b77")
            result=self.client.post("/api/adapters/parmar-academy/extract",json={"session_id":sid,"batch_id":"b77"})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["items"][0]["url"],"https://cdn.example.in/lecture.m3u8")
            self.client.post("/api/adapters/parmar-academy/logout",json={"session_id":sid})

    def test_appx_html_wrapped_json_and_folder_modes(self):
        class HtmlResponse:
            status_code = 200
            text = '<html><body><pre>{"data":[{"id":"b-html","course_name":"Wrapped batch"}]}</pre></body></html>'
            def json(self):
                raise ValueError("not plain JSON")

        parsed = studio_provider_adapters._json(HtmlResponse(), "Wrapped response")
        self.assertEqual(parsed["data"][0]["id"], "b-html")

        class FakeResponse:
            status_code = 200
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class FakeSession:
            def __init__(self): self.headers = {}; self.modes = []; self.content_params = []
            def post(self, url, **kwargs):
                return FakeResponse({"data": {"userid": "u88", "token": "token88"}})
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/mycoursev2"):
                    self.modes.append(("batch", params.get("folder_wise_course")))
                    return FakeResponse({"data": [{"id": "b88", "course_name": "Folder batch"}]})
                if url.endswith("/get/course_by_id"):
                    return FakeResponse({"data": [{"course_name": "Folder batch"}]})
                if url.endswith("/get/allsubjectfrmlivecourseclass"):
                    self.modes.append(("subject", params.get("folder_wise_course")))
                    return FakeResponse({"data": [{"subjectid": "s8", "subject_name": "Maths"}]})
                if url.endswith("/get/alltopicfrmlivecourseclass"):
                    return FakeResponse({"data": [{"topicid": "t8", "topic_name": "Algebra"}]})
                if url.endswith("/get/allconceptfrmlivecourseclass"):
                    return FakeResponse({"data": [{"conceptid": "c8"}]})
                if url.endswith("/get/livecourseclassbycoursesubtopconceptapiv3"):
                    self.modes.append(("content", params.get("folder_wise_course")))
                    self.content_params.append(dict(params))
                    return FakeResponse({"data": [{"Title": "Lesson 8",
                        "download_link": "https://cdn.example.in/lesson8.m3u8",
                        "pdf_link": "https://cdn.example.in/lesson8.pdf"}]})
                raise AssertionError(url)

        fake = FakeSession()
        with patch.object(studio_provider_adapters.cloudscraper, "create_scraper", lambda: fake):
            session = studio_provider_adapters.login("appx-universal", username="9876543210",
                password="test-password", provider_config={"base_url": "https://demo.classx.co.in"})
            batch_rows = studio_provider_adapters.batches(session["session_id"])
            result = studio_provider_adapters.extract(session["session_id"], batch_rows[0]["id"])
            self.assertEqual(len(result["items"]), 2)
            self.assertEqual({x["type"] for x in result["items"]}, {"video", "pdf"})
            self.assertIn(("content", "0"), fake.modes)
            self.assertIn(("content", "1"), fake.modes)
            for request_params in fake.content_params:
                self.assertEqual(request_params.get("courseid"), "b88")
                self.assertEqual(request_params.get("subjectid"), "s8")
                self.assertEqual(request_params.get("topicid"), "t8")
                self.assertEqual(request_params.get("conceptid"), "c8")
                self.assertEqual(request_params.get("start"), "-1")
            studio_provider_adapters.logout(session["session_id"])

    def test_appx_legacy_concept_fallback_and_field_aliases(self):
        iv = b"fedcba9876543210"
        cipher = AES.new(b"638udh3829162018", AES.MODE_CBC, iv)
        encrypted = base64.urlsafe_b64encode(
            cipher.encrypt(pad(b"https://cdn.example.in/legacy.m3u8", AES.block_size))
        ).decode()

        class FakeResponse:
            status_code = 200
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class FakeSession:
            def __init__(self): self.headers = {}; self.login_url = ""
            def post(self, url, **kwargs):
                self.login_url = url
                return FakeResponse({"data": {"userid": "legacy-user", "token": "legacy-jwt"}})
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/mycoursev2") or url.endswith("/get/mycourse"):
                    return FakeResponse({"data": [{"id": "legacy-b1", "course_name": "Legacy Batch"}]})
                if url.endswith("/get/course_by_id"):
                    return FakeResponse({"data": [{"course_name": "Legacy Batch"}]})
                if url.endswith("/get/allsubjectfrmlivecourseclass"):
                    return FakeResponse({"data": [{"subjectId": "legacy-s1", "subjectName": "Maths"}]})
                if url.endswith("/get/alltopicfrmlivecourseclass"):
                    return FakeResponse({"data": [{"topicId": "legacy-t1", "topicName": "Algebra"}]})
                if url.endswith("/get/allconceptfrmlivecourseclass"):
                    return FakeResponse({"status": False, "message": "endpoint not supported"})
                if url.endswith("/get/livecourseclassbycoursesubtopconceptapiv3"):
                    if params.get("conceptid") == "1":
                        return FakeResponse({"data": [{
                            "Title": "Legacy lesson",
                            "downloadLink": encrypted,
                            "pdfLink": "https://cdn.example.in/legacy-notes.pdf"
                        }]})
                    return FakeResponse({"data": []})
                raise AssertionError("Unexpected AppX URL: " + url)

        fake = FakeSession()
        with patch.object(studio_provider_adapters.cloudscraper, "create_scraper", lambda: fake):
            login = self.client.post("/api/adapters/appx-universal/login", json={
                "username": "9876543210", "password": "test-password",
                "base_url": "https://legacy.classx.co.in"
            })
            self.assertEqual(login.status_code, 200)
            self.assertTrue(fake.login_url.endswith("/post/userLogin"))
            sid = login.json()["session_id"]
            batches = self.client.post("/api/adapters/appx-universal/batches",
                                       json={"session_id": sid})
            self.assertEqual(batches.status_code, 200)
            self.assertEqual(batches.json()["batches"][0]["id"], "legacy-b1")
            extracted = self.client.post("/api/adapters/appx-universal/extract", json={
                "session_id": sid, "batch_id": "legacy-b1"
            })
            self.assertEqual(extracted.status_code, 200)
            self.assertEqual({item["type"] for item in extracted.json()["items"]}, {"video", "pdf"})
            self.assertIn("https://cdn.example.in/legacy.m3u8",
                          [item["url"] for item in extracted.json()["items"]])
            self.assertIn("concept lookup unavailable",
                          " ".join(extracted.json()["warnings"]).lower())
            studio_provider_adapters.logout(sid)

    def test_appx_opaque_token_uses_explicit_user_id(self):
        class FakeSession:
            def __init__(self): self.headers = {}

        with patch.object(studio_provider_adapters.cloudscraper, "create_scraper", FakeSession):
            response = self.client.post("/api/adapters/appx-universal/login", json={
                "token": "opaque-appx-token",
                "user_id": "account-778",
                "base_url": "https://demo.classx.co.in"
            })
            self.assertEqual(response.status_code, 200)
            sid = response.json()["session_id"]
            row = studio_provider_adapters._get(sid)
            self.assertEqual(row.user_id, "account-778")
            self.assertEqual(row.http.headers["User-ID"], "account-778")
            studio_provider_adapters.logout(sid)

    def test_appx_registry_does_not_override_penpencil_handler(self):
        class FakeSession:
            def __init__(self): self.headers = {}
        with patch.object(studio_provider_adapters.requests, "Session", FakeSession):
            session = studio_provider_adapters.login(
                "physics-wallah", token="existing-pw-token",
                provider_config={"adapter": "appx"})
            row = studio_provider_adapters._get(session["session_id"])
            self.assertEqual(row.kind, "penpencil")
            self.assertEqual(row.token, "existing-pw-token")
            studio_provider_adapters.logout(session["session_id"])

    def test_telegram_publish_api_requires_admin(self):
        response = self.client.post("/api/telegram/check", json={"channel": "@demo"})
        self.assertEqual(response.status_code, 401)

    def test_telegram_publish_api_requires_server_bot_token(self):
        with patch.dict(os.environ, {"BOT_TOKEN": ""}):
            response = self.client.post("/api/telegram/check", json={"channel": "@demo"}, headers=self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertIn("BOT_TOKEN", response.json()["detail"])

    def test_mgconcept_decode_endpoint(self):
        key = b"638udh3829162018"
        iv = b"0123456789abcdef"
        cipher = AES.new(key, AES.MODE_CBC, iv)
        ciphertext = cipher.encrypt(pad(b"https://cdn.example.in/video.m3u8", AES.block_size))
        payload = base64.b64encode(ciphertext).decode() + ":" + base64.b64encode(iv).decode()
        response = self.client.post("/api/decode/mgconcept", json={"payload": payload})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["decoded"], "https://cdn.example.in/video.m3u8")


    def test_classx_transcoded_hls_hosts_are_allowed_for_diagnostics_and_proxy(self):
        hosts = (
            "transcoded-videos.classx.co.in",
            "transcoded-videos-v2.classx.co.in",
        )
        for host in hosts:
            url = "https://" + host + "/videos/yodhaapp-data/1525537-1734776634/hls-207090/720p/master.m3u8"
            parsed = studio_api._validate_hls_proxy_url(url)
            self.assertEqual(parsed.hostname, host)

            with patch.object(studio_api, "_hls_fetch",
                              return_value=(200, "application/vnd.apple.mpegurl",
                                            b"#EXTM3U\\n#EXT-X-ENDLIST\\n")):
                response = self.client.post("/api/diagnostics/hls", json={"urls": [url]})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["results"][0]["playlist"])

    def test_transcoded_recordings_allows_non_drm_videos_but_blocks_drm_paths(self):
        safe = "https://transcoded-recordings.classx.co.in/videos/yodhaapp-data/65410/master.m3u8"
        parsed = studio_api._validate_hls_proxy_url(safe)
        self.assertEqual(parsed.hostname, "transcoded-recordings.classx.co.in")
        with self.assertRaises(ValueError):
            studio_api._validate_hls_proxy_url(
                "https://transcoded-recordings.classx.co.in/drm/license/master.m3u8"
            )

    def test_hls_diagnostics_preserves_signed_query_for_child_and_segment(self):
        from urllib.parse import urlparse

        token = "edge-cache-token=URLPrefix=prefix~Expires=1797788056~Signature=abc"
        master = "https://transcoded-videos.classx.co.in/videos/yodhaapp-data/master.m3u8?" + token
        calls = []

        def fake_fetch(url):
            calls.append(url)
            if len(calls) == 1:
                return 200, "application/vnd.apple.mpegurl", b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\n720p/index.m3u8\n"
            if len(calls) == 2:
                return 200, "application/vnd.apple.mpegurl", b"#EXTM3U\nsegment.ts\n"
            return 200, "video/mp2t", b"segment"

        with patch.object(studio_api, "_hls_fetch", side_effect=fake_fetch):
            result = studio_api.diagnose_hls(studio_api.HLSProbeIn(urls=[master]))

        self.assertEqual(len(calls), 3)
        self.assertTrue(all(token in urlparse(url).query for url in calls))
        self.assertEqual(result["results"][0]["child"]["http_status"], 200)
        self.assertEqual(result["results"][0]["first_segment"]["http_status"], 200)

    def test_hls_proxy_route_blocks_drm_recording_path(self):
        response = self.client.get("/api/proxy/hls", params={
            "url": "https://transcoded-recordings.classx.co.in/drm/license/master.m3u8"
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("approved HTTPS", response.text)

    def test_hls_child_url_preserves_live_session_query_parameters(self):
        live = ("https://liveclasses-so.classx.co.in/live/master.m3u8"
                "?starttime_epoch=1783309041&endtime_epoch=1783395441&mode=4&timeshift=1")
        child = studio_api._hls_child_url(live, "segments/index.m3u8")
        self.assertIn("starttime_epoch=1783309041", child)
        self.assertIn("endtime_epoch=1783395441", child)
        self.assertIn("mode=4", child)
        self.assertIn("timeshift=1", child)

    def test_hls_proxy_preserves_edge_cache_token_for_relative_children(self):
        import requests
        from urllib.parse import parse_qs, urlparse

        token = "edge-cache-token=URLPrefix=aHR0cHM6Ly9leGFtcGxlL3ZpZGVvcw~Expires=1797788056~Signature=abc"
        master = "https://transcoded-videos.classx.co.in/videos/yodhaapp-data/master.m3u8?" + token

        class FakeUpstream:
            status_code = 200
            headers = {"Content-Type": "application/vnd.apple.mpegurl"}
            def iter_content(self, _size):
                yield b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\n720p/index.m3u8\n"
            def close(self):
                pass

        with patch.object(requests, "get", return_value=FakeUpstream()):
            response = self.client.get("/api/proxy/hls", params={"url": master})

        self.assertEqual(response.status_code, 200)
        rewritten = response.text
        encoded_child = rewritten.splitlines()[-1].split("url=", 1)[1]
        child_url = parse_qs("url=" + encoded_child)["url"][0]
        child_query = urlparse(child_url).query
        self.assertIn(token, child_query)



    def test_periodic_pathshala_video_detail_uses_course_routing_and_404_fallback(self):
        class FakeResponse:
            headers = {}
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.payload = payload
            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_modes = []
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/folder_contentsv3"):
                    return FakeResponse(200, {"data": [{
                        "id": "video-1", "Title": "Lesson 1", "material_type": "VIDEO"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_modes.append(dict(params))
                    if params.get("folder_wise_course") == "1":
                        return FakeResponse(404, {"message": "route not found"})
                    return FakeResponse(200, {"data": {
                        "Title": "Lesson 1",
                        "download_link": "https://cdn.example.in/lesson-1.m3u8"
                    }})
                raise AssertionError("Unexpected Periodic Pathshala URL: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="periodic-pathshala", kind="periodicpathshala", http=fake,
            user_id="u1", token="t1",
            extra={"base": "https://periodicpathshalaapi.akamai.net.in",
                   "catalog": {"batch-1": {"folder_wise_course": "1"}}},
        )
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._periodic_folder_extract(
                row, "batch-1", "Test batch"
            )

        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["url"], "https://cdn.example.in/lesson-1.m3u8")
        self.assertEqual([x["folder_wise_course"] for x in fake.detail_modes], ["1", "0"])
        self.assertTrue(all(x.get("lc_app_api_url") == "" for x in fake.detail_modes))
        self.assertFalse(result["warnings"])


class YodhaFolderWiseLegacyFallbackTests(unittest.TestCase):
    def test_folder_wise_yodha_batch_skips_empty_legacy_subject_catalogue(self):
        class FakeResponse:
            status_code = 200
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.calls = []
            def get(self, url, params=None, **kwargs):
                self.calls.append(url)
                if url.endswith("/get/course_by_id"):
                    return FakeResponse({"data": [{"course_name": "Test batch"}]})
                raise AssertionError("Unexpected legacy endpoint: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=fake,
            user_id="", token="test-token",
            extra={
                "base": "https://yodha.example.in",
                "provider_config": {},
                "appx_catalog_items": {
                    "161": {
                        "id_fields": {"id": "161"},
                        "safe_meta": {"folder_wise_course": "1"},
                        "keys": ["id", "folder_wise_course"],
                    }
                },
            },
        )
        stored = studio_provider_adapters._store(row)
        with patch.object(studio_provider_adapters, "_yodha_folder_extract",
                          return_value={"batch": {"id": "161", "name": "Test batch"},
                                        "items": [], "warnings": []}):
            result = studio_provider_adapters.extract(stored["session_id"], "161")
        self.assertFalse(any(url.endswith("/get/allsubjectfrmlivecourseclass")
                             for url in fake.calls))
        self.assertFalse(any("No subjects returned" in warning for warning in result["warnings"]))
        studio_provider_adapters.logout(stored["session_id"])


class YodhaDetailRefreshTests(unittest.TestCase):
    def test_retry_after_is_bounded_and_falls_back_to_backoff(self):
        class Response:
            headers = {"Retry-After": "7"}

        self.assertEqual(studio_provider_adapters._yodha_retry_after(Response(), 0), 7.0)

        class MissingHeader:
            headers = {}

        self.assertEqual(studio_provider_adapters._yodha_retry_after(MissingHeader(), 1), 4.0)

        class LongRetry:
            headers = {"Retry-After": "240"}

        self.assertEqual(studio_provider_adapters._yodha_retry_after(LongRetry(), 0), 180.0)

    def test_yodha_detail_lookup_stops_on_first_429(self):
        class FakeResponse:
            headers = {}
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.payload = payload
            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse(200, {"data": []})
                if url.endswith("/get/folder_contentsv3"):
                    if params.get("start") != "0":
                        return FakeResponse(200, {"data": []})
                    return FakeResponse(200, {"data": [{
                        "id": "video-429", "Title": "Permutation Part 01",
                        "material_type": "VIDEO",
                        "download_link": "https://appx-transcoded-videos-mcdn.akamai.net.in/videos/old/master.m3u8"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    self.detail_headers = kwargs.get("headers") or {}
                    if self.detail_calls == 1:
                        return FakeResponse(429, {"message": "rate limited"})
                    return FakeResponse(200, {"data": {
                        "Title": "Permutation Part 01",
                        "download_link": "https://appx-transcoded-videos-mcdn.akamai.net.in/videos/refreshed/master.m3u8"
                    }})
                raise AssertionError("Unexpected Yodha endpoint: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=fake,
            user_id="user-1", token="test-token",
            extra={"base": "https://yodha.example.in", "provider_config": {}},
        )
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._yodha_folder_extract(row, "batch-1", "Test batch")
        self.assertEqual(fake.detail_calls, 2)
        self.assertEqual(fake.detail_headers.get("source"), "website")
        self.assertEqual(fake.detail_headers.get("User-ID"), "user-1")
        self.assertTrue(any(item["url"].endswith("/videos/refreshed/master.m3u8")
                            for item in result["items"]))
        self.assertFalse(any("remained rate-limited" in warning for warning in result["warnings"]))

    def test_yodha_refreshes_more_than_eight_stale_video_rows(self):
        class FakeResponse:
            status_code = 200
            headers = {}

            def __init__(self, payload):
                self.payload = payload

            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_ids = []

            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": []})
                if url.endswith("/get/folder_contentsv3"):
                    if params.get("start") != "0":
                        return FakeResponse({"data": []})
                    rows = [{
                        "id": "video-{}".format(i),
                        "Title": "Lesson {}".format(i),
                        "material_type": "VIDEO",
                        "download_link": (
                            "https://appx-recordings-mcdn.akamai.net.in/drm/old-{0}/720p/drm-hls/master.m3u8.m3u8".format(i)
                            if i % 2 else
                            "https://appx-transcoded-videos-mcdn.akamai.net.in/videos/old-{0}/master.m3u8".format(i)
                        ),
                    } for i in range(10)]
                    return FakeResponse({"data": rows})
                if url.endswith("/get/fetchVideoDetailsById"):
                    video_id = params.get("video_id")
                    self.detail_ids.append(video_id)
                    return FakeResponse({"data": {
                        "Title": "Refreshed " + str(video_id),
                        "download_link": "https://appx-transcoded-videos-mcdn.akamai.net.in/videos/refreshed-{}/master.m3u8".format(video_id),
                    }})
                raise AssertionError("Unexpected Yodha endpoint: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=fake,
            user_id="user-1", token="test-token",
            extra={"base": "https://yodha.example.in", "provider_config": {}},
        )
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._yodha_folder_extract(row, "batch-1", "Test batch")

        self.assertEqual(len(fake.detail_ids), 10)
        self.assertEqual(len(result["items"]), 10)
        self.assertTrue(all("/videos/refreshed-" in item["url"] for item in result["items"]))
        self.assertFalse(any("detail lookup limit" in warning.lower()
                             for warning in result["warnings"]))



    def test_classx_edge_token_expiry_detection(self):
        import time
        from urllib.parse import quote
        past = int(time.time()) - 60
        future = int(time.time()) + 3600
        expired = "https://transcoded-videos-legacy.classx.co.in/videos/a/master.m3u8?edge-cache-token=URLPrefix=x~Expires={}~Signature=y".format(past)
        fresh = "https://transcoded-videos.classx.co.in/videos/a/master.m3u8?edge-cache-token=URLPrefix=x~Expires={}~Signature=y".format(future)
        malformed = "https://transcoded-videos.classx.co.in/videos/a/master.m3u8?edge-cache-token=broken"
        static_expired = "https://static-db.appx.co.in/uploadvideo2/a.mp4?URLPrefix=x&Expires={}&KeyName=k&Signature=s".format(past)
        static_fresh = "https://static-db.appx.co.in/uploadvideo2/a.mp4?URLPrefix=x&Expires={}&KeyName=k&Signature=s".format(future)
        self.assertTrue(studio_provider_adapters._edge_cache_url_expired(expired))
        self.assertFalse(studio_provider_adapters._edge_cache_url_expired(fresh))
        self.assertTrue(studio_provider_adapters._edge_cache_url_expired(malformed))
        self.assertTrue(studio_provider_adapters._edge_cache_url_expired(static_expired))
        self.assertFalse(studio_provider_adapters._edge_cache_url_expired(static_fresh))

    def test_yodha_refreshes_dead_static_db_host_to_current_mp4_host(self):
        class FakeResponse:
            status_code = 200
            headers = {}
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": []})
                if url.endswith("/get/folder_contentsv3"):
                    if params.get("start") != "0":
                        return FakeResponse({"data": []})
                    return FakeResponse({"data": [{
                        "id": "static-db-404", "Title": "Old static DB lesson",
                        "material_type": "VIDEO",
                        "download_link": "https://static-db.appx.co.in/uploadvideo2/old.mp4?URLPrefix=x&Expires=9999999999&Signature=old"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    return FakeResponse({"data": {
                        "Title": "Old static DB lesson",
                        "download_link": "https://static-db.appx.co.in/uploadvideo2/refreshed.mp4?URLPrefix=x&Expires=9999999999&Signature=still-old-host",
                        "download_links": [{
                            "url": "https://appx-content-v2.classx.co.in/uploadvideo2/2026-12-20/yodhaapp_db/refreshed.mp4"
                        }]
                    }})
                raise AssertionError("Unexpected Yodha endpoint: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=fake,
            user_id="user-1", token="test-token",
            extra={"base": "https://yodha.example.in", "provider_config": {}},
        )
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._yodha_folder_extract(row, "batch-1", "Test batch")
        self.assertEqual(fake.detail_calls, 1)
        self.assertEqual(len(result["items"]), 1)
        self.assertIn("appx-content-v2.classx.co.in", result["items"][0]["url"])

    def test_yodha_refreshes_short_lived_legacy_classx_url(self):
        class FakeResponse:
            status_code = 200
            headers = {}
            def __init__(self, payload): self.payload = payload
            def json(self): return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse({"data": []})
                if url.endswith("/get/folder_contentsv3"):
                    if params.get("start") != "0":
                        return FakeResponse({"data": []})
                    return FakeResponse({"data": [{
                        "id": "legacy-01", "Title": "Legacy signed lesson",
                        "material_type": "VIDEO",
                        "download_link": "https://transcoded-videos-legacy.classx.co.in/videos/yodhaapp-data/old/master.m3u8?edge-cache-token=old"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    return FakeResponse({"data": {
                        "Title": "Legacy signed lesson",
                        "download_link": "https://transcoded-videos-v2.classx.co.in/videos/yodhaapp-data/refreshed/master.m3u8"
                    }})
                raise AssertionError("Unexpected Yodha endpoint: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=fake,
            user_id="user-1", token="test-token",
            extra={"base": "https://yodha.example.in", "provider_config": {}},
        )
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._yodha_folder_extract(row, "batch-1", "Test batch")
        self.assertEqual(fake.detail_calls, 1)
        self.assertEqual(len(result["items"]), 1)
        self.assertIn("transcoded-videos-v2.classx.co.in", result["items"][0]["url"])

    def test_yodha_excludes_stale_url_when_detail_api_is_rate_limited(self):
        class FakeResponse:
            headers = {}
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.payload = payload
            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
            def get(self, url, params=None, **kwargs):
                params = params or {}
                if url.endswith("/get/coursenew_by_idv2"):
                    return FakeResponse(200, {"data": []})
                if url.endswith("/get/folder_contentsv3"):
                    if params.get("start") != "0":
                        return FakeResponse(200, {"data": []})
                    return FakeResponse(200, {"data": [{
                        "id": "race-03", "Title": "RACE lecture - 03 (Questions)",
                        "material_type": "VIDEO",
                        "download_link": "https://appx-transcoded-videos-mcdn.akamai.net.in/videos/old/master-7501729.620660875.m3u8"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    return FakeResponse(429, {"message": "rate limited"})
                raise AssertionError("Unexpected Yodha endpoint: " + url)

        fake = FakeSession()
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=fake,
            user_id="user-1", token="test-token",
            extra={"base": "https://yodha.example.in", "provider_config": {}},
        )
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._yodha_folder_extract(row, "batch-1", "Test batch")
        self.assertEqual(fake.detail_calls, 2)
        self.assertEqual(result["items"], [])
        self.assertTrue(any("stale CDN URLs were excluded" in warning and "after 1 retries" in warning
                            for warning in result["warnings"]))

    def test_periodic_pathshala_media_aliases_linked_fields_and_504_retry(self):
        row = studio_provider_adapters.ProviderSession(
            slug="periodic-pathshala", kind="periodicpathshala", http=None,
            user_id="user-1", token="test-token",
            extra={"base": "https://periodicpathshalaapi.akamai.net.in",
                   "catalog": {"batch-1": {
                       "lc_id": "linked-1",
                       "lc_api_url": "https://linked.example.in/api"
                   }}},
        )
        linked = studio_provider_adapters._periodic_linked_params(row, "batch-1")
        self.assertEqual(linked, {
            "linked_course_id": "linked-1",
            "lc_app_api_url": "linked.example.in",
        })

        items, seen = [], set()
        studio_provider_adapters._periodic_walk_resources({
            "Title": "Reference lesson",
            "download_link2": "https://cdn.example.in/lesson.mp4",
            "download_links": ["https://cdn.example.in/lesson-2.m3u8"],
            "links": ["https://cdn.example.in/notes.pdf"],
        }, items, seen)
        self.assertEqual(len(items), 3)
        self.assertEqual({item["type"] for item in items}, {"video", "pdf"})

        class FakeResponse:
            headers = {}
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.payload = payload
            def json(self):
                return self.payload

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.detail_calls = 0
                self.detail_params = None
            def get(self, url, params=None, **kwargs):
                if url.endswith("/get/folder_contentsv3"):
                    return FakeResponse(200, {"data": [{
                        "id": "video-1", "Title": "Lesson 1", "material_type": "VIDEO"
                    }]})
                if url.endswith("/get/fetchVideoDetailsById"):
                    self.detail_calls += 1
                    self.detail_params = params
                    if self.detail_calls == 1:
                        return FakeResponse(504, {"message": "gateway timeout"})
                    return FakeResponse(200, {"data": {
                        "Title": "Lesson 1",
                        "download_link": "https://cdn.example.in/lesson-1.mp4"
                    }})
                raise AssertionError("Unexpected Periodic Pathshala endpoint: " + url)

        fake = FakeSession()
        row.http = fake
        with patch.object(studio_provider_adapters.time, "sleep", lambda _seconds: None):
            result = studio_provider_adapters._periodic_folder_extract(row, "batch-1", "Test batch")
        self.assertEqual(fake.detail_calls, 2)
        self.assertEqual(fake.detail_params["linked_course_id"], "linked-1")
        self.assertEqual(fake.detail_params["lc_app_api_url"], "linked.example.in")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["url"], "https://cdn.example.in/lesson-1.mp4")

if __name__ == "__main__":
    unittest.main()


class YodhaLegacyHeaderTests(unittest.TestCase):
    def test_raw_token_keeps_empty_user_id_on_legacy_subject_requests(self):
        row = studio_provider_adapters.ProviderSession(
            slug="yodha", kind="appx_universal", http=object(),
            user_id="", token="test-bearer-token",
        )
        headers = studio_provider_adapters._appx_legacy_headers(row)
        self.assertEqual(headers["User-ID"], "")
        self.assertEqual(headers["Authorization"], "test-bearer-token")
        self.assertEqual(headers["source"], "website")

    def test_other_appx_hosts_keep_synthetic_user_id_fallback(self):
        row = studio_provider_adapters.ProviderSession(
            slug="appx-universal", kind="appx_universal", http=object(),
            user_id="", token="test-bearer-token",
        )
        self.assertEqual(studio_provider_adapters._appx_legacy_headers(row)["User-ID"], "-2")
