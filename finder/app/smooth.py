"""Small 720p viewing copies, made by Immich, so videos play without buffering. Downloads stay original.

./photos.sh smooth Sangeeth     videos of events with that word in their name
./photos.sh smooth              every video
"""

import os
import sys

import httpx
import psycopg

from app import bootstrap, faces, store

GB_PER_HOUR = 1.35  # the most a 3 Mbit/s copy can take


def videos(word: str) -> list[tuple[str, float, bool]]:
    """(id, seconds, already has a copy) for each video to be shown, shortest first."""
    with psycopg.connect(faces.dsn()) as db:
        rows = db.execute(
            """SELECT a.id::text, a."originalPath", a."localDateTime", a.duration,
                      EXISTS (SELECT 1 FROM asset_file f WHERE f."assetId" = a.id AND f.type = 'encoded_video')
               FROM asset a WHERE a.type = 'VIDEO' AND a."deletedAt" IS NULL"""
        ).fetchall()
    filed = store.file_times()
    chosen = []
    for asset, path, taken, duration, ready in rows:
        event = faces.split_event(faces.event_of(path), taken, True, filed.get(asset))
        if event != "hide" and word.lower() in event.lower():
            chosen.append((asset, seconds(duration), ready))
    return sorted(chosen, key=lambda v: v[1])


def seconds(duration) -> float:
    """Immich gives milliseconds; older versions gave "0:01:05.000"."""
    if isinstance(duration, str) and ":" in duration:
        hours, minutes, rest = duration.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(rest)
    return float(duration or 0) / 1000


def main() -> None:
    word = " ".join(sys.argv[1:]).strip()
    found = videos(word)
    todo = [v for v in found if not v[2]]
    hours = sum(v[1] for v in todo) / 3600
    print(f"Videos{f' matching {word!r}' if word else ''}: {len(found)}. Copies ready: {len(found) - len(todo)}. Without a copy: {len(todo)}.")
    if not todo:
        return sys.exit(3)
    print(f"To make: {len(todo)} copies from {hours:.1f} hours of video, at most {hours * GB_PER_HOUR:.0f} GB on this computer.")
    if input("Start now? Answer n if copies are already being made. [y/N] ").strip().lower() != "y":
        return sys.exit(3)
    with httpx.Client(base_url=bootstrap.IMMICH, timeout=120) as client:
        bootstrap.login(client, os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"])
        cfg = client.get("/api/system-config").raise_for_status().json()
        bootstrap.viewing_copies(cfg)
        client.put("/api/system-config", json=cfg).raise_for_status()
        for start in range(0, len(todo), 100):
            ids = [v[0] for v in todo[start : start + 100]]
            client.post("/api/assets/jobs", json={"assetIds": ids, "name": "transcode-video"}).raise_for_status()
    print(f"Started. Shortest videos first. Run the same command again to see how many are ready.")


if __name__ == "__main__":
    main()
