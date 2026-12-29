"""Turn a selfie into a face embedding and find that person's photos in Immich's database."""

import json
import os

import httpx
import psycopg

ML_URL = os.getenv("ML_URL", "http://immich-machine-learning:3003")
MODEL = os.getenv("FACE_MODEL", "buffalo_l")  # must match Immich's facial recognition model

# Faces on photos a guest is allowed to see: not deleted, hidden, locked or archived.
VISIBLE = """
    f."deletedAt" IS NULL AND f."isVisible"
    AND a."deletedAt" IS NULL AND NOT a."isOffline" AND a.visibility = 'timeline'
"""

MATCH_SQL = f"""
WITH hits AS (
    SELECT f."assetId", f."personGroupId"
    FROM face_search s
    JOIN asset_face f ON f.id = s."faceId"
    JOIN asset a ON a.id = f."assetId"
    WHERE {VISIBLE} AND (s.embedding <=> %(emb)s::vector) <= %(max)s
)
SELECT "assetId" FROM hits
UNION
SELECT f."assetId"
FROM asset_face f
JOIN asset a ON a.id = f."assetId"
WHERE {VISIBLE} AND f."personGroupId" IN (SELECT "personGroupId" FROM hits)
"""

ASSETS_SQL = """
SELECT a.id::text, a.type, a."originalFileName", a."originalPath"
FROM asset a
WHERE a."deletedAt" IS NULL AND NOT a."isOffline" AND a.visibility = 'timeline'
  AND (
    a.id = ANY(%(ids)s::uuid[])
    OR a.id IN (
        SELECT aa."assetId" FROM album_asset aa JOIN album al ON al.id = aa."albumId"
        WHERE al."deletedAt" IS NULL AND al."albumName" = ANY(%(albums)s::text[])
    )
  )
ORDER BY a."localDateTime", a."originalFileName"
"""


def load_event_map(file: str) -> list[tuple[list[str], str]]:
    """Read lines like `Videos_Raw/01-11-2025 ... = 02_Haldi and Sangeeth` (see event-map.example.txt)."""
    try:
        with open(file, encoding="utf-8-sig") as fh:
            lines = fh.read().splitlines()
    except (FileNotFoundError, IsADirectoryError):
        return []
    rules = []
    for line in lines:
        folder, sep, event = line.partition("=")
        parts = [p.strip() for p in folder.strip().strip("/").split("/")]
        if sep and not folder.lstrip().startswith("#") and parts[0] and event.strip():
            rules.append((parts, event.strip()))
    return sorted(rules, key=lambda rule: -len(rule[0]))  # the most specific folder wins


EVENT_MAP = load_event_map(os.getenv("EVENT_MAP_FILE", "/config/event-map.txt"))


def event_of(path: str) -> str:
    """The mapped event, else the first folder inside your photo folder: /photos/02_Haldi/a.jpg -> 02_Haldi."""
    folders = [p.strip() for p in path.removeprefix("/photos/").split("/")[:-1]]
    for parts, event in EVENT_MAP:
        if folders[: len(parts)] == parts:
            return event
    return folders[0] if folders else "Others"


class SelfieError(Exception):
    pass


def dsn() -> str:
    return os.getenv("FINDER_DSN") or (
        f"host=database dbname=immich user=finder password={os.environ['FINDER_DB_PASSWORD']}"
    )


def embed(image: bytes) -> str:
    """Ask Immich's ML service for the face in the selfie. The image is never written to disk."""
    entries = {
        "facial-recognition": {
            "detection": {"modelName": MODEL, "options": {"minScore": 0.7}},
            "recognition": {"modelName": MODEL},
        }
    }
    try:
        res = httpx.post(
            f"{ML_URL}/predict",
            data={"entries": json.dumps(entries)},
            files={"image": ("selfie.jpg", image)},
            timeout=300,  # the first call downloads the model
        )
    except httpx.HTTPError:
        raise SelfieError("Face search is still starting. Please try again in a minute.")
    if res.status_code >= 500:
        raise SelfieError("Face search is not ready yet. Please try again in a few minutes.")
    if res.status_code >= 400:
        raise SelfieError("We could not read that picture. Try a JPG or PNG photo.")
    found = res.json().get("facial-recognition", [])
    if not found:
        raise SelfieError("No face found. Face the camera in good light and try again.")
    if len(found) > 1:
        raise SelfieError("More than one face found. Please take a picture of only yourself.")
    emb = found[0]["embedding"]
    return emb if isinstance(emb, str) else json.dumps(emb)


def find_assets(embedding: str | None, threshold: float, albums: list[str]) -> list[dict]:
    with psycopg.connect(dsn()) as db:
        ids: list = []
        if embedding:
            ids = [r[0] for r in db.execute(MATCH_SQL, {"emb": embedding, "max": threshold})]
        if not ids:
            return []
        rows = db.execute(ASSETS_SQL, {"ids": ids, "albums": albums})
        found = [{"id": i, "video": t == "VIDEO", "name": n, "event": event_of(path)} for i, t, n, path in rows]
        return [a for a in found if a["event"].lower() != "hide"]  # hidden folders never reach a guest
