"""Telegram channel publisher with server-side media ingestion.

HLS playlists are downloaded/remuxed with ffmpeg and PDFs/direct videos are
downloaded to temporary files before multipart upload to Telegram. The bot
token never leaves the server. Only publish media the account is authorized
to redistribute.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

API = "https://api.telegram.org/bot{}"
_lock = threading.RLock()
_jobs: dict[str, dict[str, Any]] = {}
_active: dict[str, threading.Event] = {}
_pause_events: dict[str, threading.Event] = {}
CHUNK_SIZE = 256 * 1024


def _token() -> str:
    value = os.environ.get("BOT_TOKEN", "").strip()
    if not value:
        raise RuntimeError("BOT_TOKEN is not configured on the Studio server.")
    return value


def _retry_delay(payload: dict[str, Any], response: requests.Response) -> float | None:
    if response.status_code != 429 and payload.get("error_code") != 429:
        return None
    params = payload.get("parameters") or {}
    try:
        return max(1.0, min(float(params.get("retry_after", 5)), 120.0))
    except (TypeError, ValueError):
        return 5.0


def _call(
    method: str,
    data: dict[str, Any],
    timeout: int = 60,
    files: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = API.format(_token()) + "/" + method
    for attempt in range(6):
        response = requests.post(url, data=data, files=files, timeout=timeout)
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("Telegram returned a non-JSON response.")
        delay = _retry_delay(payload, response)
        if delay is not None:
            if attempt == 5:
                raise RuntimeError("Telegram rate limit persisted after retries.")
            time.sleep(delay)
            if files:
                for upload in files.values():
                    upload[1].seek(0)
            continue
        if not response.ok or not payload.get("ok"):
            description = str(payload.get("description") or "Telegram API request failed")
            raise RuntimeError(description[:300])
        return payload.get("result") or {}
    raise RuntimeError("Telegram request could not be completed.")


def check_channel(chat_id: str) -> dict[str, Any]:
    chat_id = chat_id.strip()
    if not chat_id or len(chat_id) > 128:
        raise ValueError("Enter a channel username such as @mychannel or a numeric channel ID.")
    me = _call("getMe", {})
    chat = _call("getChat", {"chat_id": chat_id})
    member = _call("getChatMember", {"chat_id": chat_id, "user_id": me["id"]})
    status = member.get("status", "unknown")
    return {
        "bot": "@" + me.get("username", ""),
        "bot_name": me.get("first_name", "Bot"),
        "channel": chat.get("title") or chat.get("username") or chat_id,
        "chat_id": str(chat.get("id", chat_id)),
        "status": status,
        "can_post": status in ("administrator", "creator") and member.get("can_post_messages", status == "creator") is not False,
    }


def _caption(name: str, batch_name: str, kind: str) -> str:
    label = "PDF" if kind == "pdf" else "VIDEO"
    return "{}\n{}\n{}".format(name[:180], batch_name[:120], label)[:1000]


def _wait_if_paused(pause: threading.Event, cancel: threading.Event) -> None:
    while pause.is_set() and not cancel.is_set():
        time.sleep(0.25)
    if cancel.is_set():
        raise InterruptedError("Publishing cancelled.")


def _headers(item: dict[str, Any]) -> dict[str, str]:
    raw = item.get("headers")
    if not isinstance(raw, dict):
        return {}
    safe: dict[str, str] = {}
    for key, value in raw.items():
        key, value = str(key).strip(), str(value).strip()
        if key and len(key) <= 80 and len(value) <= 4096 and "\r" not in key + value and "\n" not in key + value:
            safe[key] = value
    return safe


def _download(
    url: str,
    destination: Path,
    headers: dict[str, str],
    pause: threading.Event,
    cancel: threading.Event,
    max_bytes: int,
) -> int:
    total = 0
    with requests.get(url, headers=headers, stream=True, timeout=(20, 45), allow_redirects=True) as response:
        response.raise_for_status()
        declared = response.headers.get("Content-Length")
        if declared and int(declared) > max_bytes:
            raise ValueError("Media exceeds the configured Telegram upload limit.")
        with destination.open("wb") as output:
            for chunk in response.iter_content(CHUNK_SIZE):
                _wait_if_paused(pause, cancel)
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Media exceeds the configured Telegram upload limit.")
                output.write(chunk)
    if total == 0:
        raise ValueError("The media URL returned an empty file.")
    return total


def _ffmpeg_hls(
    url: str,
    destination: Path,
    headers: dict[str, str],
    pause: threading.Event,
    cancel: threading.Event,
    max_bytes: int,
) -> int:
    header_text = "".join("{}: {}\r\n".format(k, v) for k, v in headers.items())
    base = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error"]
    if header_text:
        base += ["-headers", header_text]
    base += ["-i", url, "-c", "copy", "-movflags", "+faststart", str(destination)]
    process = subprocess.Popen(base, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        while process.poll() is None:
            _wait_if_paused(pause, cancel)
            if destination.exists() and destination.stat().st_size > max_bytes:
                process.terminate()
                raise ValueError("Converted video exceeds the configured Telegram upload limit.")
            time.sleep(0.5)
        stderr = process.stderr.read()[-1800:] if process.stderr else ""
        if process.returncode != 0 or not destination.exists() or destination.stat().st_size == 0:
            raise RuntimeError("HLS conversion failed: " + (stderr.strip() or "ffmpeg could not read this stream."))
        size = destination.stat().st_size
        if size > max_bytes:
            raise ValueError("Converted video exceeds the configured Telegram upload limit.")
        return size
    except Exception:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        raise
    finally:
        if process.stderr:
            process.stderr.close()


def _publish_one(
    chat_id: str,
    batch_name: str,
    item: dict[str, Any],
    pause: threading.Event,
    cancel: threading.Event,
) -> str:
    name = str(item.get("name") or item.get("title") or "Resource")[:180]
    url = str(item.get("url") or item.get("link") or "").strip()
    kind = str(item.get("type") or "").lower()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Skipped invalid HTTP(S) resource URL.")
    if kind not in ("pdf", "video"):
        text = "{}\n{}\n{}".format(name, batch_name[:120], url)
        _call("sendMessage", {"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": "false"})
        return "link"

    max_mb = int(os.environ.get("TELEGRAM_MAX_UPLOAD_MB", "49"))
    if max_mb < 1 or max_mb > 2000:
        raise ValueError("TELEGRAM_MAX_UPLOAD_MB must be between 1 and 2000.")
    max_bytes = max_mb * 1024 * 1024
    headers = _headers(item)
    is_pdf = kind == "pdf" or ".pdf" in parsed.path.lower()
    is_hls = not is_pdf and (".m3u8" in parsed.path.lower() or "mpegurl" in str(item.get("mime_type", "")).lower())

    with tempfile.TemporaryDirectory(prefix="bookpdf-publish-") as temp:
        if is_pdf:
            path = Path(temp) / "resource.pdf"
            _download(url, path, headers, pause, cancel, max_bytes)
            _wait_if_paused(pause, cancel)
            with path.open("rb") as handle:
                _call("sendDocument", {"chat_id": chat_id, "caption": _caption(name, batch_name, "pdf")},
                      timeout=180, files={"document": (name[:80] + ".pdf", handle, "application/pdf")})
            return "document"

        path = Path(temp) / "resource.mp4"
        if is_hls:
            _ffmpeg_hls(url, path, headers, pause, cancel, max_bytes)
        else:
            _download(url, path, headers, pause, cancel, max_bytes)
        _wait_if_paused(pause, cancel)
        with path.open("rb") as handle:
            _call("sendVideo", {"chat_id": chat_id, "caption": _caption(name, batch_name, "video"),
                                "supports_streaming": "true"},
                  timeout=240, files={"video": (name[:80] + ".mp4", handle, "video/mp4")})
        return "video"


def _run(job_id: str, chat_id: str, batch_name: str, items: list[dict[str, Any]], pause: threading.Event, cancel: threading.Event) -> None:
    with _lock:
        job = _jobs[job_id]
        job["state"] = "running"
    for index, item in enumerate(items):
        try:
            _wait_if_paused(pause, cancel)
            result_type = _publish_one(chat_id, batch_name, item, pause, cancel)
            with _lock:
                job["sent"] += 1
                if result_type == "link":
                    job["link_posts"] += 1
                elif result_type == "video":
                    job["video"] += 1
                else:
                    job["document"] += 1
        except InterruptedError:
            break
        except Exception as exc:
            with _lock:
                job["failed"] += 1
                if len(job["errors"]) < 30:
                    job["errors"].append({"name": str(item.get("name") or "Resource")[:120], "error": str(exc)[:260]})
        with _lock:
            job["processed"] = index + 1
        if not cancel.is_set():
            time.sleep(0.5)
    with _lock:
        job["state"] = "cancelled" if cancel.is_set() else "completed"
        job["finished_at"] = time.time()
    _active.pop(job_id, None)
    _pause_events.pop(job_id, None)


def start_job(chat_id: str, batch_name: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    if not items:
        raise ValueError("The active batch has no resources to publish.")
    if len(items) > 2000:
        raise ValueError("A single publish job is limited to 2,000 resources.")
    check = check_channel(chat_id)
    if not check["can_post"]:
        raise ValueError("Bot is not an administrator with channel posting permission.")
    job_id = uuid.uuid4().hex
    pause, cancel = threading.Event(), threading.Event()
    job = {
        "job_id": job_id, "state": "queued", "channel": check["channel"],
        "total": len(items), "processed": 0, "sent": 0, "failed": 0,
        "video": 0, "document": 0, "link_posts": 0, "errors": [],
        "created_at": time.time(),
    }
    with _lock:
        _jobs[job_id] = job
        _active[job_id] = cancel
        _pause_events[job_id] = pause
    thread = threading.Thread(target=_run, args=(job_id, check["chat_id"], batch_name, items, pause, cancel), daemon=True)
    thread.start()
    return dict(job)


def job_status(job_id: str) -> dict[str, Any]:
    with _lock:
        if job_id not in _jobs:
            raise KeyError("Publish job not found.")
        return dict(_jobs[job_id])


def pause_job(job_id: str, paused: bool) -> dict[str, Any]:
    if job_id not in _jobs or job_id not in _active:
        raise KeyError("This publish job is no longer active.")
    event = _pause_events.get(job_id)
    if not event:
        raise KeyError("Publish job control is unavailable.")
    event.set() if paused else event.clear()
    with _lock:
        _jobs[job_id]["state"] = "paused" if paused else "running"
        return dict(_jobs[job_id])


def cancel_job(job_id: str) -> dict[str, Any]:
    event = _active.get(job_id)
    if not event:
        raise KeyError("This publish job is no longer active.")
    event.set()
    with _lock:
        _jobs[job_id]["state"] = "cancelling"
        return dict(_jobs[job_id])
