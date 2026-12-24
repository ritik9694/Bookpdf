"""Provider adapters used by the Studio HTTP API.

Only adapters implemented here are exposed as web-ready. Telegram handlers remain
independent and are not imported from this module.
"""
import base64
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List

import cloudscraper
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad


MG_BASE = "https://mgconceptapi.classx.co.in"
MG_KEY = b"638udh3829162018"
SESSION_TTL_SECONDS = 30 * 60
_MAX_ITEMS = 12000


def decode_mgconcept(value: str) -> str:
    encrypted, encoded_iv = value.rsplit(":", 1)
    ciphertext = base64.b64decode(encrypted, validate=True)
    iv = base64.b64decode(encoded_iv, validate=True)
    if not ciphertext or len(ciphertext) % AES.block_size or len(iv) != AES.block_size:
        raise ValueError("Invalid encrypted resource payload")
    cipher = AES.new(MG_KEY, AES.MODE_CBC, iv)
    return unpad(cipher.decrypt(ciphertext), AES.block_size).decode("utf-8")


@dataclass
class MGSession:
    user_id: str
    token: str
    http: Any
    expires_at: float


_sessions: Dict[str, MGSession] = {}


def _json_response(response: Any, step: str) -> Dict[str, Any]:
    if response.status_code != 200:
        raise ValueError("{} failed (HTTP {})".format(step, response.status_code))
    try:
        data = response.json()
    except ValueError:
        raise ValueError("{} returned an invalid response".format(step))
    if not isinstance(data, dict) or data.get("status") is False:
        message = data.get("message", "provider rejected the request") if isinstance(data, dict) else "invalid provider response"
        raise ValueError("{} failed: {}".format(step, str(message)[:180]))
    return data


def _session(session_id: str) -> MGSession:
    row = _sessions.get(session_id)
    if not row or row.expires_at <= time.time():
        _sessions.pop(session_id, None)
        raise ValueError("Session expired. Please sign in again.")
    row.expires_at = time.time() + SESSION_TTL_SECONDS
    return row


def login(email: str, password: str) -> Dict[str, Any]:
    if not email.strip() or not password:
        raise ValueError("Email/phone and password are required.")
    http = cloudscraper.create_scraper()
    headers = {
        "Auth-Key": "appxapi", "User-Id": "-2", "Authorization": "",
        "User_app_category": "", "Language": "en",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "okhttp/4.9.1",
    }
    response = http.post(
        MG_BASE + "/post/userLogin",
        data={"email": email.strip(), "password": password},
        headers=headers, timeout=(8, 25),
    )
    payload = _json_response(response, "Login")
    user_data = payload.get("data") or {}
    user_id, token = user_data.get("userid"), user_data.get("token")
    if not user_id or not token:
        raise ValueError("Login response did not include a valid session.")
    http.headers.update({
        "Host": "mgconceptapi.classx.co.in",
        "Client-Service": "Appx", "Auth-Key": "appxapi",
        "User-Id": str(user_id), "Authorization": str(token),
        "User-Agent": "okhttp/4.9.1",
    })
    session_id = uuid.uuid4().hex
    _sessions[session_id] = MGSession(str(user_id), str(token), http, time.time() + SESSION_TTL_SECONDS)
    return {"session_id": session_id, "expires_in": SESSION_TTL_SECONDS}


def batches(session_id: str) -> List[Dict[str, str]]:
    row = _session(session_id)
    response = row.http.get(MG_BASE + "/get/mycourse", params={"userid": row.user_id}, timeout=(8, 25))
    data = _json_response(response, "Batch list").get("data")
    if not isinstance(data, list):
        raise ValueError("Provider returned an invalid batch list.")
    return [{"id": str(x.get("id", "")), "name": str(x.get("course_name", "Untitled batch"))}
            for x in data if isinstance(x, dict) and x.get("id")]


def extract(session_id: str, batch_id: str) -> Dict[str, Any]:
    row = _session(session_id)
    if not batch_id.strip() or len(batch_id) > 100:
        raise ValueError("A valid batch ID is required.")

    def get(path: str, params: Dict[str, str], label: str) -> Dict[str, Any]:
        response = row.http.get(MG_BASE + path, params=params, timeout=(8, 30))
        return _json_response(response, label)

    detail = get("/get/course_by_id", {"id": batch_id}, "Batch detail").get("data") or []
    title = str(detail[0].get("course_name", "MGConcept Batch")) if isinstance(detail, list) and detail else "MGConcept Batch"
    subject_data = get("/get/allsubjectfrmlivecourseclass", {"courseid": batch_id}, "Subject list").get("data")
    if not isinstance(subject_data, list):
        raise ValueError("Provider returned an invalid subject list.")

    items = []
    warnings = []
    rate_limited = False
    video_detail_rate_limited = False

    def get_topic_content(params: Dict[str, str]) -> Dict[str, Any]:
        # Topic-content is the provider's rate-limited endpoint. Retry only
        # this request, honoring Retry-After and using bounded backoff.
        response = None
        for attempt in range(4):
            response = row.http.get(
                MG_BASE + "/get/livecourseclassbycoursesubtopconceptapiv3",
                params=params,
                timeout=(8, 30),
            )
            if response.status_code != 429:
                return _json_response(response, "Topic content")
            if attempt == 3:
                break
            retry_after = response.headers.get("Retry-After")
            delay = None
            if retry_after:
                try:
                    delay = max(0.0, float(retry_after))
                except (TypeError, ValueError):
                    try:
                        from email.utils import parsedate_to_datetime
                        delay = max(0.0, parsedate_to_datetime(retry_after).timestamp() - time.time())
                    except (TypeError, ValueError, OverflowError):
                        delay = None
            if delay is None:
                delay = (3, 8, 15)[attempt]
            time.sleep(min(delay, 90.0))
        return _json_response(response, "Topic content")

    for subject in subject_data:
        if not isinstance(subject, dict) or not subject.get("subjectid"):
            continue
        subject_id = str(subject["subjectid"])
        topics_data = get("/get/alltopicfrmlivecourseclass",
                          {"courseid": batch_id, "subjectid": subject_id}, "Topic list").get("data")
        if not isinstance(topics_data, list):
            warnings.append("Skipped subject {}: invalid topic response".format(subject_id))
            continue
        for topic in topics_data:
            if not isinstance(topic, dict) or not topic.get("topicid"):
                continue
            topic_id = str(topic["topicid"])
            try:
                content_data = get_topic_content({
                    "courseid": batch_id, "subjectid": subject_id,
                    "topicid": topic_id, "start": "-1",
                }).get("data")
            except Exception as exc:
                warnings.append("Topic {} content unavailable: {}.".format(topic_id, str(exc)[:120]))
                if "HTTP 429" in str(exc):
                    warnings.append("Provider rate limit persisted after bounded retries; remaining topic requests were paused. Re-run extraction after the provider cooldown.")
                    rate_limited = True
                    break
                continue
            if not isinstance(content_data, list):
                warnings.append("Skipped topic {}: invalid content response".format(topic_id))
                continue
            for resource in content_data:
                if not isinstance(resource, dict):
                    continue
                name = str(resource.get("Title") or "Untitled")

                # The topic-list endpoint can return retired AppX CDN URLs.
                # Resolve each video by its provider video ID using the same
                # website detail endpoint used by current AppX extractors.
                # Keep the original encrypted link as a fallback only when the
                # provider does not return a fresh URL.
                video_encrypted = resource.get("download_link")
                video_id = resource.get("id")
                if video_id and video_encrypted and not video_detail_rate_limited:
                    try:
                        detail_headers = {
                            "Client-Service": "Appx",
                            "source": "website",
                            "Auth-Key": "appxapi",
                            "Authorization": row.token,
                            "User-ID": row.user_id,
                            "User-Id": row.user_id,
                        }
                        detail_params = {
                            "course_id": batch_id,
                            "video_id": str(video_id),
                            "ytflag": "0",
                            "folder_wise_course": "0",
                        }
                        detail_response = None
                        for attempt in range(4):
                            detail_response = row.http.get(
                                MG_BASE + "/get/fetchVideoDetailsById",
                                params=detail_params,
                                headers=detail_headers,
                                timeout=(8, 30),
                            )
                            if detail_response.status_code != 429:
                                break
                            if attempt == 3:
                                video_detail_rate_limited = True
                                warnings.append(
                                    "Video-detail API remained rate-limited after bounded retries; remaining fresh URL lookups were paused. Topic URLs were retained as fallback."
                                )
                                break
                            retry_after = detail_response.headers.get("Retry-After")
                            delay = None
                            if retry_after:
                                try:
                                    delay = max(0.0, float(retry_after))
                                except (TypeError, ValueError):
                                    try:
                                        from email.utils import parsedate_to_datetime
                                        delay = max(0.0, parsedate_to_datetime(retry_after).timestamp() - time.time())
                                    except (TypeError, ValueError, OverflowError):
                                        delay = None
                            if delay is None:
                                delay = (3, 8, 15)[attempt]
                            time.sleep(min(delay, 90.0))
                        if not video_detail_rate_limited or (detail_response and detail_response.status_code != 429):
                            detail_payload = _json_response(detail_response, "Video detail")
                            detail_payload_data = detail_payload.get("data")
                            if isinstance(detail_payload_data, list):
                                detail_payload_data = next((x for x in detail_payload_data if isinstance(x, dict)), None)
                            if isinstance(detail_payload_data, dict):
                                fresh = detail_payload_data.get("download_link")
                                if fresh:
                                    video_encrypted = fresh
                                else:
                                    encrypted_links = detail_payload_data.get("encrypted_links") or []
                                    for link in encrypted_links:
                                        if isinstance(link, dict) and link.get("path"):
                                            video_encrypted = link["path"]
                                            break
                                name = str(detail_payload_data.get("Title") or name)
                    except Exception as exc:
                        warnings.append(
                            "Fresh URL lookup failed for {} ({}); using topic URL fallback.".format(
                                name[:60], str(exc)[:100]
                            )
                        )

                for key, kind, encrypted in (
                    ("download_link", "video", video_encrypted),
                    ("pdf_link", "pdf", resource.get("pdf_link")),
                ):
                    if not encrypted:
                        continue
                    try:
                        url = decode_mgconcept(str(encrypted))
                        if not url.startswith(("https://", "http://")):
                            raise ValueError("Decoded resource is not an HTTP URL")
                        items.append({
                            "name": name, "url": url, "type": kind,
                            "subject": str(subject.get("subject_name", "")),
                            "topic": str(topic.get("topic_name", "")),
                            "batch_id": batch_id,
                        })
                    except Exception:
                        warnings.append("Could not decode {} ({})".format(name[:80], key))
                    if len(items) >= _MAX_ITEMS:
                        warnings.append("Stopped at the {} resource safety limit.".format(_MAX_ITEMS))
                        return {"batch": {"id": batch_id, "name": title}, "items": items, "warnings": warnings}
        if rate_limited:
            break
    return {"batch": {"id": batch_id, "name": title}, "items": items, "warnings": warnings}


def logout(session_id: str) -> bool:
    return _sessions.pop(session_id, None) is not None
