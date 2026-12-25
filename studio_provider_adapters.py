"""Web API adapters ported from the provider flows in NtrRaz/txtExtractor.

Credentials and provider sessions stay in process memory only. This module never
downloads course media; it returns resource URLs for the Studio manifest.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests
import cloudscraper
import studio_extended_adapters
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

MAX_ITEMS = 12000
SESSION_TTL = 30 * 60
APPX_KEY = b"638udh3829162018"
APPX_IV = b"fedcba9876543210"

# Provider hostnames taken from the original provider handlers.
CLASSX = {
    "e1-coaching": ("https://e1coachingcenterapi.classx.co.in", "post/userLogin", "get/mycourse"),
    "vidya-bihar": ("https://vidyabiharapi.teachx.in", "post/userLogin", "get/mycourse"),
    "ocean-gurukul": ("https://oceangurukulsapi.classx.co.in", "post/userLogin", "get/mycourse"),
    "winners-institute": ("https://winnersinstituteapi.classx.co.in", "post/userLogin", "get/mycourse"),
    "rg-vikramjeet": ("https://rgvikramjeetapi.classx.co.in", "post/userLogin", "get/mycourse"),
}
RWA = {
    "rojgar-with-ankit": "https://rozgarapinew.teachx.in",
    "teachx-rojgar": "https://rozgarapinew.teachx.in",
    "the-last-exam": "https://lastexamapi.teachx.in",
    "mission-institute": "https://missionapi.appx.co.in",
    "mission-institute": "https://missionapi.appx.co.in",
}

PENPENCIL = {
    "physics-wallah": {
        "org": "5eb393ee95fab7468a79d189",
        "client": "5eb393ee95fab7468a79d189",
        "version": "12.84",
        "package": "xyz.penpencil.physicswalb",
        "category": "",
        "program": "",
    },
    "khan-gs": {
        "org": "5f439b64d553cc02d283e1b4",
        "client": "5f439b64d553cc02d283e1b4",
        "version": "21.0",
        "package": "xyz.penpencil.khansirofficial",
        "category": "619bedc3394f824a71d8e721",
        "program": "5f476e70a64b4a00ddd81379",
    },
}


@dataclass
class ProviderSession:
    slug: str
    kind: str
    http: Any
    user_id: str = ""
    token: str = ""
    expires_at: float = 0.0
    extra: Optional[Dict[str, Any]] = None


_SESSIONS: Dict[str, ProviderSession] = {}


def _json(resp: Any, label: str) -> Dict[str, Any]:
    """Decode normal JSON and the HTML-wrapped JSON responses used by some AppX hosts."""
    if resp.status_code < 200 or resp.status_code >= 300:
        raise ValueError(f"{label} failed (HTTP {resp.status_code})")
    data = None
    try:
        data = resp.json()
    except Exception:
        raw = str(getattr(resp, "text", "") or getattr(resp, "content", "") or "").strip()
        # Some gateways wrap an otherwise valid JSON body in <pre>, <html> or
        # a script/template shell. Decode the first complete JSON value without
        # executing or trusting any embedded HTML/JavaScript.
        for candidate in (raw, raw.replace("&quot;", '"').replace("&amp;", "&")):
            starts = [p for p in (candidate.find("{"), candidate.find("[")) if p >= 0]
            for start in sorted(starts):
                try:
                    data, _ = json.JSONDecoder().raw_decode(candidate[start:])
                    break
                except Exception:
                    continue
            if data is not None:
                break
    if isinstance(data, list):
        data = {"data": data}
    if not isinstance(data, dict):
        raise ValueError(f"{label} returned invalid JSON (plain or HTML-wrapped).")
    if data.get("status") is False or data.get("success") is False:
        raise ValueError(str(data.get("message") or data.get("msg") or f"{label} rejected")[:180])
    return data


def _safe_url(value: Any) -> str:
    value = str(value or "").strip()
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return value


def _yodha_retry_after(response: Any, attempt: int) -> float:
    """Return a bounded delay for a Yodha HTTP 429 response."""
    raw = ""
    headers = getattr(response, "headers", {}) or {}
    try:
        raw = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
    except Exception:
        raw = ""
    try:
        delay = float(raw)
    except (TypeError, ValueError):
        delay = float(2 ** (attempt + 1))
    return max(1.0, min(delay, 180.0))


def _item(items: list, name: Any, url: Any, kind: str, **meta: Any) -> None:
    link = _safe_url(url)
    if not link or len(items) >= MAX_ITEMS:
        return

    # AppX/ClassX APIs sometimes put PDF URLs in download_link rather than
    # pdf_link. Trust the actual URL path extension over the source field name.
    # urlparse().path intentionally ignores signed query parameters such as
    # URLPrefix, Expires and Signature.
    path = urlparse(link).path.lower()
    if path.endswith(".pdf"):
        kind = "pdf"
    elif path.endswith((".m3u8", ".mp4", ".m4v", ".mov", ".webm")):
        kind = "video"

    items.append({"name": str(name or "Untitled resource")[:240],
                  "url": link, "type": kind, **meta})


def _decrypt_appx(value: Any) -> str:
    """Decode AppX media URLs in fixed-IV or IV-prefixed AES-CBC form."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    direct = _safe_url(raw)
    if direct:
        return direct

    def decode64(part: str) -> bytes:
        compact = str(part or "").strip().replace(" ", "+")
        compact += "=" * (-len(compact) % 4)
        return base64.b64decode(compact.encode("ascii"), altchars=b"-_", validate=False)

    candidates = []
    if ":" in raw:
        encrypted, iv64 = raw.rsplit(":", 1)
        try:
            iv, ciphertext = decode64(iv64), decode64(encrypted)
            if len(iv) == AES.block_size and ciphertext and len(ciphertext) % AES.block_size == 0:
                candidates.append((ciphertext, iv))
        except Exception:
            pass
    try:
        ciphertext = decode64(raw)
        if ciphertext and len(ciphertext) % AES.block_size == 0:
            candidates.append((ciphertext, APPX_IV))
    except Exception:
        pass

    for ciphertext, iv in candidates:
        try:
            plain = unpad(AES.new(APPX_KEY, AES.MODE_CBC, iv).decrypt(ciphertext), AES.block_size)
            url = _safe_url(plain.decode("utf-8").strip())
            if url:
                return url
        except Exception:
            continue
    return ""


def _decrypt_appx_plaintext(value: Any) -> str:
    """Decrypt an AppX AES-CBC field to text, including non-URL key payloads."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    # The reference AppX V2 handler decrypts the first colon-delimited part
    # with the provider's fixed IV; keep this helper separate from URL parsing.
    encoded = raw.split(":", 1)[0].strip().replace(" ", "+")
    encoded += "=" * (-len(encoded) % 4)
    try:
        ciphertext = base64.b64decode(encoded.encode("ascii"), altchars=b"-_", validate=False)
        if not ciphertext or len(ciphertext) % AES.block_size:
            return ""
        plaintext = unpad(
            AES.new(APPX_KEY, AES.MODE_CBC, APPX_IV).decrypt(ciphertext),
            AES.block_size,
        )
        return plaintext.decode("utf-8").strip()
    except Exception:
        return ""


def _decrypt_appx_media_key(value: Any) -> str:
    """Decode the encrypted AppX link key used alongside encrypted_links.path."""
    plaintext = _decrypt_appx_plaintext(value)
    if not plaintext:
        return ""
    encoded = plaintext.strip().replace(" ", "+")
    encoded += "=" * (-len(encoded) % 4)
    try:
        decoded = base64.b64decode(encoded.encode("ascii"), altchars=b"-_", validate=False)
        return decoded.decode("utf-8").strip()
    except Exception:
        return ""


def _appx_value(item: Dict[str, Any], *names: str) -> Any:
    """Read AppX payload fields case-insensitively across host variants."""
    indexed = {str(key).lower(): value for key, value in item.items()}
    for name in names:
        value = indexed.get(name.lower())
        if value not in (None, ""):
            return value
    return ""


def _store(row: ProviderSession) -> Dict[str, Any]:
    sid = uuid.uuid4().hex
    row.expires_at = time.time() + SESSION_TTL
    _SESSIONS[sid] = row
    return {"session_id": sid, "expires_in": SESSION_TTL}


def _get(session_id: str) -> ProviderSession:
    row = _SESSIONS.get(session_id)
    if not row or row.expires_at <= time.time():
        _SESSIONS.pop(session_id, None)
        raise ValueError("Session expired. Please sign in again.")
    row.expires_at = time.time() + SESSION_TTL
    return row


def logout(session_id: str) -> bool:
    return _SESSIONS.pop(session_id, None) is not None


def _vidyagram_rows(payload: Any) -> List[Dict[str, Any]]:
    rows = _find_array(payload)
    return [x for x in rows if isinstance(x, dict)]


def _vidyagram_name(item: Dict[str, Any]) -> str:
    for key in ("name", "title", "courseName", "course_name", "batchName",
                "batch_name", "lessonName", "lesson_name", "fileName", "file_name"):
        value = item.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()[:240]
    return "Vidyagram resource"


def _vidyagram_id(item: Dict[str, Any]) -> str:
    for key in ("_id", "id", "courseId", "course_id", "courseID",
                "batchId", "batch_id", "folderId", "folder_id"):
        value = item.get(key)
        if value not in (None, "") and not isinstance(value, (dict, list)):
            return str(value)
    return ""


def _vidyagram_media_url(value: Any) -> str:
    """Accept provider-returned HTTP(S) URLs or simple Base64 URL wrappers.

    Encrypted/DRM payloads are intentionally not decrypted or converted into
    access to media the authenticated account cannot play.
    """
    raw = str(value or "").strip()
    direct = _safe_url(raw)
    if direct:
        return direct
    compact = raw.replace(" ", "+")
    if not compact or len(compact) > 16384:
        return ""
    try:
        padded = compact + "=" * (-len(compact) % 4)
        decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
        return _safe_url(decoded.decode("utf-8").strip())
    except Exception:
        return ""


def _vidyagram_media_kind(url: str, field: str, value: Dict[str, Any]) -> str:
    path = urlparse(url).path.lower()
    key = field.lower().replace("-", "_")
    declared = str(value.get("resourceType") or value.get("resource_type") or
                   value.get("contentType") or value.get("content_type") or
                   value.get("type") or value.get("kind") or "").lower()
    mime = str(value.get("mimeType") or value.get("mime_type") or "").lower()
    if path.endswith(".pdf") or "pdf" in key or "pdf" in declared or mime == "application/pdf":
        return "pdf"
    if (path.endswith((".m3u8", ".mp4", ".m4v", ".mov", ".webm", ".mpd")) or
            any(token in key for token in ("video", "stream", "playback")) or
            any(token in declared for token in ("video", "lecture", "recording")) or
            mime.startswith("video/")):
        return "video"
    if (any(token in key for token in ("document", "ebook", "e_book", "note", "attachment")) or
            any(token in declared for token in ("document", "ebook", "e_book", "book", "notes", "handout"))):
        return "pdf"
    return "other"


def _vidyagram_walk(row: ProviderSession, value: Any, items: list, visited: set,
                     subject: str = "", topic: str = "",
                     diagnostics: Optional[Dict[str, Any]] = None,
                     seen_urls: Optional[set] = None) -> None:
    if len(items) >= MAX_ITEMS:
        return
    if seen_urls is None:
        seen_urls = set()
    if isinstance(value, list):
        for child in value:
            _vidyagram_walk(row, child, items, visited, subject, topic,
                            diagnostics, seen_urls)
        return
    if not isinstance(value, dict):
        return

    def first_text(*keys: str) -> str:
        for key in keys:
            candidate = value.get(key)
            if isinstance(candidate, (str, int, float)) and str(candidate).strip():
                return str(candidate).strip()
        return ""

    here_subject = first_text("subjectName", "subject_name", "subjectTitle",
                              "subject_title", "subject") or subject
    here_topic = first_text("topicName", "topic_name", "topicTitle",
                            "topic_title", "chapterName", "chapter_name") or topic
    media_fields = {
        "download_link", "downloadlink", "download_url", "downloadurl",
        "pdf_link", "pdflink", "pdf_url", "pdfurl", "video_url", "videourl",
        "file_url", "fileurl", "media_url", "mediaurl", "stream_url",
        "streamurl", "play_url", "playurl", "url", "src", "link"
    }
    display_name = _vidyagram_name(value)
    for key, child in value.items():
        if not isinstance(child, str) or not child.strip():
            continue
        normalized_key = str(key).lower().replace("-", "_")
        url = _vidyagram_media_url(child)
        if url and url not in seen_urls:
            kind = _vidyagram_media_kind(url, normalized_key, value)
            if kind != "other":
                _item(items, display_name, url, kind,
                      subject=here_subject, topic=here_topic)
                seen_urls.add(url)
            elif diagnostics is not None and normalized_key in media_fields:
                diagnostics["unclassified_media_fields"] = diagnostics.get("unclassified_media_fields", 0) + 1
        elif not url and normalized_key in media_fields and diagnostics is not None:
            diagnostics["unresolved_media_fields"] = diagnostics.get("unresolved_media_fields", 0) + 1

    # Follow explicit folder IDs only; do not treat every content ID as a folder.
    folder_kind = str(value.get("type") or value.get("kind") or
                      value.get("resourceType") or value.get("contentType") or "").lower()
    folder_id = str(value.get("folderId") or value.get("folder_id") or
                    value.get("directoryId") or value.get("directory_id") or
                    (value.get("id") or value.get("_id")
                     if folder_kind in ("folder", "directory", "course_folder",
                                        "course-folder", "coursefolder")
                     else "") or "")
    if folder_id and folder_id not in visited and len(visited) < 500:
        visited.add(folder_id)
        base = "https://backend.vidyagramar.com"
        folder_payload = None
        errors = []
        # Support both observed folder route shapes while keeping the request
        # inside the authenticated session (Bearer token/cookies remain attached).
        for path in ("/api/course-folders/" + folder_id,
                     "/courses/folder/" + folder_id):
            try:
                response = row.http.get(base + path, timeout=30)
                folder_payload = _json(response, "Vidyagram folder")
                break
            except Exception as exc:
                errors.append(str(exc)[:100])
        if folder_payload is not None:
            _vidyagram_walk(row, folder_payload, items, visited,
                            here_subject, here_topic, diagnostics, seen_urls)
        elif diagnostics is not None:
            diagnostics["folder_lookup_failures"] = diagnostics.get("folder_lookup_failures", 0) + 1

    for key, child in value.items():
        if isinstance(child, (dict, list)):
            key_lower = str(key).lower()
            child_subject = (here_subject or _vidyagram_name(child)
                             if "subject" in key_lower and isinstance(child, dict)
                             else here_subject or (str(key) if "subject" in key_lower else subject))
            child_topic = (here_topic or _vidyagram_name(child)
                           if any(x in key_lower for x in ("topic", "chapter", "lesson", "unit"))
                           and isinstance(child, dict)
                           else here_topic or (str(key) if any(x in key_lower for x in
                                ("topic", "chapter", "lesson", "unit")) else topic))
            _vidyagram_walk(row, child, items, visited, child_subject,
                            child_topic, diagnostics, seen_urls)



def _vidyagram_path_extract(row: ProviderSession, batch_id: str,
                            selected: Dict[str, Any]) -> Dict[str, Any]:
    """Extract an authenticated Vidyagram course through its course/folder/playback APIs.

    Folder traversal uses the provider's path-of-folder-names contract. Playback
    URLs are resolved just-in-time for each class and are never synthesized.
    """
    base = "https://backend.vidyagramar.com/api"
    user_id = str(row.user_id or "0").strip() or "0"
    warnings: List[str] = []
    items: List[Dict[str, Any]] = []
    seen_urls = set()
    visited_paths = set()
    visited_classes = set()

    detail = _json(row.http.post(
        base + "/courses/by-id-2",
        json={"userId": user_id, "id": str(batch_id)},
        timeout=30,
    ), "Vidyagram course details")
    detail_data = detail.get("data") if isinstance(detail.get("data"), dict) else {}
    title = str(detail_data.get("title") or _vidyagram_name(selected) or
                ("Batch " + str(batch_id))).strip()

    def add_pdf_resources(value: Any, prefix: str, subject: str, topic: str) -> None:
        """Collect only provider-declared/document-shaped PDFs, preserving signed URLs."""
        if isinstance(value, dict):
            display_name = (value.get("title") or value.get("name") or
                            value.get("fileName") or value.get("file_name") or prefix)
            for key, child in value.items():
                key_lower = str(key).lower()
                candidates = child if isinstance(child, list) else [child]
                for candidate in candidates:
                    if not isinstance(candidate, str):
                        if isinstance(candidate, (dict, list)):
                            add_pdf_resources(candidate, str(display_name), subject, topic)
                        continue
                    link = _vidyagram_media_url(candidate)
                    is_document_field = any(part in key_lower for part in
                                            ("pdf", "document", "ebook", "e_book", "note", "attachment"))
                    is_pdf_url = bool(link and urlparse(link).path.lower().endswith(".pdf"))
                    if (link and (is_document_field or is_pdf_url) and
                            _vidyagram_media_kind(link, key_lower, value) == "pdf" and
                            link not in seen_urls):
                        _item(items, display_name, link, "pdf",
                              subject=subject, topic=topic,
                              source_provider="vidyagram")
                        seen_urls.add(link)
        elif isinstance(value, list):
            for child in value:
                add_pdf_resources(child, prefix, subject, topic)

    def walk(path_parts: List[str], depth: int = 0) -> None:
        if depth > 8 or len(visited_paths) >= 500 or len(items) >= MAX_ITEMS:
            return
        path_key = tuple(path_parts)
        if path_key in visited_paths:
            return
        visited_paths.add(path_key)
        params = {"userId": user_id}
        if path_parts:
            params["path"] = json.dumps(path_parts, ensure_ascii=False)
        payload = _json(row.http.get(
            base + "/courses/" + str(batch_id) + "/folder",
            params=params,
            timeout=30,
        ), "Vidyagram course folder")
        folder_data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        subject = path_parts[0] if path_parts else "General"
        topic = path_parts[1] if len(path_parts) > 1 else "General"

        classes = folder_data.get("classes") or []
        for cls in classes:
            if not isinstance(cls, dict) or len(items) >= MAX_ITEMS:
                continue
            class_id = str(cls.get("classId") or cls.get("_id") or cls.get("id") or "").strip()
            class_title = str(cls.get("title") or cls.get("name") or "Vidyagram class").strip()
            if not class_id or class_id in visited_classes:
                continue
            visited_classes.add(class_id)

            # Preserve PDFs/notes from class metadata without trusting any
            # cached video URL; the playback endpoint below is the fresh source.
            add_pdf_resources(cls, class_title, subject, topic)

            try:
                playback = _json(row.http.get(
                    base + "/classes/" + class_id + "/playback",
                    timeout=25,
                ), "Vidyagram class playback")
                playback_data = playback.get("data") if isinstance(playback.get("data"), dict) else {}
                # The backend may return the signed HLS URL under different
                # playback field names. Use only URL fields from this response;
                # never synthesize, re-sign, or rewrite Bunny CDN tokens.
                playback_candidates = []
                for media_key in ("url", "playbackUrl", "playback_url", "hlsUrl",
                                  "hls_url", "videoUrl", "video_url", "streamUrl",
                                  "stream_url", "bcdnUrl", "bcdn_url", "bunnyUrl",
                                  "bunny_url", "signedUrl", "signed_url", "src"):
                    candidate = _vidyagram_media_url(playback_data.get(media_key))
                    if not candidate:
                        continue
                    candidate_path = urlparse(candidate).path.lower()
                    if (candidate_path.endswith((".m3u8", ".mp4", ".m4v", ".webm", ".mpd")) or
                            media_key.lower() not in ("url", "src")):
                        # Prefer an upstream-issued Bunny path-token URL when
                        # the response exposes both forms. Never convert or
                        # re-sign a query-token URL locally.
                        path_token = "/bcdn_token=" in candidate_path
                        playback_candidates.append((1 if path_token else 0, candidate))
                media_url = max(playback_candidates, key=lambda x: x[0])[1] if playback_candidates else ""
                if media_url and media_url not in seen_urls:
                    _item(items, class_title, media_url, "video",
                          subject=subject, topic=topic,
                          source_provider="vidyagram",
                          source_item_id=class_id,
                          source_course_id=str(batch_id))
                    seen_urls.add(media_url)
                elif not media_url:
                    message = str(playback.get("msg") or playback.get("message") or
                                  "Playback response did not contain data.url")
                    warnings.append("{}: {}".format(class_title[:80], message[:120]))
            except Exception as exc:
                warnings.append("{}: {}".format(class_title[:80], str(exc)[:140]))

        folders = folder_data.get("folders") or []
        if isinstance(folders, list):
            folders = sorted(
                (x for x in folders if isinstance(x, dict)),
                key=lambda x: int(x.get("position") or 0)
                if str(x.get("position") or "0").lstrip("-").isdigit() else 0,
            )
            for folder in folders:
                folder_name = str(folder.get("name") or "").strip()
                if folder_name:
                    # Match the provider's reference adapter's polite traversal
                    # cadence and avoid hammering the folder endpoint.
                    time.sleep(0.15)
                    walk(path_parts + [folder_name], depth + 1)

    walk([])
    if len(visited_paths) >= 500:
        warnings.append("Stopped after the 500-folder safety limit.")
    if len(items) >= MAX_ITEMS:
        warnings.append("Stopped at the 12,000-resource safety limit.")
    if not items:
        warnings.append("No authorized video/PDF URLs were returned. Check course entitlement and the Vidyagram playback response.")
    return {"batch": {"id": str(batch_id), "name": title},
            "items": items, "warnings": warnings}

def _vidyagram_catalog(row: ProviderSession) -> List[Dict[str, str]]:
    base = "https://backend.vidyagramar.com"
    payload = _json(row.http.get(base + "/api/courses/active", timeout=30),
                    "Vidyagram batch list")
    rows = _vidyagram_rows(payload)
    # Include the e-book library as a selectable, authenticated resource group.
    rows.append({"id": "VG-EBOOKS-PACK",
                 "name": "Vidyagram E-Books & PDFs"})
    row.extra["catalog"] = rows
    result = []
    seen = set()
    for item in rows:
        ident = _vidyagram_id(item)
        if ident and ident not in seen:
            seen.add(ident)
            result.append({"id": ident, "name": _vidyagram_name(item)})
    return result


def _appx_universal_login(slug, username, password, token, provider_config, user_id=""):
    base = str((provider_config or {}).get("base_url") or "").strip().rstrip("/")
    parsed = urlparse(base)
    if not base.startswith("https://") or not parsed.hostname or parsed.path not in ("", "/") or parsed.query:
        raise ValueError("Enter an HTTPS institute API origin without a path.")
    http = cloudscraper.create_scraper()
    headers = {
        "Client-Service": "Appx", "Auth-Key": "appxapi", "User-ID": "-2",
        "Authorization": "", "User_app_category": "", "Language": "en",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "okhttp/4.9.1", "Accept-Encoding": "gzip, deflate",
    }
    # Yodha's current web player uses the Windows AppX client profile for
    # its folder-based course tree and video-detail endpoints.
    if slug == "yodha":
        headers.update({"Source": "windows", "Device-Type": ""})
    auth = str(token or "").strip().removeprefix("Bearer ").strip()
    uid = str(user_id or "").strip() or "-2"
    if not auth:
        identity, secret = str(username or "").strip(), password
        if "*" in identity and not secret:
            identity, secret = identity.split("*", 1)
        if not identity or not secret:
            raise ValueError("Enter ID*Password or an access token.")
        errors = []
        for path in ("/post/userLogin", "/post/login"):
            try:
                response = http.post(base + path, data={"email": identity, "password": secret},
                                     headers=headers, timeout=(8, 25))
                payload = _json(response, "AppX login")
                # AppX hosts normally return data.userid + data.token, but some
                # institutes wrap these under user/profile/result objects. Search
                # the full decoded response instead of assuming one fixed envelope.
                candidate_uid = _find_user_id(payload)
                candidate_auth = _find_token(payload)
                if not candidate_uid and isinstance(payload.get("data"), dict):
                    candidate_uid = _find_user_id(payload.get("data"), True)
                if candidate_uid and candidate_auth:
                    uid, auth = str(candidate_uid), str(candidate_auth)
                    break
                errors.append("Login response did not contain both user ID and token.")
            except Exception as exc:
                errors.append(str(exc)[:120])
        if not auth:
            raise ValueError("AppX login failed: " + (errors[-1] if errors else "no supported login response"))
    else:
        # The reference Yodha AppX token flow sends an empty User-ID header.
        # A synthetic "-2" (or guessed JWT claim) can make legacy subject
        # requests return data=[] despite the token being accepted elsewhere.
        if slug == "yodha":
            uid = str(user_id or "").strip()
        else:
            try:
                part = auth.split(".")[1]
                part += "=" * (-len(part) % 4)
                claims = json.loads(base64.urlsafe_b64decode(part.encode()).decode())
                uid = str(claims.get("userid") or claims.get("user_id") or
                          claims.get("userId") or user_id or "-2")
            except Exception:
                uid = str(user_id or "-2")
    http.headers.update({
        "Client-Service": "Appx", "Auth-Key": "appxapi", "User-ID": uid,
        "Authorization": auth, "User_app_category": "", "Language": "en",
        "Host": parsed.hostname, "User-Agent": "okhttp/4.9.1",
        **({"Source": "windows", "Device-Type": ""} if slug == "yodha" else {}),
    })
    return _store(ProviderSession(
        slug, "appx_universal", http, uid, auth,
        extra={"base": base, "provider_config": dict(provider_config or {})},
    ))



def _vidyagram_login(username: str, password: str, token: str = "", user_id: str = "") -> Dict[str, Any]:
    """Use the exact TeachX login contract from the original Txtextractor Vidyagram handler."""
    base = "https://vidyabiharapi.teachx.in"
    http = cloudscraper.create_scraper()
    auth = str(token or "").strip().removeprefix("Bearer ").strip()
    uid = str(user_id or "").strip()
    if not auth:
        identity, secret = str(username or "").strip(), password
        if "*" in identity and not secret:
            identity, secret = identity.split("*", 1)
        if not identity or not secret:
            raise ValueError("Enter Vidyagram ID*Password or an existing access token.")
        # Match plugins/vidya.py: form-urlencoded POST to userLogin. Do not
        # try generic AppX aliases or the unsupported /post/login fallback.
        login_headers = {
            "Auth-Key": "appxapi",
            "User-Id": "-2",
            "Authorization": "",
            "User_app_category": "",
            "Language": "en",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept-Encoding": "gzip, deflate",
            "User-Agent": "okhttp/4.9.1",
        }
        response = http.post(
            base + "/post/userLogin",
            data={"email": identity, "password": secret},
            headers=login_headers,
            timeout=(8, 30),
        )
        if response.status_code < 200 or response.status_code >= 300:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    for key in ("message", "msg", "error", "detail"):
                        value = body.get(key)
                        if isinstance(value, str) and value.strip():
                            detail = value.strip()
                            break
                        if isinstance(value, list):
                            detail = "; ".join(str(x) for x in value[:3])[:140]
                            break
            except Exception:
                pass
            detail = re.sub(
                r"(?i)(password|token|authorization|cookie|email|mobile|phone)\s*[:=]\s*[^,; ]+",
                r"\1=[redacted]", detail
            )
            suffix = f": {detail[:140]}" if detail else ""
            if response.status_code >= 500 and not detail:
                suffix = ". TeachX login service returned a server error; this is not proof of an incorrect password."
            raise ValueError(f"Vidyagram login failed (HTTP {response.status_code}){suffix}")
        payload = _json(response, "Vidyagram login")
        uid = str(_find_user_id(payload) or uid).strip()
        auth = str(_find_token(payload) or "").strip()
        if not uid or not auth:
            raise ValueError("Vidyagram login response did not contain both userid and token.")
    if not auth:
        raise ValueError("A valid Vidyagram access token is required.")
    http.headers.update({
        "Host": "vidyabiharapi.teachx.in",
        "Client-Service": "Appx",
        "Auth-Key": "appxapi",
        "User-Id": uid or "-2",
        "Authorization": auth,
    })
    return _store(ProviderSession(
        "vidyagram", "appx_universal", http, uid or "-2", auth,
        extra={
            "base": base,
            "provider_config": {
                "base_url": base,
                "legacy_appx_flow": True,
                "skip_course_detail": True,
                "omit_concept_id": True,
            },
        },
    ))


def _periodic_pathshala_login(username: str, password: str, provider_config: Dict[str, Any]) -> Dict[str, Any]:
    """Website-compatible login for Periodic Pathshala's authenticated API."""
    base = str(provider_config.get("base_url") or "https://periodicpathshalaapi.akamai.net.in").rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/") or parsed.query:
        raise ValueError("Periodic Pathshala requires its HTTPS API origin.")
    identity, secret = str(username or "").strip(), password
    # The shared Studio form also supports the common ID*Password input
    # convention used by the original provider handlers.
    if "*" in identity and not secret:
        identity, secret = identity.split("*", 1)
    if not identity or not secret:
        raise ValueError("Enter your registered mobile/email and password, or use ID*Password in the first field.")
    # Periodic Pathshala is hosted on the AppX platform. Use the same
    # required AppX gateway headers as the original txtExtractor handlers.
    http = requests.Session()
    http.headers.update({
        "Client-Service": "Appx",
        "Auth-Key": "appxapi",
        "User-ID": "-2",
        "Authorization": "",
        "User_app_category": "",
        "Language": "en",
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, deflate",
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Device-Type": "",
        "is-safari": "0",
    })
    response = http.post(base + "/post/userLogin",
                         data={"email": identity, "password": secret},
                         timeout=(8, 30))
    if response.status_code < 200 or response.status_code >= 300:
        # Surface only a short, non-sensitive server diagnostic. Never log or
        # return the raw body because some gateways may echo submitted fields.
        detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                for key in ("message", "msg", "error", "detail"):
                    value = body.get(key)
                    if isinstance(value, str) and value.strip():
                        detail = value.strip()
                        break
                    if isinstance(value, list):
                        detail = "; ".join(str(x) for x in value[:3])[:140]
                        break
        except Exception:
            pass
        detail = re.sub(r"(?i)(password|token|authorization|cookie)\s*[:=]\s*[^,; ]+", r"\1=[redacted]", detail)
        suffix = f": {detail[:160]}" if detail else ""
        raise ValueError(f"Periodic Pathshala website login failed (HTTP {response.status_code}){suffix}")
    payload = _json(response, "Periodic Pathshala website login")
    auth = _find_token(payload)
    uid = _find_user_id(payload)
    if not auth and not http.cookies:
        message = str(payload.get("message") or payload.get("msg") or "")
        if "captcha" in message.lower():
            raise ValueError("Periodic Pathshala requires a CAPTCHA challenge. CAPTCHA automation is not supported.")
        raise ValueError("Website login response did not contain a session token or session cookie.")
    if auth:
        http.headers["Authorization"] = auth
    if uid:
        http.headers["User-ID"] = uid
    # The official Periodic Pathshala website uses AppX's default
    # source=website profile. It switches to source=windows only when the
    # configured website host is explicitly listed in web_windowsdomains.
    # This adapter targets the website flow, so do not impersonate the Windows
    # client or add browser-only headers that the official helper does not send.
    http.headers.pop("Source", None)
    http.headers.pop("Device-Type", None)
    http.headers.pop("X-Requested-With", None)
    http.headers["source"] = "website"
    return _store(ProviderSession(
        "periodic-pathshala", "periodicpathshala", http, uid, auth,
        extra={"base": base, "catalog": {}},
    ))


def _periodic_rows(payload: Any) -> List[Dict[str, Any]]:
    return [x for x in _find_array(payload) if isinstance(x, dict)]


def _periodic_id(item: Dict[str, Any]) -> str:
    for key in ("id", "course_id", "courseId", "courseid", "_id", "batch_id", "batchId"):
        value = item.get(key)
        if value not in (None, "") and not isinstance(value, (dict, list)):
            return str(value)
    return ""


def _periodic_name(item: Dict[str, Any]) -> str:
    return str(item.get("course_name") or item.get("courseName") or item.get("batch_name") or
               item.get("batchName") or item.get("name") or item.get("title") or "Untitled batch")


def _periodic_catalog(row: ProviderSession) -> List[Dict[str, str]]:
    base = row.extra["base"]
    payload = _json(row.http.get(base + "/get/courselistnewv2",
                                 params={"start": "-1"}, timeout=30),
                    "Periodic Pathshala enrolled batch list")
    found: Dict[str, Dict[str, Any]] = {}
    for item in _periodic_rows(payload):
        ident = _periodic_id(item)
        if ident:
            found.setdefault(ident, item)
    if not found:
        raise ValueError("Periodic Pathshala returned no enrolled courses. Check account access or the website session.")
    row.extra["catalog"] = found
    return [{"id": ident, "name": _periodic_name(item)} for ident, item in found.items()]


def _periodic_walk_resources(value: Any, items: list, seen_urls: set,
                             subject: str = "", topic: str = "") -> None:
    if len(items) >= MAX_ITEMS:
        return
    if isinstance(value, list):
        for child in value:
            _periodic_walk_resources(child, items, seen_urls, subject, topic)
        return
    if not isinstance(value, dict):
        return
    current_subject = str(value.get("subject_name") or value.get("subjectName") or
                           value.get("Subject") or value.get("subject") or subject)
    current_topic = str(value.get("topic_name") or value.get("topicName") or
                        value.get("Title") or value.get("title") or value.get("name") or topic)
    title = str(value.get("Title") or value.get("title") or value.get("name") or
                value.get("topic_name") or value.get("topicName") or "Lesson")
    media_keys = ("video_url", "videoUrl", "download_link", "downloadLink",
                  "download_link2", "downloadLink2", "download_links", "downloadLinks",
                  "embed_url", "embedUrl", "pdf_url", "pdfUrl", "pdf_link", "pdfLink",
                  "pdf_link2", "pdfLink2", "pdf_summary_link", "pdfSummaryLink",
                  "pdf2_summary_link", "pdf2SummaryLink", "file_url", "fileUrl",
                  "file_link", "document_url", "documentUrl", "recording_hls",
                  "recordingHls", "hls_url", "hlsUrl", "path", "backup_url",
                  "backup_url2", "url", "link", "links")
    for key in media_keys:
        raw = value.get(key)
        # AppX responses may expose secondary URLs as arrays of strings rather
        # than a single download_link. Only accept URL-shaped values from known
        # media fields; nested objects are handled by the recursive walk below.
        candidates = raw if isinstance(raw, list) else [raw]
        for candidate in candidates:
            if isinstance(candidate, str) and _safe_url(candidate) and candidate not in seen_urls:
                seen_urls.add(candidate)
                kind = "pdf" if ("pdf" in key.lower() or urlparse(candidate).path.lower().endswith(".pdf")) else "video"
                _item(items, title, candidate, kind, subject=current_subject, topic=current_topic)
    for child in value.values():
        if isinstance(child, (dict, list)):
            _periodic_walk_resources(child, items, seen_urls, current_subject, current_topic)


def _periodic_linked_params(row: ProviderSession, batch_id: str) -> Dict[str, str]:
    """Carry linked-course routing fields exactly as the Periodic Pathshala website does."""
    candidates = []
    catalog = row.extra.get("catalog") or {}
    selected = catalog.get(str(batch_id))
    if isinstance(selected, dict):
        candidates.append(selected)
    detail = row.extra.get("course_detail")
    if isinstance(detail, dict):
        candidates.append(detail)
    linked_id = ""
    linked_api = ""
    for obj in candidates:
        linked_id = linked_id or str(obj.get("linked_course_id") or obj.get("linkedCourseId") or
                                      obj.get("lc_id") or obj.get("lcId") or "")
        linked_api = linked_api or str(obj.get("lc_app_api_url") or obj.get("lcAppApiUrl") or
                                       obj.get("client_api_url") or obj.get("clientApiUrl") or
                                       obj.get("lc_api_url") or obj.get("lcApiUrl") or "")
    # AppX video-detail routing expects lc_app_api_url even when the
    # course is not linked. Omitting the empty parameter can route some
    # tenants to a different handler and produce HTTP 404.
    result = {"lc_app_api_url": ""}
    if linked_api:
        parsed = urlparse(linked_api if "://" in linked_api else "https://" + linked_api)
        linked_api = parsed.netloc or parsed.path
    if linked_id:
        result["linked_course_id"] = linked_id
    if linked_api:
        result["lc_app_api_url"] = linked_api
    return result


def _periodic_folder_extract(row: ProviderSession, batch_id: str, title: str) -> Dict[str, Any]:
    """Traverse accessible course folders; never bypass account permissions."""
    base = row.extra["base"]
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    seen_urls: set = set()
    visited: set = set()
    video_details_unavailable = ""
    linked_params = _periodic_linked_params(row, batch_id)
    # Match the official website helper: video-detail calls send Origin, while
    # folder listing calls use the authenticated session headers without Source.
    website_headers = {"Origin": "https://periodicpathshala.akamai.net.in"}
    # Bulk detail lookups must be paced like normal website navigation. Keep
    # the interval configurable, but never send a tight burst of requests.
    try:
        detail_interval = max(1.0, min(float(os.environ.get("PERIODIC_DETAIL_INTERVAL_SECONDS", "10")), 10.0))
    except (TypeError, ValueError):
        detail_interval = 3.0
    last_detail_request_at = 0.0
    queue: List[tuple] = [("-1", "")]
    while queue and len(visited) < 500 and len(items) < MAX_ITEMS and not video_details_unavailable:
        parent_id, folder_name = queue.pop(0)
        if parent_id in visited:
            continue
        visited.add(parent_id)
        # Match the AppX folder API contract used by the Windows client:
        # windowsapp=true and start=0. The previous 0/-1/all_content=1
        # combination can trigger gateway timeouts on this provider.
        params = {"course_id": batch_id, "parent_id": parent_id,
                  "windowsapp": "true", "start": "0", **linked_params}
        try:
            payload = _json(row.http.get(base + "/get/folder_contentsv3",
                                         params=params, headers=website_headers, timeout=(10, 90)),
                            "Periodic Pathshala folder contents")
        except Exception as exc:
            warnings.append("Folder {} could not be read: {}".format(parent_id, str(exc)[:120]))
            continue
        rows = _periodic_rows(payload)
        if not rows:
            _periodic_walk_resources(payload, items, seen_urls, topic=folder_name)
            continue
        for item in rows:
            _periodic_walk_resources(item, items, seen_urls, topic=folder_name)
            kind = str(item.get("material_type") or item.get("type") or
                       item.get("content_type") or item.get("item_type") or
                       item.get("file_type") or "").lower()
            has_media = any(isinstance(item.get(key), str) and _safe_url(item.get(key))
                            for key in ("video_url", "videoUrl", "download_link", "downloadLink",
                                        "embed_url", "embedUrl", "pdf_url", "pdfUrl", "pdf_link",
                                        "pdfLink", "file_url", "fileUrl", "file_link",
                                        "document_url", "path", "backup_url", "backup_url2",
                                        "url", "link"))
            folder_ref = (item.get("folder_id") or item.get("folderId") or
                          item.get("parent_folder_id") or item.get("parentFolderId"))
            is_folder = (bool(item.get("is_folder")) or bool(item.get("isFolder")) or
                         kind in ("folder", "directory") or "folder" in kind or
                         "directory" in kind or bool(folder_ref and not has_media))
            child_id = str(folder_ref or (item.get("id") if is_folder else "") or "")
            item_title = str(item.get("Title") or item.get("title") or item.get("name") or folder_name)
            if is_folder and child_id and child_id not in visited:
                queue.append((child_id, item_title))
            # AppX folder responses commonly return VIDEO/PDF rows with IDs,
            # not playable URLs. Resolve video IDs through the authenticated
            # provider detail endpoint, then import only actual HTTP(S) links.
            if kind in ("video", "lecture", "recording"):
                video_id = str(item.get("video_id") or item.get("videoId") or item.get("id") or "")
                if video_id and not video_details_unavailable:
                    try:
                        # Match the website's fetchVideoDetailsById parameter
                        # contract. Do not retry 429; pace requests and retry one
                        # transient gateway timeout only.
                        selected_course = (row.extra.get("catalog") or {}).get(str(batch_id), {})
                        course_mode = str(selected_course.get("folder_wise_course") or "1")
                        detail_params = {"course_id": batch_id, "video_id": video_id,
                                          "folder_wise_course": course_mode, "ytflag": "0",
                                          **linked_params}
                        detail_response = None
                        # AppX tenants differ on folder_wise_course (0/1).
                        # Honour the enrolled course metadata first; only try
                        # the alternate documented mode when the provider
                        # explicitly returns 404. Never retry 429.
                        detail_modes = [course_mode]
                        if course_mode in ("0", "1"):
                            detail_modes.append("0" if course_mode == "1" else "1")
                        for mode_index, detail_mode in enumerate(detail_modes):
                            detail_params["folder_wise_course"] = detail_mode
                            for detail_attempt in range(2):
                                elapsed = time.monotonic() - last_detail_request_at if last_detail_request_at else detail_interval
                                if elapsed < detail_interval:
                                    time.sleep(detail_interval - elapsed)
                                last_detail_request_at = time.monotonic()
                                try:
                                    detail_response = row.http.get(
                                        base + "/get/fetchVideoDetailsById",
                                        params=detail_params, headers=website_headers,
                                        timeout=(10, 60))
                                except requests.exceptions.Timeout:
                                    if detail_attempt == 0:
                                        time.sleep(5)
                                        continue
                                    raise
                                if detail_response.status_code == 504 and detail_attempt == 0:
                                    time.sleep(5)
                                    continue
                                break
                            if detail_response is not None and detail_response.status_code == 404 and mode_index + 1 < len(detail_modes):
                                continue
                            break
                        if detail_response is None:
                            raise ValueError("Periodic Pathshala video details timed out")
                        if detail_response.status_code == 429:
                            retry_after = str(detail_response.headers.get("Retry-After") or "").strip()
                            cooldown = f"; provider Retry-After: {retry_after}s" if retry_after.isdigit() else ""
                            video_details_unavailable = "HTTP 429 (temporarily blocked)" + cooldown
                            break
                        if detail_response.status_code == 404:
                            video_details_unavailable = "HTTP 404 (video/course routing not accepted)"
                            break
                        detail = _json(detail_response, "Periodic Pathshala video details")
                        _periodic_walk_resources(detail, items, seen_urls,
                                                  topic=item_title)
                    except Exception as exc:
                        if "429" in str(exc):
                            video_details_unavailable = "HTTP 429 (temporarily blocked)"
                            break
                        if "404" in str(exc):
                            video_details_unavailable = "HTTP 404 (video/course routing not accepted)"
                            break
                        warnings.append("Video {} details unavailable: {}".format(
                            video_id[:48], str(exc)[:100]))
    if video_details_unavailable:
        warnings.append("Periodic Pathshala website video-detail request stopped after " + video_details_unavailable + "; remaining requests were skipped to avoid rate limiting.")
    if len(visited) >= 500:
        warnings.append("Stopped after the 500-folder safety limit.")
    if len(items) >= MAX_ITEMS:
        warnings.append("Stopped at the 12,000-resource safety limit.")
    if not items:
        warnings.append("No direct HTTP(S) video/PDF URLs were found in accessible folders. Some lessons may use app-only or protected playback.")
    return {"batch": {"id": batch_id, "name": title}, "items": items, "warnings": warnings}

def login(slug: str, username: str = "", password: str = "", token: str = "", provider_config: Optional[Dict[str, Any]] = None, user_id: str = "") -> Dict[str, Any]:
    if slug == "periodic-pathshala":
        return _periodic_pathshala_login(username, password, provider_config or {})
    if slug in ("moodle", "kgs"):
        result = studio_extended_adapters.login(slug, username, password, token, provider_config or {}, user_id)
        return _store(ProviderSession(slug, result["kind"], result["http"], result.get("user_id", ""),
                                      result.get("token", ""), extra=result.get("extra", {})))
    if slug in ("graphy", "trainercentral"):
        if not provider_config or not provider_config.get("base_url"):
            raise ValueError("Enter the provider HTTPS portal URL first.")
        fn = studio_extended_adapters.graphy_login if slug == "graphy" else studio_extended_adapters.trainercentral_login
        result = fn(provider_config["base_url"], username, password, token)
        return _store(ProviderSession(slug, result["kind"], result["http"], result.get("user_id", ""),
                                      result.get("token", ""), extra=result.get("extra", {})))
    if slug == "utkarsh":
        if not provider_config or not provider_config.get("base_url"):
            raise ValueError("Enter the Utkarsh HTTPS portal URL first.")
        result = studio_extended_adapters.utkarsh_login(provider_config["base_url"], username, password)
        return _store(ProviderSession(slug, result["kind"], result["http"], result.get("user_id", ""),
                                      result.get("token", ""), extra=result.get("extra", {})))
    if slug in ("videocrypt", "studylab"):
        result = studio_extended_adapters.videocrypt_login(slug, token, user_id)
        return _store(ProviderSession(slug, result["kind"], result["http"], result.get("user_id", ""),
                                      result.get("token", ""), extra=result.get("extra", {})))
    if slug in ("videocrypt", "studylab"):
        result = studio_extended_adapters.videocrypt_login(slug, token, user_id)
        return _store(ProviderSession(slug, result["kind"], result["http"], result.get("user_id", ""),
                                      result.get("token", ""), extra=result.get("extra", {})))
    if slug == "selectionway":
        result = studio_extended_adapters.selectionway_login(username, password, token, user_id)
        return _store(ProviderSession(slug, result["kind"], result["http"], result.get("user_id", ""),
                                      result.get("token", ""), extra=result.get("extra", {})))
    # Route only truly generic AppX entries through the host-configurable
    # adapter. Known AppX-family institutes retain their dedicated handlers
    # (including PenPencil, TeachX/RWA and ClassX mappings).
    generic_appx = (slug == "appx-universal" or
                    ((provider_config or {}).get("adapter") == "appx" and
                     slug not in PENPENCIL and slug not in RWA and slug not in CLASSX and slug != "vidyagram"))
    if generic_appx:
        return _appx_universal_login(slug, username, password, token, provider_config, user_id)
    if slug == "vidyagram":
        http = requests.Session()
        http.headers.update({"Origin": "https://www.vidyagram.online",
                             "Referer": "https://www.vidyagram.online/",
                             "Content-Type": "application/json",
                             "Accept": "application/json, text/plain, */*",
                             "User-Agent": "Mozilla/5.0"})
        auth = token.strip().removeprefix("Bearer ").strip()
        user_id = ""
        if auth:
            http.headers["Authorization"] = "Bearer " + auth
        else:
            identity = username.strip()
            secret = password
            # The reference Studio accepts a compact Phone*Pass value as well
            # as separate identity/password fields.
            if "*" in identity and not secret:
                identity, secret = identity.split("*", 1)
                identity, secret = identity.strip(), secret
            if not identity or not secret:
                raise ValueError("Enter Vidyagram mobile/email and password, or a valid access token.")
            # The original Vidyagram Studio documents Phone*Password / ID*Password
            # login against /api/users/login. /api/users/mobile-login is the
            # separate OTP flow (the backend responds "otp: Required"), so never
            # route a password login there, even when the ID is numeric.
            endpoint = "/api/users/login"
            # Keep the API's single-field credential schema; do not send aliases.
            body = {"email": identity, "password": secret}
            response = http.post("https://backend.vidyagramar.com" + endpoint,
                                  json=body, timeout=25)
            if response.status_code < 200 or response.status_code >= 300:
                detail = ""
                try:
                    error_payload = response.json()
                    if isinstance(error_payload, dict):
                        # Validation responses often put field-level errors under
                        # errors/details while message only says "Validation failed".
                        for key in ("errors", "details", "validationErrors", "issues"):
                            value = error_payload.get(key)
                            if isinstance(value, dict):
                                parts = []
                                for field, issue in list(value.items())[:6]:
                                    if isinstance(issue, list):
                                        issue = ", ".join(str(x) for x in issue[:2])
                                    elif isinstance(issue, dict):
                                        issue = issue.get("message") or issue.get("msg") or issue.get("type") or "invalid"
                                    parts.append(f"{field}: {issue}")
                                if parts:
                                    detail = "; ".join(parts)[:180]
                                    break
                            elif isinstance(value, list) and value:
                                parts = []
                                for issue in value[:4]:
                                    if isinstance(issue, dict):
                                        field = issue.get("field") or issue.get("path") or issue.get("param") or "field"
                                        message = issue.get("message") or issue.get("msg") or issue.get("type") or "invalid"
                                        parts.append(f"{field}: {message}")
                                    else:
                                        parts.append(str(issue))
                                detail = "; ".join(parts)[:180]
                                break
                        if not detail:
                            for key in ("message", "msg", "error", "detail"):
                                value = error_payload.get(key)
                                if isinstance(value, str) and value.strip():
                                    detail = value.strip()
                                    break
                                if isinstance(value, list):
                                    detail = "; ".join(str(x) for x in value[:3])[:160]
                                    break
                except Exception:
                    pass
                detail = re.sub(
                    r"(?i)(password|token|authorization|cookie|email|mobile|phone)\s*[:=]\s*[^,; ]+",
                    r"\1=[redacted]", detail
                )
                detail = re.sub(r"\b\d{8,}\b", "[redacted-number]", detail)
                suffix = f": {detail[:180]}" if detail else ""
                raise ValueError(f"Vidyagram login failed (HTTP {response.status_code}){suffix}")
            data = _json(response, "Vidyagram login")
            auth = _find_token(data)
            if not auth:
                raise ValueError("Vidyagram login response did not contain an access token.")
            http.headers["Authorization"] = "Bearer " + auth
            result_data = data.get("data") if isinstance(data.get("data"), dict) else data
            user = result_data.get("user") if isinstance(result_data.get("user"), dict) else {}
            user_id = str(user.get("_id") or user.get("id") or
                          result_data.get("userId") or result_data.get("userid") or "")
        row = ProviderSession(slug, "vidyagram", http, user_id, auth, extra={"catalog": []})
        return _store(row)
    if slug in CLASSX or slug in RWA or slug == "samyak-ias":
        if slug in RWA:
            base = RWA[slug]
            login_path = "/post/login"
            kind = "appx"
        elif slug == "samyak-ias":
            base = "https://samyakapi.teachx.in"
            login_path = "/pages/login2"
            login_url = "https://samyak.teachx.in/pages/login2"
            kind = "samyak"
        else:
            base, login_path, _ = CLASSX[slug]
            login_url = base + "/" + login_path
            kind = "classx"
        if not username.strip() or not password:
            raise ValueError("Email/mobile and password are required.")
        http = cloudscraper.create_scraper()
        headers = {"Auth-Key": "appxapi", "User-Id": "-2", "Authorization": "",
                   "User_app_category": "", "Language": "en",
                   "Content-Type": "application/x-www-form-urlencoded",
                   "User-Agent": "okhttp/4.9.1", "Client-Service": "Appx"}
        resp = http.post(login_url if slug == "samyak-ias" else base + login_path, data={"email": username.strip(), "password": password},
                         headers=headers, timeout=(8, 25))
        data = _json(resp, "Login").get("data") or {}
        uid, auth = data.get("userid"), data.get("token")
        if not uid or not auth:
            raise ValueError("Provider login did not return a session token.")
        http.headers.update({"Client-Service": "Appx", "Auth-Key": "appxapi",
                             "User-Id": str(uid), "Authorization": str(auth),
                             "User-Agent": "okhttp/4.9.1"})
        return _store(ProviderSession(slug, kind, http, str(uid), str(auth), extra={"base": base}))
    if slug in PENPENCIL:
        cfg = PENPENCIL[slug]
        http = requests.Session()
        if token.strip():
            access = token.strip().removeprefix("Bearer ").strip()
        else:
            if not username.strip() or not password:
                raise ValueError("Username/mobile and password or an existing access token are required.")
            auth_headers = {
                "Host": "api.penpencil.xyz", "client-id": cfg["client"],
                "client-version": cfg["version"], "user-agent": "Android",
                "client-type": "MOBILE", "content-type": "application/json; charset=UTF-8",
            }
            auth_body = {"username": username.strip(), "otp": "", "organizationId": cfg["org"],
                         "password": password, "client_id": "system-admin",
                         "client_secret": "", "grant_type": "password"}
            auth_data = _json(http.post("https://api.penpencil.xyz/v1/oauth/token",
                                        json=auth_body, headers=auth_headers, timeout=25), "Login").get("data") or {}
            access = auth_data.get("access_token")
        if not access:
            raise ValueError("PenPencil login did not return an access token.")
        headers = {"Host": "api.penpencil.xyz", "authorization": "Bearer " + access,
                   "client-id": cfg["client"], "client-version": cfg["version"],
                   "user-agent": "Android", "client-type": "MOBILE",
                   "device-meta": "{APP_VERSION:" + cfg["version"] + ",PACKAGE_NAME:" + cfg["package"] + "}",
                   "content-type": "application/json; charset=UTF-8"}
        http.headers.update(headers)
        return _store(ProviderSession(slug, "penpencil", http, token=access, extra=cfg))
    if slug == "careerwill":
        if not username.strip() or not password:
            raise ValueError("Email/mobile and password are required.")
        http = requests.Session()
        body = {"deviceType": "android", "password": password, "deviceIMEI": "studio-client",
                "deviceModel": "Android", "deviceVersion": "Android", "email": username.strip(),
                "deviceToken": ""}
        headers = {"Appver": "1.55", "Apptype": "android", "Content-Type": "application/json; charset=UTF-8",
                   "user-agent": "okhttp/5.0.0-alpha.2"}
        data = _json(http.post("https://elearn.crwilladmin.com/api/v1/login-other",
                               json=body, headers=headers, timeout=25), "CareerWill login").get("data") or {}
        auth = data.get("token")
        if not auth:
            raise ValueError("CareerWill login did not return a token.")
        return _store(ProviderSession(slug, "careerwill", http, token=str(auth)))
    if slug == "classplus":
        if not token.strip():
            raise ValueError("Classplus access token is required.")
        http = requests.Session()
        http.headers.update({"x-access-token": token.strip(), "api-version": "28",
                             "accept": "application/json, text/plain, */*", "region": "IN",
                             "origin": "https://web.classplusapp.com", "referer": "https://web.classplusapp.com/",
                             "user-agent": "Mozilla/5.0"})
        return _store(ProviderSession(slug, "classplus", http, token=token.strip()))
    if slug == "exampur":
        if not username.strip() or not password:
            raise ValueError("Email/mobile and password are required.")
        http = cloudscraper.create_scraper()
        body = {"phone_ext": "91", "phone": username.strip(), "email": username.strip(), "password": password}
        headers = {"appauthtoken": "no_token", "User-Agent": "Dart/2.15(dart:io)",
                   "content-type": "application/json; charset=UTF-8"}
        data = _json(http.post("https://auth.exampurcache.xyz/auth/login", json=body,
                               headers=headers, timeout=25), "Exampur login").get("data") or {}
        auth = data.get("authToken")
        if not auth:
            raise ValueError("Exampur login did not return an auth token.")
        http.headers.update({"appauthtoken": str(auth), "User-Agent": "Dart/2.15(dart:io)"})
        return _store(ProviderSession(slug, "exampur", http, token=str(auth)))
    if slug == "chandra":
        if not username.strip() or not password:
            raise ValueError("Mobile number and password are required.")
        app_auth = os.environ.get("CHANDRA_APP_AUTH", "").strip()
        if not app_auth:
            raise ValueError("Set CHANDRA_APP_AUTH on the server before using Chandra.")
        http = requests.Session()
        body = {"mobile": username.strip(), "password": password, "android_id": "studio-client"}
        headers = {"Auth": app_auth, "Content-Type": "application/json"}
        data = _json(http.post("https://api.chandrainstitute.com/api/v2/api.php/user/login",
                               data=json.dumps(body), headers=headers, timeout=25), "Chandra login").get("response") or {}
        uid, auth = data.get("u_id"), data.get("auth_token")
        if not uid or not auth:
            raise ValueError("Chandra login did not return a session.")
        return _store(ProviderSession(slug, "chandra", http, str(uid), str(auth)))
    if provider_config and provider_config.get("adapter") == "custom_rest":
        return _custom_login(slug, username, password, token, provider_config)
    raise ValueError("This provider does not have a web adapter yet.")


def batches(session_id: str) -> List[Dict[str, str]]:
    row = _get(session_id)
    if row.kind == "videocrypt":
        return studio_extended_adapters.videocrypt_batches(row)
    if row.kind == "graphy": return studio_extended_adapters.graphy_batches(row)
    if row.kind == "trainercentral": return studio_extended_adapters.trainercentral_batches(row)
    if row.kind == "utkarsh": return studio_extended_adapters.utkarsh_batches(row)
    if row.kind == "selectionway":
        return studio_extended_adapters.selectionway_batches(row)
    if row.kind in ("extended_moodle", "extended_kgs"):
        return studio_extended_adapters.batches(row)
    if row.kind == "periodicpathshala":
        return _periodic_catalog(row)
    if row.kind == "vidyagram":
        return _vidyagram_catalog(row)
    if row.kind == "appx_universal":
        base = row.extra["base"]
        rows_by_id: Dict[str, Dict[str, Any]] = {}
        errors = []

        def collect(payload):
            for item in _find_array(payload):
                if not isinstance(item, dict):
                    continue
                candidates = [item]
                # Yodha's reference extractor reads purchased courses from
                # get_all_purchases.data[].coursedt[] rather than mycoursev2.
                nested = item.get("coursedt")
                if isinstance(nested, list):
                    candidates.extend(x for x in nested if isinstance(x, dict))
                for course in candidates:
                    ident = str(course.get("id") or course.get("courseid") or
                                course.get("course_id") or course.get("courseId") or "")
                    if ident:
                        rows_by_id.setdefault(ident, course)

        # Fast path: the normal AppX v2 catalog with folder_wise_course=0.
        # Older code always made six serial requests even after finding batches,
        # leaving the UI waiting on slow/unsupported fallback endpoints.
        if row.slug == "yodha":
            # Match the reference AppX V3 flow: purchased courses first,
            # then the legacy website course list as fallback.
            probes = [
                ("/get/get_all_purchases", {"userid": row.user_id, "item_type": "10"}),
                ("/get/mycourseweb", {"userid": row.user_id}),
            ]
        elif row.extra.get("provider_config", {}).get("legacy_appx_flow"):
            # Match the original txtExtractor generic AppX handler.
            probes = [
                ("/get/mycourse", {"userid": row.user_id}),
                ("/get/mycoursev2", {"userid": row.user_id}),
            ]
        else:
            probes = [
                ("/get/mycoursev2", {"userid": row.user_id, "folder_wise_course": "0"}),
                ("/get/mycoursev2", {"userid": row.user_id, "folder_wise_course": "1"}),
                ("/get/mycoursev2", {"userid": row.user_id}),
                ("/get/mycourse", {"userid": row.user_id, "folder_wise_course": "0"}),
                ("/get/mycourse", {"userid": row.user_id, "folder_wise_course": "1"}),
                ("/get/mycourse", {"userid": row.user_id}),
            ]
        for index, (path, params) in enumerate(probes):
            try:
                payload = _json(row.http.get(base + path, params=params, timeout=(5, 12)),
                                "AppX batch list")
                collect(payload)
                if rows_by_id:
                    # Keep the first valid catalogue. Only try legacy variants
                    # when the preferred response is empty; this avoids slow
                    # sequential probes on the common working AppX endpoint.
                    break
            except Exception as exc:
                errors.append(str(exc)[:100])
        if not rows_by_id:
            detail = errors[-1] if errors else "empty catalog"
            raise ValueError("AppX host returned no batches from mycoursev2/mycourse: " + detail)
        # Keep a minimal in-memory catalogue snapshot so extraction can distinguish
        # the displayed batch ID from a provider's alternate course identifier.
        row.extra["appx_catalog_items"] = {}
        result = []
        for ident, item in rows_by_id.items():
            name = str(item.get("course_name") or item.get("courseName") or
                       item.get("batch_name") or item.get("batchName") or item.get("name") or "Untitled batch")
            id_fields = {}
            for key, value in item.items():
                key_norm = str(key).lower().replace("-", "_")
                if (key_norm in ("id", "courseid", "course_id", "courseid_enc",
                                 "course_id_enc", "batchid", "batch_id", "productid",
                                 "product_id") or
                    ("course" in key_norm and "id" in key_norm)):
                    if isinstance(value, (str, int)) and str(value).strip():
                        id_fields[str(key)] = str(value)[:120]
            safe_meta = {}
            for meta_key in ("folder_wise_course", "course_type", "courseType",
                             "is_combo", "combo_slug", "course_slug",
                             "parent_course_id", "parent_courseid",
                             "enable_download", "enable_drip", "expiry_mode"):
                value = item.get(meta_key)
                if isinstance(value, (str, int, float, bool)) and str(value).strip():
                    safe_meta[meta_key] = str(value)[:120]
            row.extra["appx_catalog_items"][ident] = {
                "name": name, "keys": sorted(str(k) for k in item.keys())[:60],
                "id_fields": id_fields, "safe_meta": safe_meta,
            }
            result.append({"id": ident, "name": name})
        return result
    if row.kind in ("classx", "appx", "samyak"):
        base = row.extra["base"]
        path = "get/mycourseweb" if row.kind == "samyak" else "get/mycourse"
        data = _json(row.http.get(base + "/" + path, params={"userid": row.user_id}, timeout=25), "Batch list").get("data")
        if not isinstance(data, list):
            raise ValueError("Provider returned an invalid batch list.")
        return [{"id": str(x.get("id", "")), "name": str(x.get("course_name") or "Untitled batch")}
                for x in data if isinstance(x, dict) and x.get("id")]
    if row.kind == "penpencil":
        cfg = row.extra
        params = {"mode": "1", "filter": "false", "exam": "", "amount": "",
                  "organisationId": cfg["org"], "classes": "", "limit": "100", "page": "1",
                  "programId": cfg["program"], "batchCategoryIds": cfg["category"]}
        data = _json(row.http.get("https://api.penpencil.xyz/v3/batches/my-batches",
                                  params=params, timeout=25), "Batch list").get("data")
        return [{"id": str(x.get("_id", "")), "name": str(x.get("name") or "Untitled batch")}
                for x in (data or []) if isinstance(x, dict) and x.get("_id")]
    if row.kind == "careerwill":
        data = _json(row.http.get("https://elearn.crwilladmin.com/api/v1/comp/my-batch",
                                  params={"token": row.token}, timeout=25), "Batch list")
        rows = (data.get("data") or {}).get("batchData") or []
        return [{"id": str(x.get("id", "")), "name": str(x.get("batchName") or "Untitled batch")}
                for x in rows if isinstance(x, dict) and x.get("id")]
    if row.kind == "classplus":
        data = _json(row.http.get("https://api.classplusapp.com/v2/batches/details",
                                  params={"limit": 100, "offset": 0, "sortBy": "createdAt"}, timeout=25), "Batch list")
        rows = (data.get("data") or {}).get("totalBatches") or []
        return [{"id": str(x.get("batchId", "")), "name": str(x.get("batchName") or "Untitled batch")}
                for x in rows if isinstance(x, dict) and x.get("batchId")]
    if row.kind == "exampur":
        data = _json(row.http.get("https://auth.exampurcache.xyz/mycourses", timeout=25), "Batch list").get("data") or []
        return [{"id": str(x.get("_id", "")), "name": str(x.get("title") or "Untitled batch")}
                for x in data if isinstance(x, dict) and x.get("_id")]
    if row.kind == "custom_rest":
        return _custom_batches(row)
    if row.kind == "chandra":
        headers = {"Auth": os.environ.get("CHANDRA_APP_AUTH", "").strip(), "token": row.token}
        body = {"user_id": row.user_id, "course_type": "videos", "payment_type": "paid"}
        data = _json(row.http.post("https://api.chandrainstitute.com/api/v2/api.php/get/all/course",
                                   data=json.dumps(body), headers=headers, timeout=25),
                     "Batch list").get("response") or []
        return [{"id": str(x.get("cp_id") or ""), "name": str(x.get("title") or "Untitled batch")}
                for x in data if isinstance(x, dict) and x.get("cp_id")]
    return []


def _edge_cache_url_expired(url: str, safety_seconds: int = 90) -> bool:
    """Detect expired signed Yodha media URLs without refreshing healthy links."""
    parsed = urlparse(str(url or ""))
    if parsed.hostname not in {
        "transcoded-videos.classx.co.in",
        "transcoded-videos-legacy.classx.co.in",
        "transcoded-recordings.classx.co.in",
        "static-db.appx.co.in",
        "static-db-v2.appx.co.in",
        "static-db-v3.appx.co.in",
    }:
        return False
    if parsed.hostname == "transcoded-recordings.classx.co.in" and parsed.path.startswith("/drm/"):
        return False
    parts = [part for part in parsed.query.split("&") if part]
    signed = any(part.partition("=")[0] in ("edge-cache-token", "Signature") for part in parts)
    match = re.search(r"(?:^|[&~])Expires=(\d+)(?:[&~]|$)", parsed.query)
    if not signed and not match:
        return False
    if not match:
        return True
    try:
        return int(match.group(1)) <= int(time.time()) + max(0, safety_seconds)
    except (TypeError, ValueError):
        return True


def _yodha_folder_extract(row: ProviderSession, batch_id: str, title: str) -> Dict[str, Any]:
    """Extract Yodha's current folder-based AppX course tree (not legacy subjects)."""
    base = row.extra["base"]
    row.http.headers.update({"Source": "windows", "Device-Type": ""})
    warnings: List[str] = []
    items: List[Dict[str, Any]] = []
    seen_urls = set()
    # Keep one HLS URL per underlying video: prefer the highest available
    # rendition and discard duplicate bitrate-query variants.
    seen_media: Dict[str, tuple[int, int]] = {}
    quality_rank = {"240p": 240, "360p": 360, "480p": 480, "720p": 720, "1080p": 1080}
    seen_folders = set()
    folder_queue = [("-1", "")]
    folder_count = 0
    video_count = 0
    page_size = 20

    # The Yodha website uses the newer course detail endpoint.
    try:
        detail_payload = _json(row.http.get(
            base + "/get/coursenew_by_idv2", params={"id": batch_id}, timeout=25
        ), "Yodha course detail")
        detail_rows = _find_array(detail_payload)
        if detail_rows and isinstance(detail_rows[0], dict):
            title = str(_appx_value(detail_rows[0], "course_name", "courseName", "name") or title)
    except Exception as exc:
        warnings.append("Course detail unavailable: " + str(exc)[:120])

    def add_media(name: str, raw: Any, kind: str, subject: str = "", topic: str = "",
                   faculty: str = "", sequence: int = 0, encryption_key: str = "") -> None:
        link = _decrypt_appx(raw)
        if not link:
            return
        parsed = urlparse(link)
        path = parsed.path
        source_meta = {
            "source_provider": "yodha",
            "source_batch_id": str(batch_id),
            "source_item_id": str(node_id or ""),
            "source_parent_id": str(parent_id or ""),
            "source_page_start": int(start or 0),
            "source_kind": str(source_kind or "").upper(),
        }
        if encryption_key:
            source_meta["key"] = encryption_key
        quality_match = re.search(r"/(240p|360p|480p|720p|1080p)/", path, re.I)
        if kind == "video" and quality_match and path.lower().endswith(".m3u8"):
            quality = quality_match.group(1).lower()
            media_key = parsed.netloc.lower() + re.sub(
                r"/(240p|360p|480p|720p|1080p)/", "/{quality}/", path, flags=re.I
            )
            candidate = (quality_rank.get(quality, 0), 1 if not parsed.query else 0)
            existing = seen_media.get(media_key)
            if existing is not None:
                index = existing[1]
                current_url = items[index]["url"]
                current_query_penalty = 1 if "?" in current_url else 0
                if encryption_key and not items[index].get("key"):
                    items[index]["key"] = encryption_key
                if (candidate[0], candidate[1]) > (existing[0], 1 - current_query_penalty):
                    items[index]["url"] = link
                    if encryption_key:
                        items[index]["key"] = encryption_key
                    seen_media[media_key] = (candidate[0], index)
                return
            if link in seen_urls:
                return
            seen_urls.add(link)
            _item(items, name, link, kind, subject=subject, topic=topic,
                  faculty=faculty, sequence=sequence, **source_meta)
            if items:
                seen_media[media_key] = (candidate[0], len(items) - 1)
            return
        if link in seen_urls:
            if encryption_key:
                existing_item = next((item for item in items if item.get("url") == link), None)
                if existing_item and not existing_item.get("key"):
                    existing_item["key"] = encryption_key
            return
        seen_urls.add(link)
        _item(items, name, link, kind, subject=subject, topic=topic,
              faculty=faculty, sequence=sequence, **source_meta)

    detail_rate_limited = False
    detail_lookup_count = 0
    detail_lookup_deferred_count = 0
    # Detail lookups are needed only when a folder URL is stale or absent.
    # Bound detail refresh work so a large batch cannot spend many minutes
    # repeatedly requesting stale media. Direct folder URLs and the legacy
    # subject/topic fallback are still collected independently.
    try:
        max_detail_lookups = max(1, min(int(os.environ.get("YODHA_DETAIL_MAX_LOOKUPS", "200")), 2000))
    except (TypeError, ValueError):
        max_detail_lookups = 200
    try:
        detail_min_interval = max(3.0, min(float(os.environ.get("YODHA_DETAIL_MIN_INTERVAL", "3.0")), 15.0))
    except (TypeError, ValueError):
        detail_min_interval = 3.0
    # A 429 means the provider is actively throttling this session. Allow one
    # bounded Retry-After cooldown, then stop detail lookups if it persists.
    try:
        detail_max_retries = max(0, min(int(os.environ.get("YODHA_DETAIL_429_RETRIES", "1")), 3))
    except (TypeError, ValueError):
        detail_max_retries = 0
    last_detail_request_at = 0.0
    # Root is -1 in the current AppX folder_contentsv3 contract. Paginate each
    # folder by offset and recurse only through rows explicitly marked FOLDER.
    while folder_queue and len(items) < MAX_ITEMS and folder_count < 2500:
        parent_id, parent_name = folder_queue.pop(0)
        if parent_id in seen_folders:
            continue
        seen_folders.add(parent_id)
        folder_count += 1
        for start in range(0, 20000, page_size):
            try:
                payload = None
                folder_error = None
                for folder_attempt in range(4):
                    try:
                        response = row.http.get(
                            base + "/get/folder_contentsv3",
                            params={"course_id": batch_id, "parent_id": parent_id,
                                    "windowsapp": "true", "start": str(start)},
                            timeout=(10, 60),
                        )
                        status = int(getattr(response, "status_code", 200) or 200)
                        if status == 429:
                            # Never amplify provider throttling with automatic retries.
                            payload = _json(response, "Yodha folder contents")
                        if status in (500, 502, 503, 504) and folder_attempt < 3:
                            folder_error = ValueError(
                                "Yodha folder contents failed (HTTP {})".format(status)
                            )
                            time.sleep(min(8, 2 ** folder_attempt))
                            continue
                        payload = _json(response, "Yodha folder contents")
                        folder_error = None
                        break
                    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                        folder_error = exc
                        if folder_attempt < 3:
                            time.sleep(min(8, 2 ** folder_attempt))
                    except Exception as exc:
                        folder_error = exc
                        break
                if folder_error is not None:
                    raise folder_error
            except Exception as exc:
                warnings.append("Folder {} page {} could not be read after retries: {}".format(
                    parent_id[:60], start, str(exc)[:120]))
                break

            rows = _find_array(payload)
            if not rows:
                break
            for node in rows:
                if not isinstance(node, dict):
                    continue
                node_id = str(_appx_value(node, "id", "folder_id", "folderId", "video_id", "videoId"))
                name = str(_appx_value(node, "Title", "title", "name", "topic_name") or "Untitled resource")
                kind = str(_appx_value(node, "material_type", "materialType", "type")).upper()
                source_kind = kind
                faculty_value = _appx_value(node, "faculty_name", "facultyName", "teacher_name",
                                            "teacherName", "instructor_name", "instructorName",
                                            "faculty", "teacher", "instructor")
                if isinstance(faculty_value, dict):
                    faculty_value = _appx_value(faculty_value, "name", "full_name", "title")
                faculty = str(faculty_value or "").strip()
                if kind == "FOLDER":
                    if node_id and node_id not in seen_folders:
                        folder_queue.append((node_id, name if not parent_name else parent_name + " / " + name))
                    continue

                if kind == "VIDEO":
                    video_count += 1
                    sequence = video_count
                    if not node_id:
                        continue
                    # Folder rows can contain stale Yodha Akamai video or
                    # recording URLs. Ask the authorized detail endpoint for
                    # refreshed playback metadata; never synthesize DRM URLs.
                    direct_raw = []
                    pdf_fields = ("pdf_link", "pdfLink", "pdf_link2", "pdfLink2",
                                  "pdf_url", "pdfUrl", "document_url", "documentUrl",
                                  "document_link", "documentLink", "pdf")
                    direct_fields = ("download_link", "downloadLink", "file_link", "fileLink",
                                     "video_url", "videoUrl", "video_link", "videoLink",
                                     "embed_url", "embedUrl", "file_url", "fileUrl",
                                     "download_url", "downloadUrl", "lesson_url",
                                     "encrypted_url", "encryptedUrl", "url", "link")
                    for field in direct_fields:
                        raw = _appx_value(node, field)
                        if raw:
                            direct_raw.append((raw, "video", ""))
                    for field in pdf_fields:
                        raw = _appx_value(node, field)
                        if raw:
                            direct_raw.append((raw, "pdf", ""))
                    node_links = _appx_value(node, "download_links", "downloadLinks",
                                             "encrypted_links", "encryptedLinks")
                    if isinstance(node_links, list):
                        for entry in node_links:
                            if isinstance(entry, dict):
                                entry_key = _decrypt_appx_media_key(_appx_value(entry, "key"))
                                for field in ("path", "backup_url", "backup_url2",
                                              "download_link", "downloadLink", "file_link",
                                              "fileLink", "video_url", "videoUrl", "pdf_link",
                                              "pdfLink", "pdf_link2", "pdfLink2", "pdf_url",
                                              "pdfUrl", "file_url", "fileUrl", "document_url",
                                              "documentUrl", "url", "link"):
                                    raw = _appx_value(entry, field)
                                    if raw:
                                        media_kind = "pdf" if ("pdf" in field.lower() or "document" in field.lower()) else "video"
                                        direct_raw.append((raw, media_kind, entry_key))

                    direct_urls = [_decrypt_appx(raw) for raw, _kind, _key in direct_raw]
                    stale_yodha_hosts = {
                        "appx-transcoded-videos-mcdn.akamai.net.in",
                        "appx-recordings-mcdn.akamai.net.in",
                        # Legacy static-db host returns 404 for the supplied batch's
                        # signed MP4 objects; force authorized detail refresh.
                        "static-db.appx.co.in",
                    }
                    stale_yodha_host = any(
                        (urlparse(url).hostname in stale_yodha_hosts) or
                        _edge_cache_url_expired(url)
                        for url, (_raw, media_kind, _key) in zip(direct_urls, direct_raw)
                        if url and media_kind == "video"
                    )
                    # Keep PDF/document links even when the paired video URL is
                    # stale; one bad media rendition must not discard valid notes.
                    for raw, media_kind, encryption_key in direct_raw:
                        if media_kind == "pdf":
                            add_media(name, raw, "pdf", subject=parent_name,
                                      topic=name, faculty=faculty, sequence=sequence,
                                      encryption_key=encryption_key)
                    before_video_links = len(items)
                    if not stale_yodha_host:
                        for raw, media_kind, encryption_key in direct_raw:
                            if media_kind != "pdf":
                                add_media(name, raw, media_kind, subject=parent_name,
                                          topic=name, faculty=faculty, sequence=sequence,
                                          encryption_key=encryption_key)
                        # Healthy folder-row video URLs remain the preferred fast path.
                        if len(items) > before_video_links:
                            continue

                    # A stale CDN URL or expired ClassX edge token warrants one targeted detail lookup.
                    # Do not stop arbitrarily after eight lessons: pace calls and
                    # honour Retry-After, while retaining a hard safety ceiling.
                    if detail_rate_limited:
                        # Known-stale CDN URLs are intentionally excluded if refresh fails.
                        continue
                    if detail_lookup_count >= max_detail_lookups:
                        detail_lookup_deferred_count += 1
                        # Do not put an already-known 404 CDN URL back into the manifest.
                        continue
                    try:
                        video_response = None
                        transient_attempt = 0
                        rate_limit_attempt = 0
                        while True:
                            elapsed = time.monotonic() - last_detail_request_at if last_detail_request_at else detail_min_interval
                            if last_detail_request_at and elapsed < detail_min_interval:
                                time.sleep(detail_min_interval - elapsed)
                            detail_lookup_count += 1
                            try:
                                video_response = row.http.get(
                                    base + "/get/fetchVideoDetailsById",
                                    params={"course_id": batch_id, "video_id": node_id,
                                            "folder_wise_course": "0", "lc_app_api_url": "", "ytflag": "0"},
                                    # The reference AppX v2/v3 handlers call the detail endpoint
                                    # with source=website, even when the folder tree itself uses
                                    # the Windows profile. Keep the two request profiles separate.
                                    headers=_appx_legacy_headers(row),
                                    timeout=(10, 60),
                                )
                            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
                                last_detail_request_at = time.monotonic()
                                if transient_attempt < 2 and detail_lookup_count < max_detail_lookups:
                                    time.sleep(min(8, 2 ** transient_attempt))
                                    transient_attempt += 1
                                    continue
                                raise
                            last_detail_request_at = time.monotonic()
                            status = int(getattr(video_response, "status_code", 200) or 200)
                            if status in (500, 502, 503, 504):
                                if transient_attempt < 2 and detail_lookup_count < max_detail_lookups:
                                    time.sleep(min(8, 2 ** transient_attempt))
                                    transient_attempt += 1
                                    continue
                            if status == 429 and rate_limit_attempt < detail_max_retries:
                                time.sleep(_yodha_retry_after(video_response, rate_limit_attempt))
                                rate_limit_attempt += 1
                                continue
                            break
                        if video_response is not None and video_response.status_code == 429:
                            detail_rate_limited = True
                            warnings.append(
                                "Yodha video detail API remained rate-limited after {} retries (HTTP 429); remaining detail lookups were paused; stale CDN URLs were excluded.".format(
                                    detail_max_retries
                                )
                            )
                            # Never emit a known-stale signed CDN URL as a fallback.
                            continue
                        video_payload = _json(video_response, "Yodha video details")
                        detail = video_payload.get("data") or video_payload.get("result") or {}
                        if isinstance(detail, list):
                            detail = detail[0] if detail else {}
                        if not isinstance(detail, dict):
                            detail = {}
                        detail_name = str(_appx_value(detail, "Title", "title", "name") or name)
                        detail_raw = []
                        for field in direct_fields:
                            raw = _appx_value(detail, field)
                            if raw:
                                detail_raw.append((raw, "video", ""))
                        for field in pdf_fields:
                            raw = _appx_value(detail, field)
                            if raw:
                                detail_raw.append((raw, "pdf", ""))
                        links = _appx_value(detail, "download_links", "downloadLinks",
                                            "encrypted_links", "encryptedLinks")
                        if isinstance(links, list):
                            for entry in links:
                                if isinstance(entry, dict):
                                    entry_key = _decrypt_appx_media_key(_appx_value(entry, "key"))
                                    for field in ("path", "backup_url", "backup_url2", "url",
                                                  "download_link", "downloadLink", "file_link",
                                                  "fileLink", "pdf_link", "pdfLink", "pdf_link2",
                                                  "pdfLink2", "pdf_url", "pdfUrl", "document_url",
                                                  "documentUrl"):
                                        raw = _appx_value(entry, field)
                                        if raw:
                                            media_kind = "pdf" if ("pdf" in field.lower() or "document" in field.lower()) else "video"
                                            detail_raw.append((raw, media_kind, entry_key))

                        fresh_detail_count = 0
                        for raw, media_kind, encryption_key in detail_raw:
                            decoded = _decrypt_appx(raw)
                            if not decoded:
                                continue
                            # Reject only the exact stale URL. AppX may refresh a
                            # video onto a new path or signed query on the same CDN;
                            # host-only filtering discarded those valid refreshed URLs.
                            if stale_yodha_host and decoded in direct_urls:
                                continue
                            if media_kind == "video" and urlparse(decoded).hostname == "static-db.appx.co.in":
                                # Do not re-emit a different video URL on the known-dead legacy host.
                                # PDF resources on that host are not discarded by this video-only rule.
                                continue
                            before_detail = len(items)
                            add_media(detail_name, raw, media_kind, subject=parent_name,
                                      topic=name, faculty=faculty, sequence=sequence,
                                      encryption_key=encryption_key)
                            fresh_detail_count += max(0, len(items) - before_detail)

                        if stale_yodha_host and fresh_detail_count == 0:
                            warnings.append("Video {}: provider returned no fresh playback URL; stale CDN URL was excluded.".format(node_id[:50]))
                    except Exception as exc:
                        # A failed refresh must not reintroduce the known-stale CDN URL.
                        warnings.append("Video {} detail failed: {}".format(
                            node_id[:50], str(exc)[:100]))
                    continue

                if kind in ("PDF", "DOCUMENT", "FILE", "IMAGE"):
                    raw_fields = ("pdf_link", "pdfLink", "pdf_link2", "pdfLink2",
                                  "pdf_url", "pdfUrl", "download_link", "downloadLink",
                                  "download_url", "downloadUrl", "file_link", "fileLink",
                                  "file_url", "fileUrl", "document_url", "documentUrl",
                                  "path", "url", "link")
                    for field in raw_fields:
                        raw = _appx_value(node, field)
                        if raw:
                            add_media(name, raw, "image" if kind == "IMAGE" else "pdf",
                                      subject=parent_name, faculty=faculty, sequence=video_count)
                    links = _appx_value(node, "download_links", "downloadLinks",
                                        "encrypted_links", "encryptedLinks")
                    if isinstance(links, list):
                        for entry in links:
                            if isinstance(entry, dict):
                                entry_key = _decrypt_appx_media_key(_appx_value(entry, "key"))
                                for field in ("path", "backup_url", "backup_url2",
                                              "download_link", "downloadLink", "file_link",
                                              "fileLink", "pdf_link", "pdfLink", "pdf_link2",
                                              "pdfLink2", "pdf_url", "pdfUrl", "file_url",
                                              "fileUrl", "url", "link"):
                                    raw = _appx_value(entry, field)
                                    if raw:
                                        add_media(name, raw, "pdf" if kind != "IMAGE" else "image",
                                                  subject=parent_name, faculty=faculty,
                                                  sequence=video_count,
                                                  encryption_key=entry_key)

            if len(rows) < page_size:
                break
            if len(items) >= MAX_ITEMS:
                break

    if detail_lookup_deferred_count:
        warnings.append(
            "Yodha detail lookup safety ceiling reached ({}); {} additional stale/missing video row(s) were not refreshed. Direct URLs were still scanned; reconnect and retry later if these lessons are missing.".format(
                max_detail_lookups, detail_lookup_deferred_count
            )
        )
    if not items:
        warnings.append(
            "Yodha folder API returned no playable media. "
            "folder_count={} video_rows={} root=parent_id:-1. "
            "Check whether this batch has folder-based content access.".format(folder_count, video_count)
        )
    return {"batch": {"id": batch_id, "name": title}, "items": items, "warnings": warnings}


def refresh_yodha_media(session_id: str, batch_id: str, source_item_id: str,
                        source_parent_id: str, source_page_start: int,
                        source_kind: str, media_type: str) -> Dict[str, str]:
    """Refresh one Yodha resource URL from its authenticated source row."""
    row = _get(session_id)
    if row.slug != "yodha" or row.kind != "appx_universal":
        raise ValueError("Media refresh is available only for an active Yodha session.")
    if media_type not in ("pdf", "video") or not source_item_id or not batch_id:
        raise ValueError("A valid Yodha source item is required.")

    base = row.extra["base"]
    row.http.headers.update({"Source": "windows", "Device-Type": ""})
    fields = (
        "pdf_link", "pdfLink", "pdf_link2", "pdfLink2", "pdf_url", "pdfUrl",
        "document_url", "documentUrl",
        "document_link", "documentLink", "download_link", "downloadLink",
        "download_url", "downloadUrl", "file_link", "fileLink", "file_url",
        "fileUrl", "video_url", "videoUrl", "video_link", "videoLink",
        "embed_url", "embedUrl", "lesson_url", "encrypted_url", "encryptedUrl",
        "url", "link", "path", "backup_url", "backup_url2",
    )

    folder_row = str(source_kind or "").upper() != "VIDEO"
    if not folder_row:
        response = row.http.get(
            base + "/get/fetchVideoDetailsById",
            params={"course_id": batch_id, "video_id": source_item_id,
                    "folder_wise_course": "0", "lc_app_api_url": "", "ytflag": "0"},
            headers=_appx_legacy_headers(row),
            timeout=(8, 25),
        )
        if getattr(response, "status_code", 0) == 429:
            raise ValueError("Yodha is rate-limiting detail refresh (HTTP 429). Wait and try again.")
        payload = _json(response, "Yodha media refresh")
        detail = payload.get("data") or payload.get("result") or {}
        if isinstance(detail, list):
            detail = detail[0] if detail else {}
        nodes = [detail] if isinstance(detail, dict) else []
    else:
        response = row.http.get(
            base + "/get/folder_contentsv3",
            params={"course_id": batch_id, "parent_id": source_parent_id or "-1",
                    "windowsapp": "true", "start": str(max(0, int(source_page_start or 0)))},
            timeout=(8, 30),
        )
        payload = _json(response, "Yodha folder media refresh")
        nodes = [x for x in _find_array(payload) if isinstance(x, dict) and
                 str(_appx_value(x, "id", "folder_id", "folderId", "video_id", "videoId")) == str(source_item_id)]
        if not nodes:
            raise ValueError("Yodha source row was not found in the current folder. Re-extract the batch.")

    for node in nodes:
        candidates = []
        for field in fields:
            raw = _appx_value(node, field)
            if raw not in (None, ""):
                candidates.append((field, raw))
        nested = _appx_value(node, "download_links", "downloadLinks",
                             "encrypted_links", "encryptedLinks")
        if isinstance(nested, list):
            for entry in nested:
                if isinstance(entry, dict):
                    for field in fields:
                        raw = _appx_value(entry, field)
                        if raw not in (None, ""):
                            candidates.append((field, raw))
        for field, raw in candidates:
            url = _decrypt_appx(raw)
            if not url:
                continue
            path = urlparse(url).path.lower()
            looks_pdf = ("pdf" in field.lower() or "document" in field.lower() or
                         path.endswith(".pdf") or
                         folder_row and str(source_kind).upper() in ("PDF", "DOCUMENT", "FILE"))
            looks_video = path.endswith((".m3u8", ".mp4", ".m4v", ".mov", ".webm", ".mpd"))
            if media_type == "pdf" and looks_pdf:
                return {"url": url}
            if media_type == "video" and looks_video and not looks_pdf:
                return {"url": url}
    raise ValueError("Yodha did not return a fresh {} URL for this resource.".format(media_type))




def _appx_legacy_headers(row: ProviderSession) -> Dict[str, str]:
    """Build the legacy AppX headers used by the original provider handlers."""
    headers = {
        "Client-Service": "Appx",
        "Auth-Key": "appxapi",
        "Authorization": row.token,
        # The reference Yodha bearer-token flow deliberately sends an
        # empty User-ID. Other AppX tenants retain the conventional -2 fallback.
        "User-ID": row.user_id if row.slug == "yodha" else (row.user_id or "-2"),
    }
    # Vidyagram's original plugins/vidya.py handler does not send the optional
    # source=website header; preserve its exact upstream request profile.
    if row.slug != "vidyagram":
        headers["source"] = "website"
    return headers


def extract(session_id: str, batch_id: str) -> Dict[str, Any]:
    row = _get(session_id)
    if row.kind == "videocrypt":
        return studio_extended_adapters.videocrypt_extract(row, batch_id)
    if row.kind == "graphy": return studio_extended_adapters.graphy_extract(row, batch_id)
    if row.kind == "trainercentral": return studio_extended_adapters.trainercentral_extract(row, batch_id)
    if row.kind == "utkarsh": return studio_extended_adapters.utkarsh_extract(row, batch_id)
    if row.kind == "selectionway":
        return studio_extended_adapters.selectionway_extract(row, batch_id)
    if row.kind in ("extended_moodle", "extended_kgs"):
        return studio_extended_adapters.extract(row, batch_id)
    if not batch_id or len(batch_id) > 120:
        raise ValueError("A valid batch ID is required.")
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    title = "Batch " + batch_id

    if row.kind == "periodicpathshala":
        catalog = row.extra.get("catalog") or {}
        selected = catalog.get(str(batch_id))
        if selected is None:
            _periodic_catalog(row)
            selected = (row.extra.get("catalog") or {}).get(str(batch_id))
        if selected is None:
            raise ValueError("Selected batch is not in the authenticated Periodic Pathshala course list. Refresh batches.")
        title = _periodic_name(selected)
        try:
            # The website passes lc_id + lc_app_api_url when opening a linked
            # course. Reuse those values from the authenticated catalogue.
            course_detail_params = {"id": batch_id}
            catalog_linked = _periodic_linked_params(row, batch_id)
            if catalog_linked:
                course_detail_params["lc_id"] = catalog_linked["linked_course_id"]
                if catalog_linked.get("lc_app_api_url"):
                    course_detail_params["lc_app_api_url"] = catalog_linked["lc_app_api_url"]
            detail = _json(row.http.get(row.extra["base"] + "/get/coursenew_by_idv2",
                                        params=course_detail_params, timeout=25),
                           "Periodic Pathshala course detail")
            detail_rows = _periodic_rows(detail)
            if detail_rows:
                row.extra["course_detail"] = detail_rows[0]
                title = _periodic_name(detail_rows[0])
            elif isinstance(detail.get("data"), dict):
                row.extra["course_detail"] = detail["data"]
                title = _periodic_name(detail["data"])
        except Exception as exc:
            warnings.append("Course detail unavailable; using catalogue title: " + str(exc)[:100])
        return _periodic_folder_extract(row, batch_id, title)
    if row.kind == "vidyagram":
        base = "https://backend.vidyagramar.com"
        diagnostics: Dict[str, Any] = {}
        seen_urls = set()
        visited = {batch_id} if batch_id != "VG-EBOOKS-PACK" else set()
        if batch_id == "VG-EBOOKS-PACK":
            payload = _json(row.http.get(base + "/api/ebooks/all", timeout=35),
                            "Vidyagram e-books")
            title = "Vidyagram E-Books & PDFs"
            _vidyagram_walk(row, payload, items, visited, diagnostics=diagnostics,
                            seen_urls=seen_urls)
            if not items:
                warnings.append("No directly accessible PDF URLs were returned by the authenticated e-books endpoint.")
        else:
            catalog = row.extra.get("catalog") or _vidyagram_catalog(row)
            selected = next((x for x in catalog if _vidyagram_id(x) == batch_id), None)
            if not selected:
                raise ValueError("Batch is not present in the authenticated Vidyagram active catalog. Refresh batches and try again.")
            title = _vidyagram_name(selected)

            # The original Vidyagram Studio flow is course -> folder path ->
            # class playback. Resolve each class through the authenticated
            # playback endpoint so the provider returns its current signed URL.
            path_result = None
            try:
                path_result = _vidyagram_path_extract(row, batch_id, selected)
                title = (path_result.get("batch") or {}).get("name") or title
                items.extend(path_result.get("items") or [])
                warnings.extend(path_result.get("warnings") or [])

                # The original Studio output combines the course's 402 class
                # videos with the account's separate PDF notes library. Fetch
                # that provider endpoint for every selected course and merge
                # only PDFs, keeping the fresh signed URLs exactly as issued.
                try:
                    ebook_payload = _json(
                        row.http.get(base + "/api/ebooks/all", timeout=35),
                        "Vidyagram e-books",
                    )
                    ebook_items: List[Dict[str, Any]] = []
                    ebook_diagnostics: Dict[str, Any] = {}
                    _vidyagram_walk(
                        row, ebook_payload, ebook_items, set(),
                        diagnostics=ebook_diagnostics, seen_urls=set(),
                    )
                    existing_urls = {str(item.get("url") or "") for item in items}
                    for ebook_item in ebook_items:
                        ebook_url = str(ebook_item.get("url") or "")
                        if (ebook_item.get("type") == "pdf" and ebook_url and
                                ebook_url not in existing_urls):
                            ebook_item["source_provider"] = "vidyagram"
                            ebook_item["source_kind"] = "ebook"
                            items.append(ebook_item)
                            existing_urls.add(ebook_url)
                    if not any(item.get("type") == "pdf" and
                               item.get("source_kind") == "ebook" for item in items):
                        warnings.append("Vidyagram e-books endpoint returned no additional PDF notes.")
                except Exception as ebook_exc:
                    warnings.append("Vidyagram PDF notes could not be loaded: " + str(ebook_exc)[:140])
            except Exception as exc:
                warnings.append("Vidyagram course/folder playback flow failed; trying the authenticated folder catalogue: " + str(exc)[:140])

            # Compatibility fallback: some batches expose direct media fields
            # in the active catalogue or the legacy folder response.
            if not items:
                folder_payload = None
                folder_errors = []
                for path in ("/api/course-folders/" + batch_id,
                             "/courses/folder/" + batch_id):
                    try:
                        response = row.http.get(base + path, timeout=30)
                        folder_payload = _json(response, "Vidyagram course folder")
                        break
                    except Exception as exc:
                        folder_errors.append(str(exc)[:100])
                payload = [selected]
                if folder_payload is not None:
                    payload.append(folder_payload)
                elif folder_errors:
                    diagnostics["folder_lookup_failures"] = 1

                _vidyagram_walk(row, payload, items, visited, diagnostics=diagnostics,
                                seen_urls=seen_urls)
                unresolved = diagnostics.get("unresolved_media_fields", 0)
                unclassified = diagnostics.get("unclassified_media_fields", 0)
                folder_failures = diagnostics.get("folder_lookup_failures", 0)
                if unresolved:
                    warnings.append("{} media field(s) did not contain a direct URL or plain-URL Base64 value; protected/encrypted references were not altered.".format(unresolved))
                if unclassified:
                    warnings.append("{} URL field(s) were found but could not be confidently classified as video or PDF.".format(unclassified))
                if folder_failures:
                    warnings.append("{} folder request(s) failed; resources from the authenticated catalog response were still processed.".format(folder_failures))
            if not items:
                warnings.append("No directly accessible video/PDF URLs were returned for this account and batch. Check account entitlement or the provider's authorized playback response.")

    if row.kind == "appx_universal" and row.slug == "yodha":
        # Run the current folder-tree extractor first, then also run the original
        # txtExtractor AppX subject/topic/concept pipeline as a compatibility
        # fallback. Some Yodha batches expose content through only one of these.
        folder_result = _yodha_folder_extract(row, batch_id, title)
        items.extend(folder_result.get("items") or [])
        warnings.extend(folder_result.get("warnings") or [])
        title = (folder_result.get("batch") or {}).get("name") or title
    if row.kind == "appx_universal":
        base = row.extra["base"]
        config = row.extra.get("provider_config") or {}
        if not config.get("skip_course_detail"):
            try:
                detail = _json(row.http.get(base + "/get/course_by_id",
                                            params={"id": batch_id}, timeout=25),
                               "Batch detail").get("data") or []
                if isinstance(detail, list) and detail:
                    title = str(detail[0].get("course_name") or detail[0].get("courseName") or
                                 detail[0].get("name") or title)
            except Exception as exc:
                warnings.append("Batch detail unavailable: " + str(exc)[:120])

        configured_concepts = config.get("concept_ids") or []
        if isinstance(configured_concepts, str):
            configured_concepts = [x.strip() for x in configured_concepts.split(",") if x.strip()]
        if not configured_concepts:
            configured_concepts = (["4"] if row.slug == "mission-institute" else
                                   ["", "1", "4"] if row.slug == "yodha" else
                                   ["1", "4"] if row.slug == "appx-universal" else ["1"])
        # Some AppX tenants use an empty conceptid (rather than a fixed numeric
        # concept) for the v3 content endpoint. Preserve that empty sentinel for Yodha.
        fallback_concepts = ([""] if config.get("omit_concept_id") else
                             list(dict.fromkeys(
                                 str(x) for x in configured_concepts if str(x) or row.slug == "yodha"
                             )))

        # The legacy AppX subject/topic/content endpoints in the reference
        # TXT-EXTRACTOR flow use source=website. The folder-tree extractor above
        # deliberately switches the shared session to Source=windows; do not let
        # that Windows profile leak into the legacy V3 fallback requests.
        legacy_headers = _appx_legacy_headers(row)
        subjects_by_id: Dict[str, Dict[str, Any]] = {}
        subject_errors = []
        subject_shapes = []
        catalog_item = (row.extra.get("appx_catalog_items") or {}).get(str(batch_id), {})
        catalog_meta = catalog_item.get("safe_meta") or {}
        id_fields = catalog_item.get("id_fields") or {}
        course_candidates = []
        for key in ("courseid", "course_id", "courseId", "courseid_enc",
                    "course_id_enc", "batchid", "batch_id", "productid", "product_id", "id"):
            for actual_key, value in id_fields.items():
                if actual_key.lower() == key.lower() and value not in course_candidates:
                    course_candidates.append(value)
        if str(batch_id) not in course_candidates:
            course_candidates.append(str(batch_id))
        # Match the reference TXT-EXTRACTOR AppX V3 flow:
        # GET /get/allsubjectfrmlivecourseclass?courseid=<batch_id>&start=-1.
        # Yodha's host returns HTTP 200 with data=[] when start=-1 is omitted.
        # Folder-wise Yodha batches (folder_wise_course=1) are served by the
        # folder_contentsv3 tree, not the legacy subject/topic catalogue. The
        # reference AppX folder extractor also does not require allsubject... for
        # these batches. Avoid a guaranteed empty-data warning and redundant call.
        yodha_folder_only = (
            row.slug == "yodha" and str(catalog_meta.get("folder_wise_course") or "") == "1"
        )
        subject_modes = (() if yodha_folder_only else
                         ("",) if row.slug == "yodha" or config.get("legacy_appx_flow") else ("0", "1", ""))
        for course_candidate in course_candidates:
            for folder_mode in subject_modes:
                params = {"courseid": course_candidate}
                if row.slug == "yodha":
                    params["start"] = "-1"
                if folder_mode:
                    params["folder_wise_course"] = folder_mode
                try:
                    response = row.http.get(base + "/get/allsubjectfrmlivecourseclass",
                                            params=params, headers=legacy_headers, timeout=25)
                    payload = _json(response, "Subject list")
                    found_rows = _find_array(payload)
                    # Keep only structural metadata in diagnostics; never log tokens,
                    # user records, emails, phone numbers or raw API response bodies.
                    data_value = payload.get("data")
                    subject_shapes.append(
                        "courseid={} folder_wise_course={} start={} HTTP {} keys={} data_type={} data_count={}".format(
                            str(course_candidate)[:80], folder_mode or "(omitted)",
                            params.get("start", "(omitted)"), response.status_code,
                            ",".join(sorted(str(k) for k in payload.keys())[:12]) or "-",
                            type(data_value).__name__,
                            len(data_value) if isinstance(data_value, (list, dict)) else "-"
                        )
                    )
                    for subject in found_rows:
                        if not isinstance(subject, dict):
                            continue
                        ident = str(_appx_value(subject, "subjectid", "subject_id", "subjectId", "id"))
                        if ident:
                            subjects_by_id.setdefault(ident, subject)
                    if subjects_by_id:
                        break
                except Exception as exc:
                    subject_errors.append(str(exc)[:140])
            if subjects_by_id:
                break
        subjects = list(subjects_by_id.values())
        if not subjects and not yodha_folder_only:
            detail = (" | ".join(subject_shapes[-6:]) if subject_shapes else
                      subject_errors[-1] if subject_errors else
                      "No response metadata was available.")
            catalog_detail = ""
            if catalog_item:
                catalog_detail = " Batch catalogue keys={} ID fields={} safe_meta={}".format(
                    ",".join(catalog_item.get("keys") or [])[:500],
                    json.dumps(id_fields, ensure_ascii=True)[:500],
                    json.dumps(catalog_meta, ensure_ascii=True)[:300]
                )
            warnings.append("No subjects returned by this AppX host. " + detail + catalog_detail)

        seen_urls = {str(x.get("url")) for x in items if isinstance(x, dict) and x.get("url")}
        decode_failures = 0
        for sub in subjects:
            sid = str(_appx_value(sub, "subjectid", "subject_id", "subjectId", "id"))
            if not sid:
                continue
            topics_by_id: Dict[str, Dict[str, Any]] = {}
            topic_errors = []
            topic_modes = (("", "0", "1") if row.slug == "yodha" else
                           ("",) if config.get("legacy_appx_flow") else ("0", "1", ""))
            for folder_mode in topic_modes:
                topic_params = {"courseid": batch_id, "subjectid": sid}
                if row.slug == "yodha":
                    topic_params["start"] = "-1"
                if folder_mode:
                    topic_params["folder_wise_course"] = folder_mode
                try:
                    payload = _json(row.http.get(base + "/get/alltopicfrmlivecourseclass",
                                                 params=topic_params, headers=legacy_headers, timeout=25), "Topic list")
                    for topic in _find_array(payload):
                        if not isinstance(topic, dict):
                            continue
                        ident = str(_appx_value(topic, "topicid", "topic_id", "topicId", "id"))
                        if ident:
                            topics_by_id.setdefault(ident, topic)
                except Exception as exc:
                    topic_errors.append(str(exc)[:100])
            topics = list(topics_by_id.values())
            if not topics and topic_errors:
                warnings.append("Topic listing failed for subject {}: {}".format(sid, topic_errors[-1]))

            for topic in topics:
                tid = str(_appx_value(topic, "topicid", "topic_id", "topicId", "id"))
                if not tid:
                    continue
                concept_ids = []
                concept_error = ""
                if config.get("omit_concept_id"):
                    # Original Vidya handler calls topic content with topicid,
                    # courseid, subjectid and start only.
                    concept_ids = [""]
                else:
                    try:
                        concept_payload = _json(row.http.get(
                            base + "/get/allconceptfrmlivecourseclass",
                            params={"courseid": batch_id, "subjectid": sid, "topicid": tid, "start": "-1"},
                            headers=legacy_headers, timeout=25
                        ), "Concept list")
                        for concept in _find_array(concept_payload):
                            if isinstance(concept, dict):
                                cid = str(_appx_value(concept, "conceptid", "concept_id", "conceptId", "id"))
                            else:
                                cid = str(concept or "") if isinstance(concept, (str, int)) else ""
                            if cid and cid not in concept_ids:
                                concept_ids.append(cid)
                    except Exception as exc:
                        concept_error = str(exc)[:120]

                if not concept_ids:
                    # Older AppX tenants use fixed concept IDs and may not expose
                    # the all-concepts endpoint at all.
                    concept_ids = fallback_concepts[:]
                    if concept_error:
                        warnings.append("Topic {} concept lookup unavailable; tried legacy IDs {}.".format(
                            tid, ",".join(concept_ids)))

                content_by_signature: Dict[str, Dict[str, Any]] = {}
                content_errors = []
                content_modes = (("", "0", "1") if row.slug == "yodha" else
                                 ("",) if config.get("legacy_appx_flow") else ("0", "1", ""))
                for cid in concept_ids:
                    for folder_mode in content_modes:
                        mode_params = {
                            "courseid": batch_id, "subjectid": sid, "topicid": tid,
                            "start": "-1",
                        }
                        if not config.get("omit_concept_id"):
                            mode_params["conceptid"] = cid
                        if folder_mode:
                            mode_params["folder_wise_course"] = folder_mode
                        try:
                            payload = _json(row.http.get(
                                base + "/get/livecourseclassbycoursesubtopconceptapiv3",
                                params=mode_params, headers=legacy_headers, timeout=30
                            ), "Topic content")
                            for resource in _find_array(payload):
                                if not isinstance(resource, dict):
                                    continue
                                name = _appx_value(resource, "Title", "title", "name", "class_name")
                                video_raw = _appx_value(resource, "download_link", "downloadLink",
                                                        "embed_url", "embedUrl", "video_url", "videoUrl")
                                pdf_raw = _appx_value(resource, "pdf_link", "pdfLink", "pdf_link2", "pdfLink2",
                                                      "file_url", "fileUrl", "document_url")
                                signature = str(_appx_value(resource, "id", "class_id", "classId") or name) + "|" + str(video_raw) + "|" + str(pdf_raw)
                                content_by_signature.setdefault(signature, resource)
                        except Exception as exc:
                            content_errors.append(str(exc)[:120])

                if not content_by_signature and content_errors:
                    warnings.append("Skipped topic {}: {}".format(tid, content_errors[-1]))
                    continue

                for resource in content_by_signature.values():
                    name = _appx_value(resource, "Title", "title", "name", "class_name") or "Untitled"
                    fields = (
                        (_appx_value(resource, "download_link", "downloadLink", "embed_url",
                                     "embedUrl", "video_url", "videoUrl"), "video"),
                        (_appx_value(resource, "pdf_link", "pdfLink", "file_url", "fileUrl",
                                     "document_url"), "pdf"),
                    )
                    for raw_link, kind in fields:
                        if not raw_link:
                            continue
                        link = _decrypt_appx(raw_link)
                        if not link:
                            decode_failures += 1
                            continue
                        if link in seen_urls:
                            continue
                        seen_urls.add(link)
                        _item(items, name, link, kind,
                              subject=_appx_value(sub, "subject_name", "subjectName", "name"),
                              topic=_appx_value(topic, "topic_name", "topicName", "name"))
                    if len(items) >= MAX_ITEMS:
                        warnings.append("Stopped at the 12,000-resource safety limit.")
                        return {"batch": {"id": batch_id, "name": title},
                                "items": items, "warnings": warnings}

        if decode_failures:
            warnings.append("{} encrypted media field(s) could not be decoded or were not direct HTTP(S) URLs.".format(decode_failures))
        if not items:
            warnings.append("No direct media URLs found. Check this institute's concept IDs, folder mode and account access.")
    if row.kind in ("classx", "appx", "samyak"):
        base = row.extra["base"]
        detail = _json(row.http.get(base + "/get/course_by_id", params={"id": batch_id}, timeout=25),
                       "Batch detail").get("data") or []
        if isinstance(detail, list) and detail:
            title = str(detail[0].get("course_name") or title)
        subjects = _json(row.http.get(base + "/get/allsubjectfrmlivecourseclass",
                                      params={"courseid": batch_id}, timeout=25), "Subject list").get("data") or []
        for sub in subjects:
            sid = str(sub.get("subjectid") or "")
            if not sid:
                continue
            topics = _json(row.http.get(base + "/get/alltopicfrmlivecourseclass",
                                        params={"courseid": batch_id, "subjectid": sid}, timeout=25),
                           "Topic list").get("data") or []
            for topic in topics:
                tid = str(topic.get("topicid") or "")
                if not tid:
                    continue
                params = {"courseid": batch_id, "subjectid": sid, "topicid": tid, "start": "-1"}
                data = _json(row.http.get(base + "/get/livecourseclassbycoursesubtopconceptapiv3",
                                          params=params, timeout=30), "Topic content").get("data") or []
                for resource in data:
                    name = resource.get("Title") or "Untitled"
                    video = _decrypt_appx(resource.get("download_link") or resource.get("embed_url"))
                    pdf = _decrypt_appx(resource.get("pdf_link"))
                    _item(items, name, video, "video", subject=sub.get("subject_name", ""), topic=topic.get("topic_name", ""))
                    _item(items, name, pdf, "pdf", subject=sub.get("subject_name", ""), topic=topic.get("topic_name", ""))
                    if len(items) >= MAX_ITEMS:
                        warnings.append("Stopped at the 12,000-resource safety limit.")
                        return {"batch": {"id": batch_id, "name": title}, "items": items, "warnings": warnings}
    elif row.kind == "penpencil":
        base = "https://api.penpencil.xyz"
        detail = _json(row.http.get(f"{base}/v3/batches/{batch_id}/details", timeout=25), "Batch detail").get("data") or {}
        title = str(detail.get("name") or title)
        for sub in detail.get("subjects") or []:
            sid = str(sub.get("_id") or "")
            if not sid:
                continue
            for content_type in ("videos", "notes"):
                for page in range(1, 51):
                    data = _json(row.http.get(f"{base}/v2/batches/{batch_id}/subject/{sid}/contents",
                                              params={"page": page, "tag": "", "contentType": content_type},
                                              timeout=25), "Course contents").get("data") or []
                    if not data:
                        break
                    for item in data:
                        url = item.get("url") or item.get("videoUrl") or item.get("fileUrl")
                        _item(items, item.get("topic") or item.get("title"), url,
                              "pdf" if content_type == "notes" else "video",
                              subject=sub.get("name", ""))
                    if len(data) < 20 or len(items) >= MAX_ITEMS:
                        break
    elif row.kind == "careerwill":
        base = "https://elearn.crwilladmin.com/api/v1/comp"
        topics = _json(row.http.get(f"{base}/batch-topic/{batch_id}",
                                    params={"type": "class", "token": row.token}, timeout=25),
                       "Topic list").get("data", {}).get("batch_topic", []) or []
        for topic in topics:
            tid = str(topic.get("id") or topic.get("topicId") or "")
            if not tid:
                continue
            detail = _json(row.http.get(f"{base}/batch-detail/{batch_id}",
                                        params={"redirectBy": "mybatch", "topicId": tid, "token": row.token},
                                        timeout=30), "Topic content")
            _walk_urls(detail, items, str(topic.get("topicName") or "Lesson"))
    elif row.kind == "classplus":
        root = _json(row.http.get("https://api.classplusapp.com/v2/course/content/get",
                                  params={"courseId": batch_id}, timeout=25), "Course content")
        title = str((root.get("data") or {}).get("name") or title)
        _classplus_walk(row, batch_id, (root.get("data") or {}).get("courseContent") or [], items, set())
    elif row.kind == "exampur":
        subjects = _json(row.http.get(f"https://auth.exampurcache.xyz/course_subject/{batch_id}", timeout=25),
                         "Subject list").get("data") or []
        for subject in subjects:
            sid = str(subject.get("_id") or "")
            chapters = _json(row.http.get(f"https://auth.exampurcache.xyz/course_material/chapter/{sid}/{batch_id}",
                                          timeout=25), "Chapter list").get("data") or []
            for chapter in chapters:
                cid = str(chapter.get("_id") or chapter.get("id") or chapter)
                material = _json(row.http.get(f"https://auth.exampurcache.xyz/course_material/material/{sid}/{batch_id}/{cid}",
                                              timeout=25), "Chapter material")
                _walk_urls(material, items, str(subject.get("title") or "Lesson"))
    elif row.kind == "custom_rest":
        payload = _custom_extract(row, batch_id)
        _walk_urls(payload, items, "Resource")
    elif row.kind == "chandra":
        auth = {"Auth": os.environ.get("CHANDRA_APP_AUTH", "").strip(), "token": row.token}
        subjects = _json(row.http.get(
            "https://api.chandrainstitute.com/pdo/api/api.php/get/list/subjects/videos/all/" + batch_id,
            headers=auth, timeout=25), "Subject list").get("response") or []
        for sub in subjects:
            sid = str(sub.get("subject_id") or "")
            if not sid:
                continue
            body = {"course_id": batch_id, "subject_id": sid, "u_id": row.user_id}
            chapters = _json(row.http.post(
                "https://api.chandrainstitute.com/api/v2/api.php/get/class/all/chapters/list",
                data=json.dumps(body), headers=auth, timeout=25), "Chapter list").get("response") or []
            for chapter in chapters:
                try:
                    video_id = base64.b64decode(str(chapter.get("youtubeId") or "")).decode("utf-8")
                except Exception:
                    video_id = ""
                if video_id:
                    _item(items, chapter.get("chapter_name"), "https://youtu.be/" + video_id,
                          "video", subject=sub.get("subject_name", ""))
    return {"batch": {"id": batch_id, "name": title}, "items": items, "warnings": warnings}


def _walk_urls(value: Any, items: list, prefix: str = "Resource") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(child, str) and _safe_url(child):
                kind = "pdf" if "pdf" in key.lower() or child.lower().split("?")[0].endswith(".pdf") else "video"
                _item(items, value.get("title") or value.get("topicName") or prefix, child, kind)
            elif isinstance(child, (dict, list)):
                _walk_urls(child, items, str(value.get("title") or value.get("topicName") or prefix))
    elif isinstance(value, list):
        for child in value:
            _walk_urls(child, items, prefix)


def _classplus_walk(row: ProviderSession, course_id: str, nodes: list, items: list, seen: set) -> None:
    for node in nodes:
        if not isinstance(node, dict):
            continue
        name = node.get("name") or node.get("title") or "Resource"
        resources = node.get("resources") or {}
        for video in resources.get("videos") or []:
            if isinstance(video, dict):
                _walk_urls(video, items, str(name))
            elif isinstance(video, str):
                _item(items, name, video, "video")
        for file in resources.get("files") or []:
            if isinstance(file, dict):
                _walk_urls(file, items, str(name))
            elif isinstance(file, str):
                _item(items, name, file, "pdf")
        node_id = str(node.get("id") or "")
        if node_id and node_id not in seen and (node.get("contentType") == 1 or node.get("folderId")):
            seen.add(node_id)
            data = _json(row.http.get("https://api.classplusapp.com/v2/course/content/get",
                                      params={"courseId": course_id, "folderId": node_id}, timeout=25),
                         "Folder content").get("data") or {}
            _classplus_walk(row, course_id, data.get("courseContent") or [], items, seen)

def _custom_endpoint(base: str, path: str) -> str:
    from urllib.parse import urljoin, urlparse
    if not base.startswith("https://") or not path or path.startswith("//"):
        raise ValueError("Custom REST adapter requires an HTTPS base URL and relative endpoint paths.")
    url = urljoin(base.rstrip("/") + "/", path.lstrip("/"))
    if urlparse(url).netloc != urlparse(base).netloc:
        raise ValueError("Custom REST endpoint must remain on the configured host.")
    return url


def _find_array(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("batches", "courses", "items", "results", "data", "courseList"):
            if key in value:
                found = _find_array(value[key])
                if found:
                    return found
        for child in value.values():
            if isinstance(child, (dict, list)):
                found = _find_array(child)
                if found:
                    return found
    return []


def _find_user_id(value: Any, in_user_object: bool = False) -> str:
    """Find the AppX account ID across nested response variants."""
    if isinstance(value, list):
        for child in value:
            found = _find_user_id(child, in_user_object)
            if found:
                return found
    elif isinstance(value, dict):
        for key in ("userid", "user_id", "userId", "userID", "user-id"):
            candidate = value.get(key)
            if candidate not in (None, ""):
                return str(candidate)
        if in_user_object:
            candidate = value.get("id") or value.get("_id")
            if candidate not in (None, ""):
                return str(candidate)
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                found = _find_user_id(child, in_user_object or str(key).lower() in
                                      ("user", "users", "profile", "account", "customer"))
                if found:
                    return found
    return ""


def _find_token(value: Any) -> str:
    # AppX gateways may wrap login data in a list (e.g. data: [{...}]).
    if isinstance(value, list):
        for child in value:
            found = _find_token(child)
            if found:
                return found
    elif isinstance(value, dict):
        for key in ("access_token", "accessToken", "token", "authToken", "auth_token", "jwt", "jwtToken"):
            candidate = value.get(key)
            if candidate not in (None, "") and not isinstance(candidate, (dict, list)):
                return str(candidate)
        for child in value.values():
            if isinstance(child, (dict, list)):
                found = _find_token(child)
                if found:
                    return found
    return ""


def _custom_login(slug: str, username: str, password: str, token: str,
                  config: Dict[str, Any]) -> Dict[str, Any]:
    base = str(config.get("base_url") or "").rstrip("/")
    mode = str(config.get("auth_mode") or "none")
    http = requests.Session()
    auth_token = token.strip()
    if mode == "login_token":
        path = str(config.get("login_path") or "")
        if not username.strip() or not password or not path:
            raise ValueError("Custom REST login needs username, password and login endpoint.")
        url = _custom_endpoint(base, path)
        response = http.post(url, json={"email": username.strip(), "username": username.strip(),
                                        "phone": username.strip(), "password": password}, timeout=25)
        data = _json(response, "Custom provider login")
        auth_token = _find_token(data)
        if not auth_token and not http.cookies:
            raise ValueError("Login response did not include a recognized token or session cookie.")
    elif mode in ("bearer", "header"):
        if not auth_token:
            raise ValueError("A runtime access token is required.")
    if mode == "bearer" and auth_token:
        http.headers["Authorization"] = "Bearer " + auth_token
    elif mode == "header" and auth_token:
        http.headers["Authorization"] = auth_token
    return _store(ProviderSession(slug, "custom_rest", http, token=auth_token,
                                  extra={"config": config, "base": base}))


def _custom_batches(row: ProviderSession) -> List[Dict[str, str]]:
    config = row.extra["config"]
    path = str(config.get("batches_path") or "")
    if not path:
        raise ValueError("Configure the batch-list endpoint for this provider.")
    response = row.http.get(_custom_endpoint(row.extra["base"], path), timeout=25)
    data = _json(response, "Custom batch list")
    rows = _find_array(data)
    result = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        ident = item.get("id") or item.get("batchId") or item.get("courseId") or item.get("_id")
        name = item.get("name") or item.get("batchName") or item.get("course_name") or item.get("title")
        if ident:
            result.append({"id": str(ident), "name": str(name or "Untitled batch")})
    return result


def _custom_extract(row: ProviderSession, batch_id: str) -> Any:
    config = row.extra["config"]
    path = str(config.get("contents_path") or "")
    if not path:
        raise ValueError("Configure the content endpoint for this provider.")
    path = path.replace("{batch_id}", batch_id).replace("{course_id}", batch_id)
    url = _custom_endpoint(row.extra["base"], path)
    response = row.http.get(url, params={"batch_id": batch_id, "batchId": batch_id,
                                         "course_id": batch_id, "courseId": batch_id}, timeout=35)
    return _json(response, "Custom course content")
