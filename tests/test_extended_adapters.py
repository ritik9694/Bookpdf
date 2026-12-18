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


class SelectionWaySession:
    def __init__(self):
        self.headers = {}
        self.calls = []
    def get(self, url, timeout=None):
        self.calls.append(url)
        if url.endswith("/my-purchases"):
            return FakeResponse({"data": [
                {"type": "LiveCourse", "productSlug": "maths-special-1", "name": "Maths Special"},
                {"type": "TestSeries", "productSlug": "not-a-course", "name": "Mock test"}
            ]})
        if url.endswith("/livecourse/maths-special-1"):
            return FakeResponse({"data": {"name": "Maths Special"}})
        if url.endswith("/livecourse-content/maths-special-1"):
            return FakeResponse({"data": {"folders": [
                {"name": "Algebra", "subjectName": "Maths", "resources": [
                    {"name": "Lecture 1", "video_url": "https://cdn.example.in/lesson.m3u8"},
                    {"name": "Notes", "pdf_url": "https://cdn.example.in/notes.pdf"}
                ]}
            ]}})
        raise AssertionError(url)


class SelectionWayAdapterTests(unittest.TestCase):
    def test_existing_jwt_purchases_and_nested_resource_extraction(self):
        fake = SelectionWaySession()
        with patch.object(studio_extended_adapters.requests, "Session", lambda: fake):
            import base64, json
            payload = base64.urlsafe_b64encode(json.dumps({"sub": "account-1234", "userId": "user-123"}).encode()).decode().rstrip("=")
            jwt = "eyJhbGciOiJub25lIn0." + payload + ".signature"
            login = studio_extended_adapters.selectionway_login("", "", jwt)
            row = type("Row", (), {"http": fake, "token": login["token"],
                                   "user_id": login["user_id"], "extra": login["extra"]})()
            batches = studio_extended_adapters.selectionway_batches(row)
            self.assertEqual(batches, [{"id": "maths-special-1", "name": "Maths Special"}])
            result = studio_extended_adapters.selectionway_extract(row, "maths-special-1")
            self.assertEqual(result["count"], 2)
            self.assertEqual({x["type"] for x in result["items"]}, {"video", "pdf"})
            self.assertIn("userId", fake.headers)

    def test_phone_pin_payload_and_jwt_response(self):
        class AuthSession(SelectionWaySession):
            def post(self, url, json=None, headers=None, timeout=None):
                self.calls.append((url, json))
                return FakeResponse({"status": "success", "data": {"token": "eyJ.fake.token"}})
        fake = AuthSession()
        with patch.object(studio_extended_adapters.requests, "Session", lambda: fake):
            login = studio_extended_adapters.selectionway_login("9876543210", "1234", "")
            self.assertEqual(login["token"], "eyJ.fake.token")
            self.assertEqual(fake.calls[0][1], {"phone_number": "9876543210", "pin": "1234"})




class VideoCryptSession:
    def __init__(self):
        self.headers = {}
        self.calls = []
    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if url.endswith("/course/get_courses"):
            return FakeResponse({"data": {"courses": [
                {"course_id": 77, "course_name": "VC Demo Batch"}
            ]}})
        raise AssertionError(url)
    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        if url.endswith("/course/get_master_data"):
            return FakeResponse({"data": {"subjects": [{
                "subject_name": "Maths", "chapters": [{
                    "name": "Algebra", "videos": [
                        {"title": "Lecture 1", "video_url": "https://cdn.example.in/vc.m3u8"},
                        {"title": "Notes", "pdf_url": "https://cdn.example.in/vc.pdf"}
                    ]
                }]
            }]}})
        if url.endswith("/content/get_folder_list"):
            return FakeResponse({"data": []})
        raise AssertionError(url)


class VideoCryptAdapterTests(unittest.TestCase):
    def test_login_catalog_and_manifest_for_both_app_ids(self):
        fake = VideoCryptSession()
        with patch.object(studio_extended_adapters.requests, "Session", lambda: fake):
            for slug, app_id in (("videocrypt", "166"), ("studylab", "655")):
                login = studio_extended_adapters.videocrypt_login(slug, "user.jwt.token", "12345")
                self.assertEqual(login["extra"]["app_id"], app_id)
                row = type("Row", (), {"http": fake, "token": login["token"],
                    "user_id": login["user_id"], "extra": login["extra"]})()
                batches = studio_extended_adapters.videocrypt_batches(row)
                self.assertEqual(batches[0]["id"], "77")
                result = studio_extended_adapters.videocrypt_extract(row, "77")
                self.assertEqual(result["count"], 2)
                self.assertEqual({x["type"] for x in result["items"]}, {"video", "pdf"})
                self.assertEqual(fake.headers["Userid"], "12345")


class GraphyAdapterTests(unittest.TestCase):
    def test_graphy_mid_key_catalog_and_manifest(self):
        class Fake:
            headers = {}
            def __init__(self): self.calls=[]
            def get(self,url,params=None,timeout=None):
                self.calls.append(url)
                if url.endswith("/s/courses"): return FakeResponse({"data":{"courses":[{"id":8,"title":"Graphy Demo"}]}})
                if url.endswith("/s/courses/8/items"): return FakeResponse({"data":[{"title":"Lesson","video_url":"https://cdn.example.in/a.m3u8"},{"title":"Notes","pdf_url":"https://cdn.example.in/a.pdf"}]})
                raise AssertionError(url)
        fake=Fake()
        with patch.object(studio_extended_adapters.requests,"Session",lambda:fake):
            result=studio_extended_adapters.graphy_login("https://demo.graphy.com","","","tenant|key")
            row=type("Row",(),{"http":fake,"extra":result["extra"]})()
            self.assertEqual(studio_extended_adapters.graphy_batches(row)[0]["id"],"8")
            extracted=studio_extended_adapters.graphy_extract(row,"8")
            self.assertEqual(extracted["count"],2)


class UtkarshCipherTests(unittest.TestCase):
    def test_utkarsh_decrypts_configured_aes_payload(self):
        import os, base64, json
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad
        key=b"0123456789abcdef"; iv=b"abcdef0123456789"
        raw=base64.b64encode(AES.new(key,AES.MODE_CBC,iv).encrypt(pad(json.dumps({"courses":[{"id":1,"name":"Course"}]}).encode(),16))).decode()
        with patch.dict(os.environ,{"UTK_AES_KEY":key.hex(),"UTK_AES_IV":iv.hex()}):
            self.assertEqual(studio_extended_adapters._utkarsh_decrypt(raw)["courses"][0]["id"],1)
