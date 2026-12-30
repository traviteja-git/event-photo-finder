"""The owner's page: settings, folder mapping, progress and activity.
It runs as its own service, published only on the owner's computer (127.0.0.1) and not reachable by the tunnel."""

import os
import time
from datetime import datetime

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import engine, faces, indexer, store

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


@app.middleware("http")
async def owner_only(request: Request, call_next):
    # A web page elsewhere must not be able to reach this through the owner's browser (DNS rebinding).
    host = request.headers.get("host", "").rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        return JSONResponse({"detail": "Open this page as http://localhost:8081"}, 403)
    res = await call_next(request)
    res.headers["Cache-Control"] = "no-store"
    res.headers["X-Content-Type-Options"] = "nosniff"
    return res


@app.get("/")
def index():
    return FileResponse(faces.__file__.replace("faces.py", "static/admin.html"))


def library() -> list[tuple[str, str, str]]:
    with psycopg.connect(faces.dsn()) as db:
        return db.execute(
            'SELECT id::text, type, "originalPath" FROM asset WHERE "deletedAt" IS NULL AND visibility = \'timeline\''
        ).fetchall()


def folder_list(paths: list[str]) -> list[dict]:
    """Every folder up to three levels deep, with how many files it holds."""
    counts: dict[str, int] = {}
    for path in paths:
        parts = [p.strip() for p in path.removeprefix("/photos/").split("/")[:-1]]
        for depth in (1, 2, 3):
            if len(parts) >= depth:
                key = "/".join(parts[:depth])
                counts[key] = counts.get(key, 0) + 1
    saved = store.settings().get("folders", {})
    return [{"folder": f, "files": n, "event": saved.get(f, ""), "now": faces.event_of(f"/photos/{f}/x")}
            for f, n in sorted(counts.items(), key=lambda item: item[0].lower())]


@app.get("/api/status")
def status():
    try:
        assets = timed_library()
    except psycopg.Error:
        raise HTTPException(503, "The photo library is not ready yet.")
    done = {r[0]: r[1] for r in store.run("SELECT asset, ok FROM done WHERE engine=?", (engine.NAME,))}
    wanted = [(i, k) for i, k, path, taken in assets
              if faces.event_of(path).lower() != "hide" and indexer.wanted(k, path, taken)]
    progress = {
        kind: {"done": sum(i in done for i, k in wanted if k == kind), "total": sum(k == kind for _, k in wanted)}
        for kind in ("IMAGE", "VIDEO")
    }
    return {"engine": engine.NAME, "progress": progress, "failed": sum(not ok for ok in done.values())}


@app.get("/api/setup")
def setup():
    saved = store.settings()
    try:
        folders = folder_list([path for _, _, path in library()])
    except psycopg.Error:
        folders = []
    return {
        "gallery": saved.get("gallery") or os.getenv("GALLERY_NAME", "Our Event"),
        "passcode": saved.get("passcode") or os.getenv("GUEST_PASSCODE", ""),
        "threshold": faces.threshold(float(os.getenv("MATCH_THRESHOLD", "0.5"))),
        "folders": folders,
        "cinematic": saved.get("cinematic", ""),
    }


@app.post("/api/setup")
def save(values: dict):  # JSON only, so another website cannot post it without the browser asking first
    gallery, passcode = str(values.get("gallery", "")).strip(), str(values.get("passcode", "")).strip()
    if len(passcode) < 8:
        raise HTTPException(422, "The passcode needs at least 8 characters.")
    try:
        threshold = float(values.get("threshold"))
    except (TypeError, ValueError):
        raise HTTPException(422, "Match strictness must be a number.")
    if not 0.2 <= threshold <= 0.8:
        raise HTTPException(422, "Match strictness must be between 0.2 and 0.8.")
    folders = values.get("folders") or {}
    if not isinstance(folders, dict):
        raise HTTPException(422, "Bad folder list.")
    saved = {"folders": {str(f): str(e).strip()[:80] for f, e in folders.items() if str(e).strip()}}
    if gallery and gallery != os.getenv("GALLERY_NAME", "Our Event"):
        saved["gallery"] = gallery[:80]
    if passcode != os.getenv("GUEST_PASSCODE", ""):
        saved["passcode"] = passcode
    default = engine.default_distance() if engine.NAME == "opencv" else float(os.getenv("MATCH_THRESHOLD", "0.5"))
    # Keep the other model's strictness; store this one only if it differs from the default.
    saved |= {k: v for k, v in store.settings().items() if k.startswith("threshold_") or k in ("splits", "first", "videos_only", "cinematic")}
    saved.pop(f"threshold_{engine.NAME}", None)
    if abs(threshold - default) > 0.001:
        saved[f"threshold_{engine.NAME}"] = threshold
    if "cinematic" in values:
        saved.pop("cinematic", None)
        if str(values["cinematic"]).strip():
            saved["cinematic"] = str(values["cinematic"]).strip()[:20]
    store.save_settings(saved)
    return {"ok": True}


def timed_library() -> list:
    with psycopg.connect(faces.dsn()) as db:
        return db.execute(
            'SELECT id::text, type, "originalPath", "localDateTime" FROM asset'
            " WHERE \"deletedAt\" IS NULL AND visibility = 'timeline'").fetchall()


@app.get("/api/timeline")
def timeline(event: str):
    """Files per hour in one event, to help choose where to split it."""
    hours: dict[str, list[int]] = {}
    for _, kind, path, taken in timed_library():
        if taken and faces.event_of(path) == event:
            key = faces.wall_clock(taken).strftime("%Y-%m-%d %H:00")
            hours.setdefault(key, [0, 0])[kind == "VIDEO"] += 1
    return {"hours": [{"hour": h, "photos": p, "videos": v} for h, (p, v) in sorted(hours.items())],
            "split": store.settings().get("splits", {}).get(event)}


@app.post("/api/split")
def split(values: dict):
    """Divide one event in two at a time. An empty time removes the split."""
    event, at = str(values.get("event", "")), str(values.get("at", "")).strip()
    saved = store.settings()
    splits = saved.get("splits", {})
    if not at:
        splits.pop(event, None)
    else:
        before, after = (str(values.get(k, "")).strip()[:80] for k in ("before", "after"))
        try:
            when = datetime.fromisoformat(at)
            shift = float(values.get("videoShift") or 0)
        except (TypeError, ValueError):
            raise HTTPException(422, "Choose a date and time.")
        if when.tzinfo or not event or not before or not after or not -14 <= shift <= 14:
            raise HTTPException(422, "Fill in the event, the time and both names.")
        keep = {k: v for k, v in splits.get(event, {}).items() if k == "fileTime"}
        splits[event] = {"at": at, "before": before, "after": after, "videoShift": shift} | keep
    store.save_settings(saved | {"splits": splits})
    return {"ok": True}


@app.get("/api/activity")
def activity():
    week = time.time() - 30 * 86400
    people = store.run(
        "SELECT visitor, max(name), max(at), sum(action='searched'), sum(action='search failed'),"
        " sum(action='downloaded'), sum(action='downloaded zip') FROM activity WHERE at > ?"
        " GROUP BY visitor ORDER BY max(at) DESC LIMIT 200", (week,))
    recent = store.run("SELECT at, visitor, name, action, detail FROM activity ORDER BY at DESC LIMIT 300")
    keys = ("visitor", "name", "last", "searches", "failed", "downloads", "zips")
    return {"people": [dict(zip(keys, row)) for row in people],
            "recent": [dict(zip(("at", "visitor", "name", "action", "detail"), row)) for row in recent]}


@app.post("/api/activity/clear")
def clear(values: dict):
    store.run("DELETE FROM activity")
    return {"ok": True}
