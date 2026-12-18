"""Dedicated web adapters for providers that do not use AppX/TeachX auth.

Sessions are held in the parent Studio process only. This module never downloads
media; it returns direct provider URLs for the TXT/JSON manifest exporter.
"""
from __future__ import annotations

from typing import Any, Dict, List
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
import requests


def _origin(value: str) -> str:
    value = str(value or "").strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Enter a valid HTTPS provider portal URL.")
    return value


def _json(response: requests.Response, label: str) -> Any:
    if response.status_code < 200 or response.status_code >= 300:
        raise ValueError(f"{label} failed (HTTP {response.status_code}).")
    try:
        data = response.json()
    except Exception:
        raise ValueError(f"{label} returned a non-JSON response.")
    if isinstance(data, dict) and (data.get("exception") or data.get("errorcode")):
        raise ValueError(str(data.get("message") or data.get("error") or label)[:200])
    if isinstance(data, dict) and (data.get("success") is False or data.get("status") is False):
        raise ValueError(str(data.get("message") or data.get("msg") or label)[:200])
    return data


def login(slug: str, username: str, password: str, token: str,
          provider_config: Dict[str, Any], user_id: str = "") -> Dict[str, Any]:
    if slug == "moodle":
        base = _origin(provider_config.get("base_url") or "")
        http = requests.Session()
        http.headers.update({"User-Agent": "Mozilla/5.0 (compatible; BookpdfStudio/1.0)",
                             "Accept": "application/json, text/plain, */*"})
        access = str(token or "").strip()
        if not access:
            if not username.strip() or not password:
                raise ValueError("Moodle needs username and password, or an existing Web Service token.")
            response = http.post(base + "/login/token.php",
                                 data={"username": username.strip(), "password": password,
                                       "service": "moodle_mobile_app"},
                                 timeout=25)
            payload = _json(response, "Moodle token login")
            access = str(payload.get("token") or "")
            if not access:
                raise ValueError(str(payload.get("error") or payload.get("errorcode") or
                                     "Moodle did not issue a Web Service token.")[:180])
        return {"kind": "extended_moodle", "http": http, "user_id": "",
                "token": access, "extra": {"base": base, "config": provider_config}}

    if slug == "kgs":
        base = "https://api.khanglobalstudies.com"
        http = requests.Session()
        http.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*",
                             "Origin": "https://www.khanglobalstudies.com",
                             "Referer": "https://www.khanglobalstudies.com/"})
        return {"kind": "extended_kgs", "http": http, "user_id": "",
                "token": "", "extra": {"base": base, "config": provider_config}}
    raise ValueError("Unknown dedicated provider adapter.")


def _moodle_call(row: Any, function: str, **params: Any) -> Any:
    query = {"wstoken": row.token, "wsfunction": function, "moodlewsrestformat": "json"}
    query.update(params)
    response = row.http.post(row.extra["base"] + "/webservice/rest/server.php",
                             data=query, timeout=35)
    return _json(response, "Moodle " + function)


def _array(data: Any) -> List[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("courses", "data", "items", "results", "course"):
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def batches(row: Any) -> List[Dict[str, str]]:
    if row.kind == "extended_moodle":
        data = _moodle_call(row, "core_enrol_get_users_courses", userid=0)
        rows = _array(data)
        if not rows:
            # Some custom Moodle services expose only the all-courses function.
            data = _moodle_call(row, "core_course_get_courses")
            rows = [x for x in _array(data) if int(x.get("id") or 0) > 1]
        return [{"id": str(x.get("id")), "name": str(x.get("fullname") or x.get("shortname") or "Moodle course")}
                for x in rows if x.get("id") is not None]
    if row.kind == "extended_kgs":
        response = row.http.get(row.extra["base"] + "/cms/all-courses",
                                params={"medium": 0}, timeout=30)
        data = _json(response, "KGS course catalog")
        rows = _array(data)
        return [{"id": str(x.get("id") or x.get("course_id") or x.get("_id")),
                 "name": str(x.get("title") or x.get("name") or x.get("course_name") or "KGS course")}
                for x in rows if x.get("id") or x.get("course_id") or x.get("_id")]
    return []


def _append_token(url: str, token: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if not any(k == "token" for k, _ in pairs):
        pairs.append(("token", token))
    return urlunparse(parsed._replace(query=urlencode(pairs)))


def _walk(value: Any, items: list, prefix: str = "", token: str = "") -> None:
    if len(items) >= 12000:
        return
    if isinstance(value, list):
        for child in value:
            _walk(child, items, prefix, token)
        return
    if not isinstance(value, dict):
        return
    title = str(value.get("name") or value.get("title") or value.get("filename") or prefix or "Resource")
    for key, child in value.items():
        if isinstance(child, str) and child.startswith(("https://", "http://")):
            low = (key + " " + child).lower()
            kind = "pdf" if ".pdf" in low else "video" if any(ext in low for ext in (".m3u8", ".mp4", ".mpd", ".webm")) else "other"
            link = _append_token(child, token) if token and "/pluginfile.php/" in child else child
            parsed = urlparse(link)
            if parsed.scheme in ("https", "http") and parsed.netloc:
                items.append({"name": title[:240], "url": link, "type": kind})
        elif isinstance(child, (dict, list)):
            _walk(child, items, title, token)


def extract(row: Any, batch_id: str) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    title = "Batch " + batch_id
    if row.kind == "extended_moodle":
        sections = _moodle_call(row, "core_course_get_contents", courseid=int(batch_id))
        if isinstance(sections, dict) and sections.get("exception"):
            raise ValueError(str(sections.get("message") or "Moodle course content failed"))
        for section in sections if isinstance(sections, list) else []:
            if not isinstance(section, dict):
                continue
            section_name = str(section.get("name") or "Section")
            for module in section.get("modules") or []:
                if not isinstance(module, dict):
                    continue
                module_name = str(module.get("name") or section_name)
                for file in module.get("contents") or []:
                    if not isinstance(file, dict):
                        continue
                    url = str(file.get("fileurl") or "")
                    if url:
                        link = _append_token(url, row.token)
                        name = str(file.get("filename") or module_name)
                        kind = "pdf" if name.lower().endswith(".pdf") or ".pdf" in url.lower() else "video"
                        items.append({"name": name[:240], "url": link, "type": kind,
                                      "subject": section_name, "topic": module_name})
        if not items:
            warnings.append("Moodle returned no direct file URLs for this course; some activities may require browser-session access.")
    elif row.kind == "extended_kgs":
        base = row.extra["base"]
        course_id = str(batch_id)
        try:
            course = _json(row.http.get(base + "/v1/courses/" + course_id, timeout=30), "KGS course detail")
            _walk(course, items, "KGS")
            title = str((course.get("data") or {}).get("title") if isinstance(course, dict) else "") or title
        except Exception as exc:
            warnings.append("Course detail endpoint unavailable: " + str(exc)[:140])
        # The KGS catalog can contain video IDs; resolve each with the documented video endpoint.
        data = course if "course" in locals() else {}
        rows = _array(data)
        for entry in rows:
            vid = entry.get("video_id") or entry.get("videoId")
            if not vid:
                continue
            try:
                resolved = _json(row.http.get(base + "/v4/courses/video/" + str(vid), timeout=25), "KGS video")
                _walk(resolved, items, str(entry.get("title") or "KGS video"))
            except Exception as exc:
                warnings.append("A KGS video could not be resolved: " + str(exc)[:100])
        if not items:
            warnings.append("KGS returned no direct media URLs for this course.")
    return {"title": title, "items": items, "warnings": warnings,
            "count": len(items), "video_count": sum(x["type"] == "video" for x in items),
            "pdf_count": sum(x["type"] == "pdf" for x in items)}


# SelectionWay uses a separate Opsolve API and a user-owned runtime token.
_SELECTIONWAY_BASES = (
    "https://selectionskills.opsolve.xyz/api/v1",
    "https://backend.opsolve.xyz/api/v1",
)


def _jwt_claims(token: str) -> Dict[str, Any]:
    import base64, json
    parts = str(token or "").removeprefix("Bearer ").strip().split(".")
    if len(parts) != 3:
        return {}
    try:
        raw = parts[1].replace("-", "+").replace("_", "/")
        raw += "=" * (-len(raw) % 4)
        value = json.loads(base64.b64decode(raw).decode("utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _selectionway_rows(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, dict):
        payload = payload.get("data", payload.get("courses", []))
    if not isinstance(payload, list):
        return []
    out, seen = [], set()
    for item in payload:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "LiveCourse") != "LiveCourse":
            continue
        slug = str(item.get("productSlug") or item.get("slug") or "").strip()
        if not slug or slug.lower() in seen:
            continue
        seen.add(slug.lower())
        out.append({"id": slug, "name": str(item.get("name") or item.get("title") or slug)})
    return out


def _selectionway_walk(value: Any, items: List[Dict[str, Any]], seen: set,
                       subject: str = "", topic: str = "") -> None:
    if len(items) >= 12000:
        return
    if isinstance(value, list):
        for child in value:
            _selectionway_walk(child, items, seen, subject, topic)
        return
    if not isinstance(value, dict):
        return
    here_subject = str(value.get("subjectName") or value.get("subject_name") or subject)
    here_topic = str(value.get("name") or value.get("title") or value.get("folderName") or topic)
    for key, child in value.items():
        if isinstance(child, str) and child.startswith(("https://", "http://")):
            low = (key + " " + child.split("?", 1)[0]).lower()
            kind = "pdf" if "pdf" in low or low.endswith(".pdf") else "video"
            url = child.strip()
            if url not in seen:
                seen.add(url)
                items.append({"name": str(value.get("name") or value.get("title") or here_topic or "Resource")[:240],
                              "url": url, "type": kind, "subject": here_subject, "topic": here_topic})
        elif isinstance(child, (dict, list)):
            _selectionway_walk(child, items, seen, here_subject, here_topic)


def selectionway_login(username: str, password: str, token: str, user_id: str = "") -> Dict[str, Any]:
    import requests
    auth = str(token or "").removeprefix("Bearer ").strip()
    identity = str(username or "").strip()
    pin = str(password or "")
    if not auth and "*" in identity and not pin:
        identity, pin = identity.split("*", 1)
    http = requests.Session()
    http.headers.update({"Accept": "application/json, text/plain, */*",
                         "User-Agent": "Mozilla/5.0 (compatible; BookpdfStudio/1.0)",
                         "Origin": "https://selectionway.com", "Referer": "https://selectionway.com/"})
    if not auth:
        if not identity or not pin:
            raise ValueError("SelectionWay ke liye phone/email + PIN ya existing JWT token chahiye.")
        normalized = identity if "@" in identity else (''.join(c for c in identity if c.isdigit())[-10:])
        if not normalized:
            raise ValueError("Valid SelectionWay phone number or email enter karein.")
        field = {"email": normalized} if "@" in normalized else {"phone_number": normalized}
        errors = []
        for base in _SELECTIONWAY_BASES:
            try:
                response = http.post(base + "/auth/v2/login-with-pin",
                                     json={**field, "pin": pin},
                                     headers={"Content-Type": "application/json"}, timeout=25)
                data = _json(response, "SelectionWay login")
                body = data.get("data") if isinstance(data.get("data"), dict) else {}
                auth = str(body.get("token") or "")
                if auth and str(data.get("status") or "").lower() == "success":
                    break
                errors.append(str(data.get("message") or "Login response did not include a token."))
            except Exception as exc:
                errors.append(str(exc)[:120])
        if not auth:
            raise ValueError("SelectionWay login failed: " + (errors[-1] if errors else "No supported response."))
    claims = _jwt_claims(auth)
    account_id = str(claims.get("sub") or claims.get("id") or user_id or "")
    derived_uid = str(claims.get("userId") or claims.get("user_id") or
                      (account_id.split("-")[0] if account_id else "") or user_id)
    if not derived_uid:
        derived_uid = str(user_id or "")
    http.headers.update({"Authorization": "Bearer " + auth})
    if derived_uid:
        http.headers["userId"] = derived_uid
    http.headers["Content-Type"] = "application/json"
    return {"kind": "selectionway", "http": http, "token": auth,
            "user_id": derived_uid, "extra": {"account_id": account_id, "base": _SELECTIONWAY_BASES[0]}}


def selectionway_batches(row: Any) -> List[Dict[str, str]]:
    errors = []
    bases = [row.extra.get("base")] + [x for x in _SELECTIONWAY_BASES if x != row.extra.get("base")]
    for base in bases:
        try:
            response = row.http.get(base + "/my-purchases", timeout=25)
            data = _json(response, "SelectionWay purchased batches")
            batches = _selectionway_rows(data)
            if batches:
                row.extra["base"] = base
                return batches
            # Empty purchases are a valid account response, do not silently swap identities.
            if isinstance(data, dict) and isinstance(data.get("data"), list):
                row.extra["base"] = base
                return []
        except Exception as exc:
            errors.append(str(exc)[:120])
    raise ValueError("SelectionWay batch list failed: " + (errors[-1] if errors else "No purchased LiveCourse batches found."))


def selectionway_extract(row: Any, batch_id: str) -> Dict[str, Any]:
    slug = str(batch_id).strip()
    if not slug or "/" in slug or ".." in slug:
        raise ValueError("Invalid SelectionWay course slug.")
    base = row.extra.get("base") or _SELECTIONWAY_BASES[0]
    profile = None
    content = None
    errors = []
    bases = [base] + [x for x in _SELECTIONWAY_BASES if x != base]
    for candidate in bases:
        try:
            p, c = row.http.get(candidate + "/livecourse/" + slug, timeout=25), row.http.get(
                candidate + "/livecourse-content/" + slug, timeout=35)
            profile = _json(p, "SelectionWay course profile") if p.status_code < 400 else None
            content = _json(c, "SelectionWay course content")
            base = candidate
            row.extra["base"] = candidate
            break
        except Exception as exc:
            errors.append(str(exc)[:120])
    if content is None:
        raise ValueError("SelectionWay course content failed: " + (errors[-1] if errors else "No content returned."))
    payload = content.get("data", content) if isinstance(content, dict) else content
    items: List[Dict[str, Any]] = []
    _selectionway_walk(payload, items, set())
    title = ""
    if isinstance(profile, dict):
        body = profile.get("data") if isinstance(profile.get("data"), dict) else profile
        title = str(body.get("name") or body.get("title") or "")
    warnings = []
    if not items:
        warnings.append("SelectionWay returned folder metadata but no direct media URLs; this batch may require additional nested folder resolution.")
    return {"batch": {"id": slug, "name": title or slug}, "items": items,
            "warnings": warnings, "count": len(items),
            "video_count": sum(x["type"] == "video" for x in items),
            "pdf_count": sum(x["type"] == "pdf" for x in items)}


# VideoCrypt family (the JWT and User ID are supplied by the account owner).
_VIDEOCRYPT_API = "https://appapi.videocrypt.in/data_model"


def videocrypt_login(slug: str, token: str, user_id: str) -> Dict[str, Any]:
    import re
    access = str(token or "").strip().removeprefix("Bearer ").strip()
    uid = str(user_id or "").strip()
    if not access or not uid:
        raise ValueError("VideoCrypt/Study LAB requires your own JWT token and User ID.")
    if len(access) > 4096 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", uid):
        raise ValueError("Invalid VideoCrypt token or User ID format.")
    app_id = "655" if slug == "studylab" else "166"
    http = requests.Session()
    http.headers.update({"Accept": "application/json, text/plain, */*",
                         "Content-Type": "application/json",
                         "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
                         "Jwt": access, "Userid": uid, "Devicetype": "4",
                         "Version": "1", "Lang": "1", "Appid": app_id})
    return {"kind": "videocrypt", "http": http, "user_id": uid,
            "token": access, "extra": {"app_id": app_id, "api": _VIDEOCRYPT_API,
                                       "provider_slug": slug}}


def _vc_payload(response: Any, label: str) -> Any:
    data = _json(response, label)
    for _ in range(3):
        if isinstance(data, dict) and isinstance(data.get("data"), (dict, list)):
            data = data["data"]
        else:
            break
    return data


def _vc_rows(data: Any) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    seen: set = set()
    def visit(value: Any, depth: int = 0) -> None:
        if depth > 7 or len(found) >= 5000:
            return
        if isinstance(value, list):
            for child in value: visit(child, depth + 1)
        elif isinstance(value, dict):
            ident = (value.get("id") or value.get("course_id") or value.get("courseid") or
                     value.get("batch_id") or value.get("batchid") or value.get("folder_id"))
            name = (value.get("course_name") or value.get("courseName") or value.get("batch_name") or
                    value.get("batchName") or value.get("title") or value.get("name"))
            if ident is not None and name:
                key = str(ident)
                if key not in seen:
                    seen.add(key); found.append({"id": key, "name": str(name)})
            for child in value.values():
                if isinstance(child, (dict, list)): visit(child, depth + 1)
    visit(data)
    return found


def videocrypt_batches(row: Any) -> List[Dict[str, str]]:
    path = row.extra["api"] + "/course/get_courses"
    errors = []
    attempts = [
        ("GET", {"userid": row.user_id, "user_id": row.user_id, "app_id": row.extra["app_id"]}),
        ("POST", {"userid": row.user_id, "user_id": row.user_id, "app_id": row.extra["app_id"]}),
        ("POST", {"user_id": row.user_id, "appId": row.extra["app_id"]}),
    ]
    for method, payload in attempts:
        try:
            response = (row.http.get(path, params=payload, timeout=30) if method == "GET"
                        else row.http.post(path, json=payload, timeout=30))
            rows = _vc_rows(_vc_payload(response, "VideoCrypt batch catalog"))
            if rows:
                row.extra["catalog"] = rows
                return rows
        except Exception as exc:
            errors.append(str(exc)[:120])
    raise ValueError("VideoCrypt catalog could not be parsed. Check JWT/User ID and app access. " +
                     (errors[-1] if errors else "The response may be encrypted or use another payload schema."))


def _vc_walk(value: Any, items: List[Dict[str, Any]], subject: str = "", topic: str = "",
             seen: Any = None, depth: int = 0) -> None:
    if seen is None: seen = set()
    if depth > 12 or len(items) >= 12000: return
    if isinstance(value, list):
        for child in value: _vc_walk(child, items, subject, topic, seen, depth + 1)
        return
    if not isinstance(value, dict): return
    name = str(value.get("name") or value.get("title") or value.get("lecture_name") or
               value.get("video_name") or value.get("file_name") or topic or "Resource")
    section = str(value.get("subject_name") or value.get("subjectName") or value.get("subject") or subject)
    next_topic = str(value.get("folder_name") or value.get("chapter_name") or value.get("topic_name") or
                     value.get("name") or topic)
    for key, child in value.items():
        if isinstance(child, str) and child.strip().startswith(("https://", "http://")):
            url = child.strip()
            low = (key + " " + url.split("?", 1)[0]).lower()
            kind = "pdf" if ".pdf" in low else "video" if any(x in low for x in
                   (".m3u8", ".mp4", ".mpd", ".mkv", ".webm")) else "other"
            if kind != "other" and url not in seen:
                seen.add(url)
                items.append({"name": name[:240], "url": url, "type": kind,
                              "subject": section, "topic": next_topic})
        elif isinstance(child, (dict, list)):
            _vc_walk(child, items, section, next_topic, seen, depth + 1)


def videocrypt_extract(row: Any, batch_id: str) -> Dict[str, Any]:
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", str(batch_id or "")):
        raise ValueError("Invalid VideoCrypt course ID.")
    base, app_id, course_id = row.extra["api"], row.extra["app_id"], str(batch_id)
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []
    catalog = row.extra.get("catalog") or []
    selected = next((x for x in catalog if x["id"] == course_id), {})
    title = selected.get("name") or ("Study LAB batch " if app_id == "655" else "VideoCrypt batch ") + course_id
    probes = [
        ("/course/get_master_data", {"courseid": course_id, "userid": row.user_id, "app_id": app_id}),
        ("/course/get_master_data", {"course_id": course_id, "user_id": row.user_id, "appId": app_id}),
        ("/content/get_folder_list", {"courseid": course_id, "userid": row.user_id, "app_id": app_id}),
        ("/content/get_folder_list", {"course_id": course_id, "user_id": row.user_id, "appId": app_id}),
    ]
    payloads, errors = [], []
    seen_urls = set()
    for endpoint, body in probes:
        try:
            data = _vc_payload(row.http.post(base + endpoint, json=body, timeout=35),
                               "VideoCrypt " + endpoint.rsplit("/", 1)[-1])
            if data:
                payloads.append(data); _vc_walk(data, items, title, title, seen_urls)
        except Exception as exc:
            errors.append(str(exc)[:100])
    folder_ids = set()
    def collect_folders(value: Any, depth: int = 0) -> None:
        if depth > 10: return
        if isinstance(value, list):
            for x in value: collect_folders(x, depth + 1)
        elif isinstance(value, dict):
            for key, val in value.items():
                if key.lower() in ("folder_id", "folderid") and val is not None:
                    folder_ids.add(str(val))
                elif isinstance(val, (dict, list)): collect_folders(val, depth + 1)
    for payload in payloads: collect_folders(payload)
    for folder_id in list(folder_ids)[:300]:
        try:
            data = _vc_payload(row.http.post(base + "/content/get_folder_list",
                json={"folderid": folder_id, "userid": row.user_id, "app_id": app_id}, timeout=25),
                "VideoCrypt folder")
            _vc_walk(data, items, title, folder_id, seen_urls)
        except Exception as exc: errors.append(str(exc)[:80])
    if not items:
        warnings.append("No direct HLS/MP4/PDF URLs found. Some VideoCrypt responses are AES-encrypted; this adapter does not embed app-private cipher keys. Updated payload schema or provider-authorized cipher configuration may be needed.")
    return {"title": title, "items": items, "warnings": warnings, "count": len(items),
            "video_count": sum(x["type"] == "video" for x in items),
            "pdf_count": sum(x["type"] == "pdf" for x in items)}


# Graphy / Spayee learner portal adapter.
def _provider_walk(value: Any, items: List[Dict[str, Any]], subject: str = "", topic: str = "",
                   seen: Any = None, depth: int = 0) -> None:
    if seen is None: seen = set()
    if depth > 14 or len(items) >= 12000: return
    if isinstance(value, list):
        for child in value: _provider_walk(child, items, subject, topic, seen, depth + 1)
        return
    if not isinstance(value, dict): return
    name = str(value.get("title") or value.get("name") or value.get("lessonName") or
                value.get("fileName") or value.get("contentName") or topic or "Resource")
    section = str(value.get("subjectName") or value.get("subject_name") or subject)
    next_topic = str(value.get("chapterName") or value.get("sectionName") or value.get("folderName") or name)
    for key, child in value.items():
        if isinstance(child, str) and child.strip().startswith(("https://", "http://")):
            clean = child.strip()
            low = (key + " " + urlparse(clean).path).lower()
            kind = "pdf" if ".pdf" in low else "video" if any(x in low for x in
                   (".m3u8", ".mp4", ".mpd", ".webm", ".mov")) else "other"
            if kind != "other" and clean not in seen:
                seen.add(clean)
                items.append({"name": name[:240], "url": clean, "type": kind,
                              "subject": section, "topic": next_topic})
        elif isinstance(child, (dict, list)):
            _provider_walk(child, items, section, next_topic, seen, depth + 1)


def _provider_rows(value: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    def walk(node: Any, depth: int = 0) -> None:
        if depth > 8: return
        if isinstance(node, list):
            rows.extend(x for x in node if isinstance(x, dict))
            for x in node:
                if isinstance(x, (dict, list)): walk(x, depth + 1)
        elif isinstance(node, dict):
            for key in ("courses", "products", "items", "data", "results", "batches", "courseList"):
                child = node.get(key)
                if isinstance(child, list):
                    rows.extend(x for x in child if isinstance(x, dict))
            if not rows:
                for child in node.values():
                    if isinstance(child, (dict, list)): walk(child, depth + 1)
    walk(value)
    unique, seen = [], set()
    for item in rows:
        ident = str(item.get("id") or item.get("_id") or item.get("courseId") or
                    item.get("productId") or item.get("course_id") or "")
        name = str(item.get("name") or item.get("title") or item.get("courseName") or
                   item.get("productName") or "")
        if ident and name and ident not in seen:
            seen.add(ident); unique.append({"id": ident, "name": name, "raw": item})
    return unique


def _graphy_mid_key(token: str) -> tuple[str, str]:
    parts = str(token or "").strip().split("|", 1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else ("", "")


def graphy_login(base_url: str, username: str, password: str, token: str) -> Dict[str, Any]:
    base = _origin(base_url)
    http = requests.Session()
    http.headers.update({"Accept": "application/json, text/plain, */*",
                         "X-Requested-With": "XMLHttpRequest",
                         "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
    mid, api_key = _graphy_mid_key(token)
    access = str(token or "").strip()
    if mid and api_key:
        http.headers.update({"mid": mid, "key": api_key, "X-MID": mid, "X-API-KEY": api_key})
    elif access:
        if access.lower().startswith("cookie:"):
            http.headers["Cookie"] = access.split(":", 1)[1].strip()
        else:
            http.headers["Authorization"] = "Bearer " + access.removeprefix("Bearer ").strip()
    elif username.strip() and password:
        errors = []
        for path in ("/s/authenticate", "/t/api/learner/login"):
            try:
                response = http.post(base + path,
                    json={"email": username.strip(), "username": username.strip(),
                          "phone": username.strip(), "password": password},
                    headers={"Referer": base + "/"}, timeout=25)
                data = _json(response, "Graphy learner login")
                token_value = _token(data)
                if token_value:
                    http.headers["Authorization"] = "Bearer " + token_value
                    break
                if http.cookies: break
                errors.append("login response contained no session token")
            except Exception as exc: errors.append(str(exc)[:100])
        else:
            raise ValueError("Graphy login did not establish a session. Use a tenant learner cookie/JWT or MID|API key. " +
                             (errors[-1] if errors else "Check portal and account."))
    else:
        raise ValueError("Graphy needs portal URL and either learner credentials, session cookie/JWT, or MID|API key.")
    return {"kind": "graphy", "http": http, "token": access,
            "extra": {"base": base, "mid": mid, "api_key": api_key}}


def graphy_batches(row: Any) -> List[Dict[str, str]]:
    base = row.extra["base"]
    attempts = [
        (base + "/s/courses", {}),
        (base + "/t/api/learner/courses", {}),
        (base + "/public/v1/products", {"mid": row.extra.get("mid", ""),
                                         "key": row.extra.get("api_key", "")}),
    ]
    errors = []
    for url, params in attempts:
        try:
            response = row.http.get(url, params={k:v for k,v in params.items() if v}, timeout=30)
            data = _json(response, "Graphy course catalog")
            rows = _provider_rows(data)
            if rows:
                row.extra["catalog"] = rows
                return [{"id": x["id"], "name": x["name"]} for x in rows]
        except Exception as exc: errors.append(str(exc)[:100])
    raise ValueError("Graphy returned no courses. Verify portal URL, learner session or MID|API key. " +
                     (errors[-1] if errors else "Tenant API response was empty."))


def graphy_extract(row: Any, batch_id: str) -> Dict[str, Any]:
    from urllib.parse import quote
    if not str(batch_id).strip() or len(str(batch_id)) > 120: raise ValueError("Invalid Graphy course ID.")
    base = row.extra["base"]
    catalog = row.extra.get("catalog") or []
    selected = next((x for x in catalog if x["id"] == str(batch_id)), {})
    title = selected.get("name") or ("Graphy course " + str(batch_id))
    items, seen, errors = [], set(), []
    for path in (f"/s/courses/{quote(str(batch_id), safe='')}/items",
                 f"/t/api/learner/courses/{quote(str(batch_id), safe='')}/items"):
        try:
            data = _json(row.http.get(base + path, timeout=35), "Graphy course contents")
            _provider_walk(data, items, title, title, seen)
            if items: break
        except Exception as exc: errors.append(str(exc)[:100])
    warnings = [] if items else ["Graphy tenant returned no direct HLS/MP4/PDF URLs. Some tenants require a session cookie or MID|API key and may expose additional nested curriculum endpoints."]
    return {"batch": {"id": str(batch_id), "name": title}, "items": items, "warnings": warnings,
            "count": len(items), "video_count": sum(x["type"] == "video" for x in items),
            "pdf_count": sum(x["type"] == "pdf" for x in items)}


def _token(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("access_token", "accessToken", "token", "authToken", "auth_token", "jwt", "jwtToken"):
            if value.get(key): return str(value[key])
        for child in value.values():
            found = _token(child)
            if found: return found
    elif isinstance(value, list):
        for child in value:
            found = _token(child)
            if found: return found
    return ""


# TrainerCentral portal adapter. Tenant-specific ZAID and CSRF values are derived
# from the supplied portal/session; no private tenant keys are embedded.
def trainercentral_login(base_url: str, username: str, password: str, token: str) -> Dict[str, Any]:
    import re
    from urllib.parse import urlparse
    base = _origin(base_url)
    http = requests.Session()
    http.headers.update({"Accept": "application/json, text/plain, */*",
                         "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                         "X-Requested-With": "XMLHttpRequest", "Referer": base + "/"})
    parsed = urlparse(base)
    match = re.search(r"/accounts/p/([^/]+)", parsed.path)
    zaid = match.group(1) if match else ""
    if token.strip():
        raw = token.strip()
        if raw.lower().startswith("cookie:"): http.headers["Cookie"] = raw.split(":",1)[1].strip()
        else: http.headers["Authorization"] = "Bearer " + raw.removeprefix("Bearer ").strip()
    else:
        if not username.strip() or not password:
            raise ValueError("TrainerCentral needs portal URL and email/password, or an existing session cookie/JWT.")
        # Load portal to establish cookies and obtain CSRF metadata.
        landing = http.get(base + "/", timeout=25)
        html = str(getattr(landing, "text", "") or "")
        if not zaid:
            match = re.search(r"/accounts/p/([A-Za-z0-9_-]+)", html)
            zaid = match.group(1) if match else ""
        csrf = ""
        for pattern in (r'name=["\']_csrf["\'][^>]*value=["\']([^"\']+)',
                        r'csrf(?:Token|Param)?["\']?\s*[:=]\s*["\']([^"\']+)'):
            found = re.search(pattern, html, re.I)
            if found: csrf = found.group(1); break
        if csrf: http.headers["X-ZCSRF-TOKEN"] = "tc_csrf_param=" + csrf
        if not zaid:
            raise ValueError("TrainerCentral ZAID was not found. Supply the portal URL containing /accounts/p/{zaid}, or use a session cookie.")
        lookup_url = base + f"/accounts/p/{zaid}/signin/v2/lookup"
        lookup = _json(http.post(lookup_url, json={"email": username.strip(), "emailAddress": username.strip()},
                                 timeout=25), "TrainerCentral account lookup")
        identity = lookup.get("data") if isinstance(lookup.get("data"), dict) else lookup
        account_id = identity.get("id") or identity.get("userId") or identity.get("user_id") or identity.get("primaryId")
        if not account_id:
            raise ValueError("TrainerCentral account lookup did not return a primary account ID; use a current session cookie.")
        password_url = base + f"/accounts/p/{zaid}/signin/v2/primary/{account_id}/password"
        result = _json(http.post(password_url, json={"password": password}, timeout=25),
                       "TrainerCentral password sign-in")
        auth = _token(result)
        if auth: http.headers["Authorization"] = "Bearer " + auth
        if not http.cookies and not auth:
            raise ValueError("TrainerCentral did not establish a learner session. A tenant-specific CSRF or auth exchange may be required.")
    return {"kind": "trainercentral", "http": http, "token": token,
            "extra": {"base": base, "zaid": zaid}}


def trainercentral_batches(row: Any) -> List[Dict[str, str]]:
    base = row.extra["base"]
    errors = []
    for path in ("/showtime/api/v4/viewer/courses.json", "/showtime/api/v4/viewer/courses.json?type=enrolled"):
        try:
            response = row.http.get(base + path, timeout=30)
            data = _json(response, "TrainerCentral courses")
            rows = _provider_rows(data)
            if rows:
                row.extra["catalog"] = rows
                return [{"id": x["id"], "name": x["name"]} for x in rows]
        except Exception as exc: errors.append(str(exc)[:100])
    raise ValueError("TrainerCentral returned no enrolled courses. Check portal/session/CSRF. " +
                     (errors[-1] if errors else "Empty course catalog."))


def trainercentral_extract(row: Any, batch_id: str) -> Dict[str, Any]:
    from urllib.parse import quote
    base = row.extra["base"]
    catalog = row.extra.get("catalog") or []
    selected = next((x for x in catalog if x["id"] == str(batch_id)), {})
    title = selected.get("name") or ("TrainerCentral course " + str(batch_id))
    items, seen = [], set()
    errors = []
    for payload in ({"courseId": batch_id}, {"course_id": batch_id}, {"id": batch_id}):
        try:
            data = _json(row.http.post(base + "/showtime/api/v4/viewer/attendcourse.json",
                                       json=payload, timeout=35), "TrainerCentral course lessons")
            _provider_walk(data, items, title, title, seen)
            if items: break
        except Exception as exc: errors.append(str(exc)[:100])
    # Some lessons return a video identifier rather than a CDN URL. Ask the
    # tenant's documented CDN resolver where the lesson metadata contains one.
    if not items:
        warnings = ["TrainerCentral returned lesson metadata without direct media URLs. CDN generation may require tenant-specific request fields."]
    else: warnings = []
    return {"batch": {"id": str(batch_id), "name": title}, "items": items, "warnings": warnings,
            "count": len(items), "video_count": sum(x["type"] == "video" for x in items),
            "pdf_count": sum(x["type"] == "pdf" for x in items)}


# Utkarsh web session. Encryption material is deliberately supplied by the
# operator through environment variables; the reference bundle's private key
# is not copied into this project.
def _utkarsh_cipher_material() -> tuple[bytes, bytes]:
    import base64, os
    key_raw = os.environ.get("UTK_AES_KEY", "").strip()
    iv_raw = os.environ.get("UTK_AES_IV", "").strip()
    if not key_raw or not iv_raw:
        raise ValueError("Utkarsh encrypted course API needs UTK_AES_KEY and UTK_AES_IV configured on the server. No private cipher key is embedded.")
    def decode(value: str) -> bytes:
        for fn in (bytes.fromhex, lambda x: base64.b64decode(x + "=" * (-len(x) % 4))):
            try: return fn(value)
            except Exception: pass
        return value.encode()
    key, iv = decode(key_raw), decode(iv_raw)
    if len(key) not in (16, 24, 32) or len(iv) != 16:
        raise ValueError("UTK_AES_KEY must decode to 16/24/32 bytes and UTK_AES_IV to exactly 16 bytes.")
    return key, iv


def utkarsh_login(base_url: str, username: str, password: str) -> Dict[str, Any]:
    import re
    base = _origin(base_url)
    if not username.strip() or not password:
        raise ValueError("Utkarsh needs registered mobile/email and password.")
    http = requests.Session()
    http.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                         "X-Requested-With": "XMLHttpRequest", "Referer": base + "/",
                         "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
    page = http.get(base + "/", timeout=25)
    html = str(getattr(page, "text", "") or "")
    match = re.search(r'name=["\'](?:__RequestVerificationToken|csrf_token|_token)["\'][^>]*value=["\']([^"\']+)', html, re.I)
    csrf = match.group(1) if match else ""
    payload = {"username": username.strip(), "email": username.strip(), "mobile": username.strip(),
               "password": password}
    if csrf: payload["__RequestVerificationToken"] = csrf
    response = http.post(base + "/web/Auth/login", data=payload, timeout=30)
    # Login may return JSON or redirect into a cookie-authenticated account.
    if response.status_code >= 400:
        raise ValueError(f"Utkarsh login failed (HTTP {response.status_code}).")
    try:
        data = response.json()
        if data.get("success") is False or data.get("status") is False:
            raise ValueError(str(data.get("message") or data.get("msg") or "Utkarsh rejected login")[:180])
        auth = _token(data)
        if auth: http.headers["Authorization"] = "Bearer " + auth
    except ValueError: raise
    except Exception: pass
    if not http.cookies and not http.headers.get("Authorization"):
        raise ValueError("Utkarsh did not establish a session cookie/token. Verify the tenant login form fields.")
    return {"kind": "utkarsh", "http": http, "token": "",
            "extra": {"base": base, "csrf": csrf}}


def _utkarsh_decrypt(value: Any) -> Any:
    import base64, json
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad
    key, iv = _utkarsh_cipher_material()
    raw = value
    if isinstance(value, dict):
        for name in ("data", "response", "result", "payload"):
            if name in value:
                raw = value[name]; break
    if isinstance(raw, (dict, list)): return raw
    text = str(raw or "").strip()
    for candidate in (text, text.removeprefix("base64:")):
        try:
            blob = base64.b64decode(candidate + "=" * (-len(candidate) % 4))
            if blob and len(blob) % 16 == 0:
                plain = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(blob), 16).decode("utf-8")
                return json.loads(plain)
        except Exception: pass
    try: return json.loads(text)
    except Exception: raise ValueError("Utkarsh course response could not be decrypted. Check UTK_AES_KEY/UTK_AES_IV and tenant response format.")


def utkarsh_batches(row: Any) -> List[Dict[str, str]]:
    response = row.http.post(row.extra["base"] + "/web/Profile/my_course",
                             data={"page": "1", "limit": "100", "__RequestVerificationToken": row.extra.get("csrf", "")},
                             timeout=35)
    payload = _utkarsh_decrypt(_json(response, "Utkarsh course catalog"))
    rows = _provider_rows(payload)
    if not rows: raise ValueError("Utkarsh decrypted response contained no course records.")
    row.extra["catalog"] = rows
    return [{"id": x["id"], "name": x["name"]} for x in rows]


def utkarsh_extract(row: Any, batch_id: str) -> Dict[str, Any]:
    catalog = row.extra.get("catalog") or []
    selected = next((x for x in catalog if x["id"] == str(batch_id)), {})
    payload = selected.get("raw", selected)
    title = selected.get("name") or ("Utkarsh course " + str(batch_id))
    items, seen = [], set()
    _provider_walk(payload, items, title, title, seen)
    warnings = [] if items else ["Course record did not contain direct media URLs. The encrypted course-detail/lesson endpoint may vary by Utkarsh tenant."]
    return {"batch": {"id": str(batch_id), "name": title}, "items": items, "warnings": warnings,
            "count": len(items), "video_count": sum(x["type"] == "video" for x in items),
            "pdf_count": sum(x["type"] == "pdf" for x in items)}
