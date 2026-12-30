"""Background worker. Looks inside videos (not only the cover frame) and fingerprints photos, so
near-identical shots can be grouped. With FACE_ENGINE=opencv it also indexes the faces in photos."""

import io
import os
import subprocess
import tempfile
import time
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import psycopg
from PIL import Image

from . import engine, faces, store

FRAME_EVERY = float(os.getenv("VIDEO_FRAME_SECONDS", "3"))
MAX_FRAMES = 1200  # an hour of video at one frame every 3 seconds
LONG_SECONDS = 60  # longer clips (dances, ceremonies) also get a zoomed search for small faces
SAME_FACE = 0.75  # cosine similarity above which a video has already recorded this face
SCAN = "2"  # raise this when the video search improves, so videos are searched again

TODO_SQL = """
SELECT a.id::text, a.type, a."originalPath", a."localDateTime" FROM asset a
WHERE a."deletedAt" IS NULL AND NOT a."isOffline" AND a.visibility = 'timeline' AND a.type IN ('IMAGE', 'VIDEO')
ORDER BY a.type DESC, a."localDateTime"
"""


def fingerprint(path: str) -> int:
    """64-bit difference hash. Burst shots differ in only a few bits."""
    with Image.open(path) as image:
        image.draft("L", (256, 256))
        small = np.asarray(image.convert("L").resize((9, 8), Image.LANCZOS), np.int16)
    return int.from_bytes(np.packbits(small[:, 1:] > small[:, :-1]).tobytes(), "big")


def video_frames(path: str, folder: str) -> list[Path]:
    """About one frame every few seconds. Only key frames are decoded, which is far faster."""
    pick = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{FRAME_EVERY})',scale='min(1920,iw)':-2"
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-threads", "2", "-skip_frame", "nokey",
         "-i", path, "-an", "-vf", pick, "-fps_mode", "vfr", "-frames:v", str(MAX_FRAMES), "-q:v", "3",
         f"{folder}/%04d.jpg"],
        capture_output=True, timeout=7200,
    )
    frames = sorted(Path(folder).glob("*.jpg"))
    if result.returncode and not frames:
        raise engine.BadImage(result.stderr.decode(errors="replace")[-300:])
    return frames


def zoomed(frame: bytes) -> list[bytes]:
    """Four overlapping quarters. The face model shrinks what it is given, so far-away faces need a closer look."""
    with Image.open(io.BytesIO(frame)) as image:
        image = image.convert("RGB")
        w, h = image.size
        out = []
        for left in (0, int(w * 0.4)):
            for top in (0, int(h * 0.4)):
                part = io.BytesIO()
                image.crop((left, top, left + int(w * 0.6), top + int(h * 0.6))).save(part, "JPEG", quality=92)
                out.append(part.getvalue())
    return out


def video_faces(path: str) -> list:
    kept: list[tuple[np.ndarray, float, int]] = []
    with tempfile.TemporaryDirectory() as folder:
        frames = video_frames(path, folder)
        long = len(frames) * FRAME_EVERY > LONG_SECONDS
        for number, frame in enumerate(frames):
            picture = frame.read_bytes()
            found = list(engine.faces(picture))
            if long and number % 2 == 0:  # every other frame, to keep the run time reasonable
                for part in zoomed(picture):
                    found += engine.faces(part)
            for emb, size in found:
                vector = np.asarray(emb, np.float32)
                vector /= max(np.linalg.norm(vector), 1e-9)
                if not any(float(vector @ other) > SAME_FACE for other, _, _ in kept):
                    kept.append((vector, size, len(found)))
    return kept


def process(asset: str, kind: str, path: str) -> None:
    if kind == "VIDEO":
        store.save_asset(asset, engine.NAME, video_faces(path), None)
        return
    phash = fingerprint(path)
    found = []
    if engine.NAME == "opencv":
        picture = io.BytesIO()
        with Image.open(path) as image:
            exif = image.info.get("exif", b"")
            image.draft("RGB", (1600, 1600))
            image.convert("RGB").save(picture, "JPEG", quality=92, exif=exif)
        detected = engine.faces(picture.getvalue())
        found = [(emb, size, len(detected)) for emb, size in detected]
    store.save_asset(asset, engine.NAME, found, phash)


def recheck_old_videos(assets: list) -> None:
    """After an upgrade, search videos again. Earlier results stay usable until each one is redone."""
    if store.run("SELECT value FROM progress WHERE key='scan'") == [(SCAN,)]:
        return
    for asset, kind, *_ in assets:
        if kind == "VIDEO":
            store.run("DELETE FROM done WHERE asset=? AND engine=?", (asset, engine.NAME))
    store.run("INSERT OR REPLACE INTO progress VALUES ('scan', ?)", (SCAN,))


def queue(todo: list) -> list:
    """Videos before photos. Events named in the `first` setting lead, then the largest videos: full dances
    and ceremonies are what guests look for."""
    first = [word.lower() for word in store.settings().get("first", [])]

    def order(asset):
        _, kind, path, *taken = asset
        if kind != "VIDEO":
            return (1, 0, 0)
        filed = os.path.getmtime(path) if os.path.exists(path) else None
        event = faces.split_event(faces.event_of(path), taken[0] if taken else None, True, filed).lower()
        rank = next((n for n, word in enumerate(first) if word in event), len(first))
        return (0, rank, -os.path.getsize(path) if os.path.exists(path) else 0)

    return sorted(todo, key=order)  # stable, so photos keep their date order


def wanted(kind: str, path: str, taken=None) -> bool:
    """With the `videos_only` setting, look inside videos of those events only. Photos are not affected.
    Other videos stay in the gallery and are matched on their cover picture."""
    only = [word.lower() for word in store.settings().get("videos_only", [])]
    if kind != "VIDEO" or not only:
        return True
    filed = os.path.getmtime(path) if os.path.exists(path) else None
    event = faces.split_event(faces.event_of(path), taken, True, filed).lower()
    return any(word in event for word in only)


def one_pass() -> int:
    """Index everything new. Returns how many files were handled."""
    with psycopg.connect(faces.dsn()) as db:
        assets = db.execute(TODO_SQL).fetchall()
    if assets:
        recheck_old_videos(assets)
    store.save_file_times([(a, os.path.getmtime(p)) for a, kind, p, *_ in assets if kind == "VIDEO" and os.path.exists(p)])
    done = {r[0] for r in store.run("SELECT asset FROM done WHERE engine=?", (engine.NAME,))}
    todo = queue([a for a in assets if a[0] not in done])
    handled = waiting = 0
    for asset, kind, path, *taken in todo:
        if faces.event_of(path).lower() == "hide" or not wanted(kind, path, *taken):
            continue
        if not os.path.exists(path):  # drive unplugged: try again on the next pass, do not give up on the file
            continue
        if kind == "VIDEO" and os.path.getsize(path) > 1e9:  # these take minutes each, so say what is happening
            print(f"searching {path} ({os.path.getsize(path) / 1e9:.1f} GB)", flush=True)
        try:
            process(asset, kind, path)
        except engine.Unavailable as err:  # try this file again later, but do not let one file block the queue
            print(f"waiting ({path}):", err, flush=True)
            waiting += 1
            if waiting >= 5:  # the face model really is down
                return handled
            continue
        except Exception as err:  # one damaged file must not stop the rest
            if not os.path.exists(path):  # the drive was unplugged while reading
                continue
            print(f"skipped {path}: {type(err).__name__}: {err}", flush=True)
            store.save_asset(asset, engine.NAME, [], None, ok=False)
        waiting = 0
        handled += 1
        if handled % 100 == 0:
            print(f"indexed {len(done) + handled} of {len(assets)}", flush=True)
    return handled


def main() -> None:
    os.nice(10)  # guests come first
    while True:
        try:
            handled = one_pass()
            if handled:
                print(f"pass finished: {handled} files", flush=True)
        except Exception as err:  # database still starting, or not set up yet
            print(f"not ready: {type(err).__name__}: {err}", flush=True)
        time.sleep(120)


if __name__ == "__main__":
    main()
