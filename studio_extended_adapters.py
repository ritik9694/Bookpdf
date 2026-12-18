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
