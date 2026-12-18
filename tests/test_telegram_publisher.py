import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import telegram_publisher as publisher


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.ok = status < 400

    def json(self):
        return self._payload


class TelegramPublisherTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"BOT_TOKEN": "test-token", "TELEGRAM_MAX_UPLOAD_MB": "2"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_hls_is_remuxed_and_uploaded_as_video(self):
        captured = {}

        def fake_remux(url, destination, headers, pause, cancel, max_bytes):
            Path(destination).write_bytes(b"fake-mp4")
            captured["source"] = url
            captured["headers"] = headers
            return 8

        def fake_call(method, data, timeout=60, files=None):
            captured["method"] = method
            captured["data"] = data
            captured["file_field"] = next(iter(files))
            captured["filename"] = files[next(iter(files))][0]
            captured["file_bytes"] = files[next(iter(files))][1].read()
            return {}

        with patch.object(publisher, "_ffmpeg_hls", side_effect=fake_remux), \
             patch.object(publisher, "_call", side_effect=fake_call):
            result = publisher._publish_one(
                "-100123", "Demo course",
                {"name": "Lesson 1", "type": "video",
                 "url": "https://cdn.example.test/master.m3u8",
                 "headers": {"Referer": "https://provider.example.test/"}},
                __import__("threading").Event(), __import__("threading").Event()
            )

        self.assertEqual(result, "video")
        self.assertEqual(captured["source"], "https://cdn.example.test/master.m3u8")
        self.assertEqual(captured["method"], "sendVideo")
        self.assertEqual(captured["file_field"], "video")
        self.assertEqual(captured["file_bytes"], b"fake-mp4")
        self.assertEqual(captured["headers"]["Referer"], "https://provider.example.test/")

    def test_pdf_is_downloaded_then_multipart_uploaded(self):
        captured = {}

        def fake_download(url, destination, headers, pause, cancel, max_bytes):
            Path(destination).write_bytes(b"%PDF-fake")
            return 9

        def fake_call(method, data, timeout=60, files=None):
            captured["method"] = method
            captured["field"] = next(iter(files))
            captured["bytes"] = files["document"][1].read()
            return {}

        with patch.object(publisher, "_download", side_effect=fake_download), \
             patch.object(publisher, "_call", side_effect=fake_call):
            result = publisher._publish_one(
                "-100123", "Demo course",
                {"name": "Notes", "type": "pdf", "url": "https://cdn.example.test/notes.pdf"},
                __import__("threading").Event(), __import__("threading").Event()
            )

        self.assertEqual(result, "document")
        self.assertEqual(captured["method"], "sendDocument")
        self.assertEqual(captured["field"], "document")
        self.assertEqual(captured["bytes"], b"%PDF-fake")

    def test_telegram_429_waits_and_retries(self):
        calls = []
        responses = [
            FakeResponse({"ok": False, "error_code": 429,
                          "parameters": {"retry_after": 2},
                          "description": "Too Many Requests"}, 429),
            FakeResponse({"ok": True, "result": {"message_id": 7}})
        ]

        def fake_post(*args, **kwargs):
            calls.append(1)
            return responses.pop(0)

        with patch.object(publisher.requests, "post", side_effect=fake_post), \
             patch.object(publisher.time, "sleep") as sleep:
            result = publisher._call("sendMessage", {"chat_id": "1", "text": "ok"})

        self.assertEqual(result["message_id"], 7)
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(2.0)


if __name__ == "__main__":
    unittest.main()
