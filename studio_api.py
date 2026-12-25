from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
import studio_adapters
import studio_provider_adapters
import telegram_publisher

ROOT = Path(__file__).resolve().parent
STUDIO_DIR = ROOT / "studio"
STORE = Path(os.environ.get("PROVIDER_STORE", str(ROOT / "data" / "providers.json")))
ADMIN_TOKEN = os.environ.get("STUDIO_ADMIN_TOKEN", "").strip()
MG_KEY = b"638udh3829162018"

app = FastAPI(title="Bookpdf Studio API", docs_url=None, redoc_url=None)

# Provider extraction jobs run after the start request returns. Results remain
# process-local, like provider sessions; credentials/tokens are never persisted.
_PROVIDER_JOBS: dict[str, dict[str, Any]] = {}
_PROVIDER_JOBS_LOCK = threading.Lock()
_PROVIDER_JOB_TTL = 60 * 60

def _run_provider_job(job_id: str, slug: str, session_id: str, batch_id: str) -> None:
    with _PROVIDER_JOBS_LOCK:
        job = _PROVIDER_JOBS.get(job_id)
        if not job:
            return
        job.update({"state": "running", "stage": "extracting"})
    try:
        result = studio_provider_adapters.extract(session_id, batch_id)
        with _PROVIDER_JOBS_LOCK:
            job = _PROVIDER_JOBS.get(job_id)
            if job is not None:
                job.update({"state": "completed", "stage": "complete", "result": result,
                            "finished_at": __import__("time").time()})
    except Exception as exc:
        logging.exception("Provider background extraction failed for slug=%s batch_id=%s", slug, batch_id)
        with _PROVIDER_JOBS_LOCK:
            job = _PROVIDER_JOBS.get(job_id)
            if job is not None:
                job.update({"state": "failed", "stage": "failed",
                            "error": str(exc)[:300], "finished_at": __import__("time").time()})
app.mount("/studio", StaticFiles(directory=str(STUDIO_DIR), html=True), name="studio")


class MGLoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=1, max_length=256)


class MGSessionIn(BaseModel):
    session_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")


class MGExtractIn(MGSessionIn):
    batch_id: str = Field(min_length=1, max_length=100)


class TelegramChannelIn(BaseModel):
    channel: str = Field(min_length=2, max_length=128)


class TelegramPublishIn(TelegramChannelIn):
    batch_name: str = Field(default="Bookpdf Batch", max_length=160)
    items: list[dict[str, Any]] = Field(min_length=1, max_length=2000)


class ProviderIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    slug: str = Field(min_length=2, max_length=48, pattern=r"^[a-z0-9][a-z0-9-]*$")
    adapter: str = Field(pattern=r"^(appx|classplus|classx|custom_rest|manual|moodle|kgs|selectionway|videocrypt)$")
    base_url: str = Field(default="", max_length=300)
    login_path: str = Field(default="", max_length=200)
    batches_path: str = Field(default="", max_length=200)
    contents_path: str = Field(default="", max_length=200)
    auth_mode: str = Field(default="none", pattern=r"^(none|bearer|header|login_token)$")
    resource_types: list[str] = Field(default_factory=lambda: ["video", "pdf"])
    notes: str = Field(default="", max_length=500)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not re.match(r"^https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?$", value):
            raise ValueError("Base URL must be an HTTPS origin, without a path.")
        return value

    @field_validator("resource_types")
    @classmethod
    def validate_resource_types(cls, value: list[str]) -> list[str]:
        allowed = {"video", "pdf", "other"}
        if not value or any(v not in allowed for v in value):
            raise ValueError("Choose video, pdf and/or other resource types.")
        return list(dict.fromkeys(value))


def _read() -> list[dict[str, Any]]:
    if not STORE.exists():
        seed = STUDIO_DIR / "providers.json"
        if not seed.exists():
            return []
        try:
            data = json.loads(seed.read_text("utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            raise HTTPException(500, "Seed provider registry could not be read.")
    try:
        data = json.loads(STORE.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        raise HTTPException(500, "Provider registry could not be read.")


def _write(rows: list[dict[str, Any]]) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="providers-", suffix=".json", dir=str(STORE.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, STORE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _admin(authorization: Optional[str]) -> None:
    if not ADMIN_TOKEN:
        raise HTTPException(503, "Studio admin is disabled. Set STUDIO_ADMIN_TOKEN on the server.")
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not supplied or not secrets.compare_digest(supplied, ADMIN_TOKEN):
        raise HTTPException(401, "Admin authorization required.")


@app.get("/")
def home():
    return RedirectResponse("/studio/")


@app.get("/api/health")
def health():
    return {"ok": True, "service": "bookpdf-studio", "admin_configured": bool(ADMIN_TOKEN)}


@app.get("/api/providers")
def list_providers():
    return {"providers": _read()}


@app.post("/api/providers", status_code=201)
def add_provider(payload: ProviderIn, authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    rows = _read()
    if any(p.get("slug") == payload.slug for p in rows):
        raise HTTPException(409, "An institute with this slug already exists.")
    row = payload.model_dump()
    row.update({"status": "configuration_only", "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()})
    rows.append(row)
    _write(rows)
    return {"provider": row, "message": "Institute saved. A provider-specific adapter is still required before extraction can run."}


@app.delete("/api/providers/{slug}")
def remove_provider(slug: str, authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    rows = _read()
    updated = [p for p in rows if p.get("slug") != slug]
    if len(updated) == len(rows):
        raise HTTPException(404, "Institute not found.")
    _write(updated)
    return {"ok": True, "deleted": slug}


@app.post("/api/adapters/mgconcept/login")
def mgconcept_login(payload: MGLoginIn):
    try:
        return studio_adapters.login(payload.email, payload.password)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:240])


@app.post("/api/adapters/mgconcept/batches")
def mgconcept_batches(payload: MGSessionIn):
    try:
        return {"batches": studio_adapters.batches(payload.session_id)}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:240])


@app.post("/api/adapters/mgconcept/extract")
def mgconcept_extract(payload: MGExtractIn):
    try:
        return studio_adapters.extract(payload.session_id, payload.batch_id)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:240])


@app.post("/api/adapters/mgconcept/logout")
def mgconcept_logout(payload: MGSessionIn):
    return {"ok": studio_adapters.logout(payload.session_id)}


@app.post("/api/telegram/check")
def telegram_check(payload: TelegramChannelIn, authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    try:
        return telegram_publisher.check_channel(payload.channel)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.post("/api/telegram/publish")
def telegram_publish(payload: TelegramPublishIn, authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    try:
        return telegram_publisher.start_job(payload.channel, payload.batch_name, payload.items)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.get("/api/telegram/jobs/{job_id}")
def telegram_job_status(job_id: str, authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    try:
        return telegram_publisher.job_status(job_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/telegram/jobs/{job_id}/pause")
def telegram_job_pause(job_id: str, payload: dict[str, bool], authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    try:
        return telegram_publisher.pause_job(job_id, bool(payload.get("paused", True)))
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/telegram/jobs/{job_id}/cancel")
def telegram_job_cancel(job_id: str, authorization: Optional[str] = Header(default=None)):
    _admin(authorization)
    try:
        return telegram_publisher.cancel_job(job_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc))


class ProviderLoginIn(BaseModel):
    username: str = Field(default="", max_length=180)
    password: str = Field(default="", max_length=256)
    token: str = Field(default="", max_length=4096)
    base_url: str = Field(default="", max_length=300)
    user_id: str = Field(default="", max_length=120)


class ProviderSessionIn(BaseModel):
    session_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")


class ProviderExtractIn(ProviderSessionIn):
    batch_id: str = Field(min_length=1, max_length=120)


class ProviderMediaRefreshIn(ProviderSessionIn):
    batch_id: str = Field(min_length=1, max_length=120)
    source_item_id: str = Field(min_length=1, max_length=120)
    source_parent_id: str = Field(default="-1", max_length=120)
    source_page_start: int = Field(default=0, ge=0, le=20000)
    source_kind: str = Field(min_length=1, max_length=24)
    media_type: str = Field(pattern=r"^(pdf|video)$")


@app.post("/api/adapters/{slug}/login")
def provider_login(slug: str, payload: ProviderLoginIn):
    if slug == "mgconcept":
        raise HTTPException(400, "Use the MGConcept login panel.")
    try:
        config = next((row for row in _read() if row.get("slug") == slug), None)
        if (((slug == "appx-universal") or ((config or {}).get("adapter") == "appx") or slug in ("moodle", "graphy", "trainercentral", "utkarsh")) and payload.base_url): config = {**(config or {}), "base_url": payload.base_url}
        return studio_provider_adapters.login(slug, payload.username, payload.password, payload.token, config, payload.user_id)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.post("/api/adapters/{slug}/batches")
def provider_batches(slug: str, payload: ProviderSessionIn):
    try:
        row = studio_provider_adapters._get(payload.session_id)
        if row.slug != slug:
            raise ValueError("Session does not belong to this provider.")
        return {"batches": studio_provider_adapters.batches(payload.session_id)}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.post("/api/adapters/{slug}/extract/start", status_code=202)
def provider_extract_start(slug: str, payload: ProviderExtractIn, background_tasks: BackgroundTasks):
    try:
        row = studio_provider_adapters._get(payload.session_id)
        if row.slug != slug:
            raise ValueError("Session does not belong to this provider.")
        job_id = uuid.uuid4().hex
        with _PROVIDER_JOBS_LOCK:
            # Prune old completed jobs without disturbing active work.
            now = __import__("time").time()
            for key, value in list(_PROVIDER_JOBS.items()):
                if value.get("finished_at", now) < now - _PROVIDER_JOB_TTL:
                    _PROVIDER_JOBS.pop(key, None)
            _PROVIDER_JOBS[job_id] = {"job_id": job_id, "slug": slug,
                "session_id": payload.session_id, "batch_id": payload.batch_id,
                "state": "queued", "stage": "queued", "created_at": now}
        background_tasks.add_task(_run_provider_job, job_id, slug, payload.session_id, payload.batch_id)
        return {"job_id": job_id, "state": "queued", "poll_after_ms": 2000}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])

@app.get("/api/adapters/{slug}/extract/jobs/{job_id}")
def provider_extract_job(slug: str, job_id: str, session_id: str):
    try:
        row = studio_provider_adapters._get(session_id)
        if row.slug != slug:
            raise ValueError("Session does not belong to this provider.")
        with _PROVIDER_JOBS_LOCK:
            job = _PROVIDER_JOBS.get(job_id)
            if not job or job.get("slug") != slug or job.get("session_id") != session_id:
                raise HTTPException(404, "Extraction job not found or expired.")
            return {k: v for k, v in job.items()
                    if k not in ("session_id", "slug", "created_at", "finished_at")}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])

@app.post("/api/adapters/{slug}/extract")
def provider_extract(slug: str, payload: ProviderExtractIn):
    # Backward-compatible synchronous endpoint for existing clients.
    try:
        row = studio_provider_adapters._get(payload.session_id)
        if row.slug != slug:
            raise ValueError("Session does not belong to this provider.")
        return studio_provider_adapters.extract(payload.session_id, payload.batch_id)
    except Exception as exc:
        logging.exception("Provider extraction failed for slug=%s batch_id=%s", slug, payload.batch_id)
        raise HTTPException(400, str(exc)[:300])


@app.post("/api/adapters/{slug}/refresh-media")
def provider_refresh_media(slug: str, payload: ProviderMediaRefreshIn):
    try:
        row = studio_provider_adapters._get(payload.session_id)
        if row.slug != slug or slug != "yodha":
            raise ValueError("This refresh endpoint is available only for Yodha.")
        return studio_provider_adapters.refresh_yodha_media(
            payload.session_id, payload.batch_id, payload.source_item_id,
            payload.source_parent_id, payload.source_page_start,
            payload.source_kind, payload.media_type,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)[:240])


@app.post("/api/adapters/{slug}/logout")
def provider_logout(slug: str, payload: ProviderSessionIn):
    try:
        row = studio_provider_adapters._get(payload.session_id)
        if row.slug != slug:
            raise ValueError("Session does not belong to this provider.")
        return {"ok": studio_provider_adapters.logout(payload.session_id)}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.post("/api/decode/mgconcept")
def decode_mgconcept(payload: dict[str, str]):
    value = (payload.get("payload") or "").strip()
    try:
        encrypted, encoded_iv = value.rsplit(":", 1)
        ciphertext = base64.b64decode(encrypted, validate=True)
        iv = base64.b64decode(encoded_iv, validate=True)
        if len(iv) != AES.block_size or not ciphertext or len(ciphertext) % AES.block_size:
            raise ValueError("Invalid ciphertext or IV.")
        cipher = AES.new(MG_KEY, AES.MODE_CBC, iv)
        decoded = unpad(cipher.decrypt(ciphertext), AES.block_size).decode("utf-8")
        return {"decoded": decoded}
    except Exception:
        raise HTTPException(400, "Payload invalid hai ya MGConcept format se match nahi karta.")


# HLS diagnostics are deliberately restricted to known course CDNs. This is not
# a general-purpose URL fetch/proxy endpoint.
class HLSProbeIn(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=6)

_HLS_HOSTS = {
    "appx-transcoded-videos-mcdn.akamai.net.in",
    "transcoded-videos.classx.co.in",
    "transcoded-recordings.classx.co.in",
    "transcoded-videos-v2.classx.co.in",
    "transcoded-videos-legacy.classx.co.in",
    "appx-recordings-mcdn.akamai.net.in",
    "liveclasses-so.classx.co.in",
    "vidyagram-recorded.b-cdn.net",
}

def _hls_fetch(url: str) -> tuple[int, str, bytes]:
    import requests
    from urllib.parse import urlparse
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in _HLS_HOSTS or parsed.port not in (None, 443):
        raise ValueError("Only approved HTTPS course CDN URLs are allowed.")
    if parsed.username or parsed.password:
        raise ValueError("Credentials in URLs are not allowed.")
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0 Bookpdf-HLS-Diagnostic", "Accept": "*/*"},
                            timeout=(5, 10), stream=True, allow_redirects=False)
    try:
        body = bytearray()
        for chunk in response.iter_content(8192):
            body.extend(chunk)
            if len(body) > 65536:
                break
        return response.status_code, response.headers.get("Content-Type", ""), bytes(body[:65536])
    finally:
        response.close()

@app.post("/api/diagnostics/hls")
def diagnose_hls(payload: HLSProbeIn):
    from urllib.parse import urlparse, urljoin
    results = []
    for raw in payload.urls:
        try:
            parsed = _validate_hls_proxy_url(raw)
            status, ctype, body = _hls_fetch(raw)
            text_body = body.decode("utf-8", "replace")
            is_playlist = text_body.lstrip("\ufeff \r\n").startswith("#EXTM3U")
            row = {"url": parsed.scheme + "://" + parsed.netloc + parsed.path, "http_status": status,
                   "content_type": ctype, "playlist": is_playlist, "bytes_sampled": len(body)}
            if status == 200 and is_playlist:
                refs = [line.strip() for line in text_body.splitlines()
                        if line.strip() and not line.lstrip().startswith("#")]
                if refs:
                    child_url = _hls_child_url(raw, refs[0])
                    cp = urlparse(child_url)
                    if cp.hostname not in _HLS_HOSTS or cp.scheme != "https":
                        row["child"] = "blocked: playlist references a non-approved host"
                    else:
                        cs, ct, cb = _hls_fetch(child_url)
                        child_text = cb.decode("utf-8", "replace")
                        child_playlist = child_text.lstrip("\ufeff \r\n").startswith("#EXTM3U")
                        row["child"] = {"http_status": cs, "content_type": ct, "playlist": child_playlist}
                        if cs == 200 and child_playlist:
                            segs = [line.strip() for line in child_text.splitlines()
                                    if line.strip() and not line.lstrip().startswith("#")]
                            if segs:
                                seg_url = _hls_child_url(child_url, segs[0])
                                sp = urlparse(seg_url)
                                if sp.hostname not in _HLS_HOSTS or sp.scheme != "https":
                                    row["first_segment"] = "blocked: segment references a non-approved host"
                                else:
                                    ss, st, sb = _hls_fetch(seg_url)
                                    row["first_segment"] = {"http_status": ss, "content_type": st,
                                                            "bytes_sampled": len(sb)}
                        elif cs == 200 and cb and (
                                "video/" in ct.lower() or
                                "octet-stream" in ct.lower() or
                                "mp2t" in ct.lower()):
                            # Some master/media playlists reference TS segments directly.
                            # Do not misclassify a valid segment as a malformed child playlist.
                            row["first_segment"] = {"http_status": cs, "content_type": ct,
                                                    "bytes_sampled": len(cb)}
            elif status == 200:
                row["body_preview"] = text_body[:160].replace("\n", " ")
            results.append(row)
        except Exception as exc:
            results.append({"url": raw.split("?")[0], "error": str(exc)[:200]})
    return {"results": results, "note": "A sampled playlist/segment check; signed query values are not returned."}


class HLSProxyIn(BaseModel):
    url: str = Field(min_length=20, max_length=8192)


def _validate_hls_proxy_url(raw: str):
    from urllib.parse import urlparse
    parsed = urlparse(str(raw or ""))
    allowed_prefix = {
        "liveclasses-so.classx.co.in": "/live/",
        "appx-recordings-mcdn.akamai.net.in": "/drm/",
        # Vidyagram's recorded-course CDN stores authorized HLS assets under
        # numeric course IDs (for example /781/<asset-id>/hls/master.m3u8).
        "vidyagram-recorded.b-cdn.net": "/",
    }.get(parsed.hostname, "/videos/")
    path_parts = [part for part in parsed.path.split("/") if part]
    safe_path = (parsed.path.startswith(allowed_prefix) and
                 not any(part in (".", "..") for part in path_parts))
    if (parsed.scheme != "https" or parsed.hostname not in _HLS_HOSTS or
            parsed.port not in (None, 443) or parsed.username or parsed.password or
            parsed.fragment or not safe_path):
        raise ValueError("Only approved HTTPS course-media playlist and segment URLs are allowed.")
    return parsed


@app.get("/watch")
def watch_page(url: str):
    """Serve a shareable HLS.js player page for an authorized, allowlisted CDN URL."""
    try:
        parsed = _validate_hls_proxy_url(url)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not parsed.path.lower().endswith(".m3u8"):
        raise HTTPException(400, "The browser player accepts HLS .m3u8 URLs only.")
    page = STUDIO_DIR / "watch.html"
    if not page.is_file():
        raise HTTPException(503, "Browser player page is not installed.")
    return FileResponse(str(page), media_type="text/html",
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

def _hls_child_url(base_url: str, target: str) -> str:

    """Resolve HLS children and retain same-host signed/session query parameters."""
    from urllib.parse import urljoin, urlparse
    absolute = urljoin(base_url, target.strip())
    base = urlparse(base_url)
    child = urlparse(absolute)
    if base.hostname == child.hostname:
        base_parts = [part for part in base.query.split("&") if part]
        child_parts = [part for part in child.query.split("&") if part]
        child_keys = {part.partition("=")[0] for part in child_parts}
        inherited = [part for part in base_parts
                     if part.partition("=")[0] not in child_keys]
        if inherited:
            absolute += ("&" if child.query else "?") + "&".join(inherited)
    return absolute


@app.get("/api/proxy/hls")
def proxy_hls(url: str, range_header: Optional[str] = Header(default=None, alias="Range")):
    """Same-origin, allowlisted HLS proxy for CDNs that omit browser CORS headers."""
    import requests
    from urllib.parse import quote, urljoin, urlparse
    try:
        parsed = _validate_hls_proxy_url(url)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    request_headers = {
        "User-Agent": "Mozilla/5.0 Bookpdf-HLS-Proxy",
        "Accept": "*/*",
    }
    if range_header:
        request_headers["Range"] = range_header
    try:
        upstream = requests.get(url, headers=request_headers, timeout=(5, 30),
                                stream=True, allow_redirects=False)
    except requests.RequestException:
        raise HTTPException(502, "Course CDN could not be reached.")

    content_type = upstream.headers.get("Content-Type", "application/octet-stream")
    is_playlist = parsed.path.lower().endswith(".m3u8") or "mpegurl" in content_type.lower()
    if upstream.status_code < 200 or upstream.status_code >= 300:
        status = upstream.status_code
        upstream.close()
        return Response(status_code=status, content="Course CDN returned an error.")

    if is_playlist:
        try:
            body = bytearray()
            for chunk in upstream.iter_content(16384):
                if chunk:
                    body.extend(chunk)
                    if len(body) > 1024 * 1024:
                        raise HTTPException(502, "HLS playlist exceeds the 1 MiB safety limit.")
            upstream.close()
            playlist = bytes(body).decode("utf-8-sig", "replace")
            if not playlist.lstrip().startswith("#EXTM3U"):
                return Response(status_code=502, content="CDN response is not a valid HLS playlist.")

            def proxied(target: str) -> str:
                absolute = _hls_child_url(url, target)
                _validate_hls_proxy_url(absolute)
                return "/api/proxy/hls?url=" + quote(absolute, safe="")

            rewritten = []
            for line in playlist.splitlines():
                stripped = line.strip()
                if not stripped:
                    rewritten.append(line)
                elif stripped.startswith("#"):
                    rewritten.append(re.sub(
                        r'URI="([^"]+)"',
                        lambda match: 'URI="' + proxied(match.group(1)) + '"',
                        line,
                    ))
                else:
                    rewritten.append(proxied(stripped))
            headers = {"Cache-Control": "no-store"}
            return Response("\n".join(rewritten) + "\n",
                            media_type="application/vnd.apple.mpegurl",
                            headers=headers)
        except HTTPException:
            upstream.close()
            raise
        except Exception:
            upstream.close()
            raise HTTPException(502, "Could not safely rewrite the HLS playlist.")

    response_headers = {"Cache-Control": "no-store"}
    for header in ("Content-Length", "Content-Range", "Accept-Ranges"):
        value = upstream.headers.get(header)
        if value:
            response_headers[header] = value

    def stream_body():
        try:
            for chunk in upstream.iter_content(64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return StreamingResponse(stream_body(), status_code=upstream.status_code,
                             media_type=content_type, headers=response_headers)

class MediaProbeIn(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=12)


@app.post("/api/diagnostics/media")
def diagnose_media(payload: MediaProbeIn):
    """Probe direct media URLs with a tiny byte range; never download the full video."""
    import requests
    from urllib.parse import urlparse
    allowed_hosts = _HLS_HOSTS | {
        "appxcontent-mcdn.akamai.net.in",
        "appxcontent.kaxa.in", "appx-content-v2.classx.co.in",
        "static-db.appx.co.in", "static-db-v2.appx.co.in",
        "static-db-v3.appx.co.in",
    }
    results = []
    for raw in payload.urls:
        try:
            parsed = urlparse(raw)
            if (parsed.scheme != "https" or parsed.hostname not in allowed_hosts or
                    parsed.port not in (None, 443) or parsed.username or parsed.password or
                    parsed.fragment):
                raise ValueError("URL host is not on the approved course CDN allowlist.")
            path = parsed.path.lower()
            if not path.endswith((".mp4", ".m4v", ".mov", ".webm", ".m3u8")) and "/videos/" not in path and "/uploadvideo" not in path:
                raise ValueError("URL path is not a recognized course-media resource.")
            response = requests.get(
                raw,
                headers={"User-Agent": "Mozilla/5.0 Bookpdf-Media-Diagnostic",
                         "Accept": "*/*", "Range": "bytes=0-1"},
                timeout=(5, 12), stream=True, allow_redirects=False,
            )
            try:
                results.append({
                    "url": parsed.scheme + "://" + parsed.netloc + parsed.path,
                    "http_status": response.status_code,
                    "content_type": response.headers.get("Content-Type", ""),
                    "content_range": response.headers.get("Content-Range", ""),
                    "accept_ranges": response.headers.get("Accept-Ranges", ""),
                    "range_probe": response.status_code in (200, 206),
                    "note": ("CDN accepted byte-range probe; full playback is not guaranteed."
                             if response.status_code in (200, 206) else
                             "CDN rejected or could not serve this media URL."),
                })
            finally:
                response.close()
        except Exception as exc:
            results.append({"url": raw.split("?")[0], "error": str(exc)[:180]})
    return {"results": results}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("studio_api:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), reload=False)