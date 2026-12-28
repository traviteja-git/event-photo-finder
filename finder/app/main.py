"""The only service guests can reach."""

import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path

import httpx
from fastapi import Cookie, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from zipstream import ZipStream

from . import faces

IMMICH = os.getenv("IMMICH_URL", "http://immich-server:2283")
STATE = Path(os.getenv("STATE_FILE", "/state/config.json"))
GALLERY = os.getenv("GALLERY_NAME", "Our Wedding")
PASSCODE = os.getenv("GUEST_PASSCODE", "")
ALBUMS = [a.strip() for a in os.getenv("SHARED_ALBUMS", "").split(",") if a.strip()]
THRESHOLD = float(os.getenv("MATCH_THRESHOLD", "0.5"))
STATIC = Path(__file__).parent / "static"
SESSION_SECONDS = 12 * 3600
MAX_SELFIE = 15 * 1024 * 1024

if len(PASSCODE) < 8:
    raise SystemExit("GUEST_PASSCODE must be at least 8 characters")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
sessions: dict[str, dict] = {}
attempts: dict[str, deque] = defaultdict(deque)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    res = await call_next(request)
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["X-Robots-Tag"] = "noindex, nofollow"
    res.headers["Referrer-Policy"] = "no-referrer"
    res.headers["Cache-Control"] = "private, no-store"
    return res


def throttle(request: Request, bucket: str, limit: int, window: int = 600) -> None:
    ip = request.headers.get("cf-connecting-ip") or request.client.host
    q, now = attempts[f"{bucket}:{ip}"], time.time()
    while q and q[0] < now - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many tries. Please wait a few minutes.")
    q.append(now)


def session(sid: str | None) -> dict:
    found = sessions.get(sid or "")
    if not found or found["expires"] < time.time():
        sessions.pop(sid or "", None)
        raise HTTPException(401, "Please enter the passcode again.")
    return found


def allowed(sid: str | None, asset_id: str) -> dict:
    """A guest can only fetch files that their own selfie matched."""
    asset = session(sid)["assets"].get(asset_id)
    if not asset:
        raise HTTPException(404, "Not found")
    return asset


def api_key() -> str:
    return json.loads(STATE.read_text())["apiKey"]


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/info")
def info():
    return {"gallery": GALLERY}


@app.post("/api/enter")
def enter(request: Request, response: Response, passcode: str = Form()):
    throttle(request, "passcode", 10)
    if not hmac.compare_digest(passcode.strip().encode(), PASSCODE.encode()):
        raise HTTPException(403, "That passcode is not right.")
    now = time.time()
    for old in [k for k, v in sessions.items() if v["expires"] < now]:
        del sessions[old]
    sid = secrets.token_urlsafe(32)
    sessions[sid] = {"expires": now + SESSION_SECONDS, "assets": {}}
    https = request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie("sid", sid, max_age=SESSION_SECONDS, httponly=True, samesite="strict", secure=https)
    return {"ok": True}


@app.post("/api/match")
def match(request: Request, selfie: UploadFile = File(), sid: str | None = Cookie(None)):
    current = session(sid)
    throttle(request, "selfie", 8)
    image = selfie.file.read(MAX_SELFIE + 1)
    if len(image) > MAX_SELFIE:
        raise HTTPException(413, "That picture is too large.")
    try:
        found = faces.find_assets(faces.embed(image), THRESHOLD, ALBUMS)
    except faces.SelfieError as err:
        raise HTTPException(422, str(err))
    current["assets"] = {a["id"]: a for a in found}
    return {"assets": found}


def proxy(path: str, request: Request, filename: str | None = None) -> StreamingResponse:
    """Stream one file from Immich, passing Range through so videos can seek."""
    headers = {"x-api-key": api_key()}
    if "range" in request.headers:
        headers["range"] = request.headers["range"]
    client = httpx.Client(base_url=IMMICH, timeout=None)
    upstream = client.send(client.build_request("GET", path, headers=headers), stream=True)
    if upstream.status_code >= 400:
        upstream.close()
        client.close()
        raise HTTPException(502, "Could not read that file. Is the drive connected?")

    def body():
        try:
            yield from upstream.iter_raw()
        finally:
            upstream.close()
            client.close()

    keep = ("content-type", "content-length", "content-range", "accept-ranges")
    out = {k: v for k, v in upstream.headers.items() if k.lower() in keep}
    if filename:
        safe = "".join(c for c in filename if c.isascii() and (c.isalnum() or c in " ._-()")) or "file"
        out["content-disposition"] = f'attachment; filename="{safe}"'
    return StreamingResponse(body(), status_code=upstream.status_code, headers=out)


@app.get("/media/{asset_id}/thumb")
def thumb(asset_id: str, request: Request, sid: str | None = Cookie(None)):
    allowed(sid, asset_id)
    return proxy(f"/api/assets/{asset_id}/thumbnail?size=thumbnail", request)


@app.get("/media/{asset_id}/preview")
def preview(asset_id: str, request: Request, sid: str | None = Cookie(None)):
    allowed(sid, asset_id)
    return proxy(f"/api/assets/{asset_id}/thumbnail?size=preview", request)


@app.get("/media/{asset_id}/download")
def download(asset_id: str, request: Request, sid: str | None = Cookie(None)):
    asset = allowed(sid, asset_id)
    return proxy(f"/api/assets/{asset_id}/original", request, asset["name"])


def original_chunks(asset_id: str, key: str):
    url = f"{IMMICH}/api/assets/{asset_id}/original"
    with httpx.stream("GET", url, headers={"x-api-key": key}, timeout=None) as res:
        res.raise_for_status()
        yield from res.iter_bytes(1 << 20)


@app.get("/download-photos.zip")
def download_all(sid: str | None = Cookie(None)):
    photos = [a for a in session(sid)["assets"].values() if not a["video"]]
    if not photos:
        raise HTTPException(404, "No photos to download")
    archive, key = ZipStream(), api_key()  # stored, not compressed: JPEGs do not shrink
    used: set[str] = set()
    for number, asset in enumerate(photos, 1):
        name = Path(asset["name"]).name
        if name in used:  # cameras reuse names like IMG_0001.JPG
            name = f"{number}_{name}"
        used.add(name)
        archive.add(original_chunks(asset["id"], key), name)
    headers = {"content-disposition": 'attachment; filename="my-photos.zip"'}
    return StreamingResponse(iter(archive), media_type="application/zip", headers=headers)
