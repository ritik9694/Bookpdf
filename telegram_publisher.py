"""Telegram channel publishing for Bookpdf Studio.

Uses the bot token only on the server. Remote HTTP(S) URLs are handed to the
Telegram Bot API; HLS playlists are posted as links because Telegram cannot
ingest an .m3u8 playlist as a video file.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import requests

API = "https://api.telegram.org/bot{}"
_lock = threading.RLock()
_jobs: dict[str, dict[str, Any]] = {}
_active: dict[str, threading.Event] = {}


def _token() -> str:
    import os
    value = os.environ.get("BOT_TOKEN", "").strip()
    if not value:
        raise RuntimeError("BOT_TOKEN is not configured on the Studio server.")
    return value


def _call(method: str, data: dict[str, Any], timeout: int = 35) -> dict[str, Any]:
    response = requests.post(API.format(_token()) + "/" + method, data=data, timeout=timeout)
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned a non-JSON response.")
    if not response.ok or not payload.get("ok"):
        description = str(payload.get("description") or "Telegram API request failed")
        raise RuntimeError(description[:300])
    return payload.get("result") or {}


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


def _caption(name: str, batch_name: str, url: str, kind: str) -> str:
    label = "PDF" if kind == "pdf" else ("VIDEO LINK (HLS)" if ".m3u8" in url.lower() else "VIDEO")
    caption = "{}\n{}\n{}".format(name[:180], batch_name[:120], label)
    return caption[:1000]


def _publish_one(chat_id: str, batch_name: str, item: dict[str, Any]) -> str:
    name = str(item.get("name") or item.get("title") or "Resource")[:180]
    url = str(item.get("url") or item.get("link") or "").strip()
    kind = str(item.get("type") or "").lower()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Skipped invalid HTTP(S) resource URL.")
    caption = _caption(name, batch_name, url, kind)
    # Telegram can fetch public PDF and direct MP4 URLs. HLS playlists cannot
    # be sent as Telegram video media, so preserve the resource as a link post.
    if kind == "pdf" or ".pdf" in parsed.path.lower():
        _call("sendDocument", {"chat_id": chat_id, "document": url, "caption": caption})
        return "document"
    if kind == "video" and ".m3u8" not in parsed.path.lower() and (".mp4" in parsed.path.lower() or ".mov" in parsed.path.lower()):
        _call("sendVideo", {"chat_id": chat_id, "video": url, "caption": caption, "supports_streaming": "true"})
        return "video"
    text = "{}\n{}\n{}".format(name, batch_name[:120], url)
    _call("sendMessage", {"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": "false"})
    return "link"


def _run(job_id: str, chat_id: str, batch_name: str, items: list[dict[str, Any]], pause: threading.Event, cancel: threading.Event) -> None:
    with _lock:
        job = _jobs[job_id]
        job["state"] = "running"
    for index, item in enumerate(items):
        while pause.is_set() and not cancel.is_set():
            time.sleep(0.25)
        if cancel.is_set():
            break
        try:
            result_type = _publish_one(chat_id, batch_name, item)
            with _lock:
                job["sent"] += 1
                job[result_type] += 1
                if result_type == "link":
                    job["link_posts"] += 1
        except Exception as exc:
            with _lock:
                job["failed"] += 1
                if len(job["errors"]) < 30:
                    job["errors"].append({"name": str(item.get("name") or "Resource")[:120], "error": str(exc)[:260]})
        with _lock:
            job["processed"] = index + 1
        # Avoid hammering Telegram and reduce flood-wait risk.
        time.sleep(1.0)
    with _lock:
        job["state"] = "cancelled" if cancel.is_set() else "completed"
        job["finished_at"] = time.time()
    _active.pop(job_id, None)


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
    thread = threading.Thread(target=_run, args=(job_id, check["chat_id"], batch_name, items, pause, cancel), daemon=True)
    thread.start()
    # Retain the pause event for the controls endpoint.
    setattr(thread, "_studio_pause", pause)
    _pause_events[job_id] = pause
    return dict(job)


_pause_events: dict[str, threading.Event] = {}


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
