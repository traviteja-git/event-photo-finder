"""Turn a selfie into a face embedding and find that person's photos in Immich's database."""

import json
import os
import re
from datetime import datetime, timedelta, timezone

import psycopg

from . import engine, store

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
SELECT a.id::text, a.type, a."originalFileName", a."originalPath", a."localDateTime"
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


# For "best shots": how big the matched face is, and how many faces share the picture.
SCORE_SQL = """
SELECT f."assetId"::text, count(*),
       max((f."boundingBoxX2" - f."boundingBoxX1")::float * (f."boundingBoxY2" - f."boundingBoxY1")
           / nullif(f."imageWidth"::float * f."imageHeight", 0))
         FILTER (WHERE (s.embedding <=> %(emb)s::vector) <= %(max)s + 0.15)
FROM asset_face f JOIN face_search s ON s."faceId" = f.id
WHERE f."assetId" = ANY(%(ids)s::uuid[]) AND f."deletedAt" IS NULL AND f."isVisible"
GROUP BY 1
"""


def score(size: float | None, count: int) -> float:
    """Higher for a large, clear face in a picture shared with few others."""
    return round(max(size or 0, 0) ** 0.5 / max(count, 1) ** 0.5, 5)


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


def rules() -> list[tuple[list[str], str]]:
    """Folder rules from the setup page, then event-map.txt. The most specific folder wins."""
    saved = [(folder.split("/"), event) for folder, event in store.settings().get("folders", {}).items()]
    return sorted(saved + EVENT_MAP, key=lambda rule: -len(rule[0]))


def event_of(path: str) -> str:
    """The mapped event, else the first folder inside your photo folder: /photos/02_Haldi/a.jpg -> 02_Haldi."""
    folders = [p.strip() for p in path.removeprefix("/photos/").split("/")[:-1]]
    if any(folder.upper() == "THMBNL" for folder in folders):
        return "hide"  # video cameras save a small preview picture of every clip there; these are not photos
    for parts, event in rules():
        if folders[: len(parts)] == parts:
            return event
    return folders[0] if folders else "Others"


def wall_clock(taken: datetime) -> datetime:
    """Immich keeps the camera's local time in a UTC column."""
    return taken.astimezone(timezone.utc).replace(tzinfo=None)


def split_event(event: str, taken: datetime | None, video: bool, filed: float | None = None) -> str:
    """One folder holding two functions is divided at a time the owner chose.
    A rule with `fileTime` (your UTC offset in hours) dates videos by the file itself, for cameras whose
    recorded time is unreliable."""
    rule = store.settings().get("splits", {}).get(event)
    if rule and video and filed is not None and "fileTime" in rule:
        clock = wall_clock(datetime.fromtimestamp(filed, timezone.utc)) + timedelta(hours=rule["fileTime"])
    elif rule and taken:
        clock = wall_clock(taken) + timedelta(hours=rule.get("videoShift", 0) if video else 0)
    else:
        return event
    return rule["before"] if clock < datetime.fromisoformat(rule["at"]) else rule["after"]


def is_cinematic(name: str, video: bool) -> bool:
    """With the `cinematic` setting "C", videos named C0001.MP4, C1921.MP4 … are listed separately."""
    prefix = store.settings().get("cinematic")
    return bool(video and prefix and re.match(re.escape(prefix) + r"\d", name, re.IGNORECASE))


class SelfieError(Exception):
    pass


def dsn() -> str:
    return os.getenv("FINDER_DSN") or (
        f"host=database dbname=immich user=finder password={os.environ['FINDER_DB_PASSWORD']}"
    )


def threshold(default: float) -> float:
    saved = store.settings().get(f"threshold_{engine.NAME}")
    return float(saved) if saved else (engine.default_distance() if engine.NAME == "opencv" else default)


def embed(image: bytes) -> str:
    """The face in the selfie, as numbers. The image is never written to disk."""
    try:
        found = engine.faces(image)
    except engine.Unavailable as err:
        raise SelfieError(str(err))
    except engine.BadImage:
        raise SelfieError("We could not read that picture. Try a JPG or PNG photo.")
    if not found:
        raise SelfieError("No face found. Face the camera in good light and try again.")
    if len(found) > 1:
        raise SelfieError("More than one face found. Please take a picture of only yourself.")
    return json.dumps(found[0][0])


def find_assets(embedding: str | None, threshold: float, albums: list[str]) -> list[dict]:
    if not embedding:
        return []
    vector = json.loads(embedding)
    own = store.search(engine.NAME, vector, threshold)  # faces inside videos (and photos, for opencv)
    scores = {asset: score(*seen) for asset, seen in own.items()}
    with psycopg.connect(dsn()) as db:
        ids = list(own)
        if engine.NAME == "immich":
            args = {"emb": embedding, "max": threshold}
            ids = list({str(r[0]) for r in db.execute(MATCH_SQL, args)} | set(ids))
            for asset, count, size in db.execute(SCORE_SQL, args | {"ids": ids}):
                scores[asset] = score(size, count)
        if not ids:
            return []
        rows = db.execute(ASSETS_SQL, {"ids": ids, "albums": albums}).fetchall()
    hashed = store.hashes([r[0] for r in rows])
    filed = store.file_times()
    found = [
        {"id": i, "video": kind == "VIDEO", "name": name, "event": split_event(event_of(path), taken, kind == "VIDEO", filed.get(i)),
         "cine": is_cinematic(name, kind == "VIDEO"), "time": taken.timestamp() if taken else 0, "score": scores.get(i, 0), "hash": hashed.get(i)}
        for i, kind, name, path, taken in rows
    ]
    return [a for a in found if a["event"].lower() != "hide"]  # hidden folders never reach a guest
