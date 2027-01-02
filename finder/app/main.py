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

from . import faces, store

IMMICH = os.getenv("IMMICH_URL", "http://immich-server:2283")
STATE = Path(os.getenv("STATE_FILE", "/state/config.json"))
GALLERY = os.getenv("GALLERY_NAME", "Our Event")
PASSCODE = os.getenv("GUEST_PASSCODE", "")
ALBUMS = [a.strip() for a in os.getenv("SHARED_ALBUMS", "").split(",") if a.strip()]
THRESHOLD = float(os.getenv("MATCH_THRESHOLD", "0.5"))
STATIC = Path(__file__).parent / "static"
SESSION_SECONDS = 12 * 3600
MAX_SELFIE = 15 * 1024 * 1024
BURST_SECONDS, BURST_BITS = 10, 10  # shots this close in time and look are "similar"
PAGE_SIZE = 60
ZIP_PART_SIZE = 200  # photos per ZIP, so one download stays manageable on a phone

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
    # Let the guest's own browser keep small images for an hour, so tabs do not download them again.
    image = request.url.path.startswith("/media/") and request.url.path.endswith(("/thumb", "/preview"))
    res.headers["Cache-Control"] = "private, max-age=3600" if image and res.status_code == 200 else "private, no-store"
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
    # Changing the passcode signs everyone out.
    if not found or found["expires"] < time.time() or found["passcode"] != current("passcode", PASSCODE):
        sessions.pop(sid or "", None)
        raise HTTPException(401, "Please enter the passcode again.")
    return found


def allowed(sid: str | None, asset_id: str) -> dict:
    """A guest can only fetch files that their own selfie matched."""
    asset = session(sid)["assets"].get(asset_id)
    if not asset:
        raise HTTPException(404, "Not found")
    return asset


def current(key: str, default: str) -> str:
    """A value the owner changed on the setup page, else the one from .env."""
    return store.settings().get(key) or default


def note(sid: str | None, action: str, detail: str = "") -> None:
    visitor = session(sid)
    store.log(visitor.get("visitor", ""), visitor.get("name", ""), action, detail)


def api_key() -> str:
    return json.loads(STATE.read_text())["apiKey"]


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/info")
def info():
    return {"gallery": current("gallery", GALLERY)}


@app.post("/api/enter")
def enter(request: Request, response: Response, passcode: str = Form(), name: str = Form("")):
    throttle(request, "passcode", 10)
    code = current("passcode", PASSCODE)
    if not hmac.compare_digest(passcode.strip().encode(), code.encode()):
        raise HTTPException(403, "That passcode is not right.")
    now = time.time()
    for old in [k for k, v in sessions.items() if v["expires"] < now]:
        del sessions[old]
    sid = secrets.token_urlsafe(32)
    sessions[sid] = {"expires": now + SESSION_SECONDS, "assets": {}, "passcode": code,
                     "visitor": secrets.token_hex(3), "name": " ".join(name.split())[:60]}
    note(sid, "entered")
    https = request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie("sid", sid, max_age=SESSION_SECONDS, httponly=True, samesite="strict", secure=https)
    return {"ok": True}


@app.post("/api/match")
def match(request: Request, selfie: UploadFile = File(), sid: str | None = Cookie(None)):
    visitor = session(sid)
    throttle(request, "selfie", 8)
    image = selfie.file.read(MAX_SELFIE + 1)
    if len(image) > MAX_SELFIE:
        raise HTTPException(413, "That picture is too large.")
    try:
        found = faces.find_assets(faces.embed(image), faces.threshold(THRESHOLD), ALBUMS)
    except faces.SelfieError as err:
        note(sid, "search failed", str(err))
        raise HTTPException(422, str(err))
    visitor["assets"] = visitor["mine"] = {a["id"]: a for a in found}
    visitor["together"] = 0
    videos = sum(a["video"] for a in found)
    note(sid, "searched", f"{len(found) - videos} photos, {videos} videos")
    return summary(found)


@app.post("/api/together")
def together(request: Request, selfie: UploadFile = File(), sid: str | None = Cookie(None)):
    """Keep only what also has this second person in it. It can narrow the guest's own results, never add to them."""
    visitor = session(sid)
    if not visitor["assets"]:
        raise HTTPException(409, "Take your own selfie first.")
    throttle(request, "selfie", 8)
    image = selfie.file.read(MAX_SELFIE + 1)
    if len(image) > MAX_SELFIE:
        raise HTTPException(413, "That picture is too large.")
    try:
        found = faces.find_assets(faces.embed(image), faces.threshold(THRESHOLD), [])
    except faces.SelfieError as err:
        raise HTTPException(422, str(err))
    both = {a["id"] for a in found} & visitor["assets"].keys()
    if not both:
        raise HTTPException(422, "No pictures with both of you. Try another photo of them.")
    visitor["assets"] = {i: a for i, a in visitor["assets"].items() if i in both}
    visitor["together"] += 1
    note(sid, "searched together", f"{len(both)} files")
    return summary(visitor["assets"].values(), visitor["together"])


@app.delete("/api/together")
def only_me(sid: str | None = Cookie(None)):
    visitor = session(sid)
    visitor["assets"], visitor["together"] = visitor.get("mine", {}), 0
    return summary(visitor["assets"].values())


def summary(found, people: int = 0) -> dict:
    events: dict[str, dict] = {}
    for a in found:
        row = events.setdefault(a["event"], {"name": a["event"], "photos": 0, "videos": 0})
        if a.get("cine"):
            row["cinematic"] = row.get("cinematic", 0) + 1
        else:
            row["videos" if a["video"] else "photos"] += 1
    return {"events": sorted(events.values(), key=lambda e: e["name"].lower()), "zipPartSize": ZIP_PART_SIZE,
            "together": people}


def stacks(photos: list[dict]) -> list[list[dict]]:
    """Group burst shots: same event, seconds apart and nearly the same picture."""
    groups: list[list[dict]] = []
    for photo in sorted(photos, key=lambda a: (a.get("event", ""), a.get("time", 0))):
        last = groups[-1][-1] if groups else None
        if (
            last and photo.get("hash") is not None and last.get("hash") is not None
            and photo["event"] == last["event"] and photo["time"] - last["time"] <= BURST_SECONDS
            and (photo["hash"] ^ groups[-1][0]["hash"]).bit_count() <= BURST_BITS
        ):
            groups[-1].append(photo)
        else:
            groups.append([photo])
    return groups


def selection(sid: str | None, event: str | None, video: bool, order: str = "best", similar: bool = False,
              cinematic: bool = False):
    """This guest's matched files of one kind. Returns (files to show, how many similar shots are hidden)."""
    chosen = [
        a for a in session(sid)["assets"].values()
        if a["video"] == video and (event is None or a["event"] == event)
        and (not video or a.get("cine", False) == cinematic)
    ]
    shown = chosen
    if not video and not similar:
        keep = {max(group, key=lambda a: a.get("score", 0))["id"] for group in stacks(chosen)}
        shown = [a for a in chosen if a["id"] in keep]
    if not video and order == "best":
        shown = sorted(shown, key=lambda a: -a.get("score", 0))
    return shown, len(chosen) - len(shown)


@app.get("/api/results")
def results(sid: str | None = Cookie(None)):
    """Lets a reloaded page pick up where the guest left off."""
    visitor = session(sid)
    return summary(visitor["assets"].values(), visitor.get("together", 0))


@app.get("/api/assets")
def assets(event: str | None = None, video: bool = False, offset: int = 0, order: str = "best",
           similar: bool = False, cinematic: bool = False, sid: str | None = Cookie(None)):
    chosen, hidden = selection(sid, event, video, order, similar, cinematic)
    start = max(offset, 0)
    page = [{k: a[k] for k in ("id", "video", "name", "event")} for a in chosen[start : start + PAGE_SIZE]]
    return {"total": len(chosen), "hidden": hidden, "assets": page}


def proxy(path: str, request: Request, filename: str | None = None) -> StreamingResponse:
    """Stream one file from Immich, passing Range through so videos can seek."""
    headers = {"x-api-key": api_key()}
    # Range and If-Range let a browser carry on a broken download instead of starting again.
    headers |= {k: request.headers[k] for k in ("range", "if-range") if k in request.headers}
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

    keep = ("content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified")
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


@app.get("/media/{asset_id}/play")
def play(asset_id: str, request: Request, sid: str | None = Cookie(None)):
    """Stream a video for watching in the page. Range requests let the guest seek."""
    if not allowed(sid, asset_id)["video"]:
        raise HTTPException(404, "Not a video")
    return proxy(f"/api/assets/{asset_id}/video/playback", request)


@app.get("/media/{asset_id}/download")
def download(asset_id: str, request: Request, sid: str | None = Cookie(None)):
    asset = allowed(sid, asset_id)
    note(sid, "downloaded", asset["name"])
    return proxy(f"/api/assets/{asset_id}/original", request, asset["name"])


def original_chunks(asset_id: str, key: str):
    url = f"{IMMICH}/api/assets/{asset_id}/original"
    with httpx.stream("GET", url, headers={"x-api-key": key}, timeout=None) as res:
        res.raise_for_status()
        yield from res.iter_bytes(1 << 20)


@app.get("/download-photos.zip")
def download_photos(event: str | None = None, part: int = 1, order: str = "best", similar: bool = False,
                    sid: str | None = Cookie(None)):
    start = (part - 1) * ZIP_PART_SIZE
    photos = selection(sid, event, False, order, similar)[0][start : start + ZIP_PART_SIZE] if part > 0 else []
    if not photos:
        raise HTTPException(404, "No photos to download")
    note(sid, "downloaded zip", f"{len(photos)} photos, {event or 'all events'}, part {part}")
    archive, key = ZipStream(), api_key()  # stored, not compressed: JPEGs do not shrink
    used: set[str] = set()
    for number, asset in enumerate(photos, 1):
        name = Path(asset["name"]).name
        if name in used:  # cameras reuse names like IMG_0001.JPG
            name = f"{number}_{name}"
        used.add(name)
        archive.add(original_chunks(asset["id"], key), name)
    label = "".join(c for c in (event or "all") if c.isascii() and (c.isalnum() or c in "_-")) or "event"
    headers = {"content-disposition": f'attachment; filename="my-photos-{label}-part{part}.zip"'}
    return StreamingResponse(iter(archive), media_type="application/zip", headers=headers)
