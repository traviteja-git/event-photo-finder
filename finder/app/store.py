"""What this app keeps for itself, in the /state volume: owner settings, its own face index and an activity log.
Selfies are never written here."""

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

STATE_DIR = Path(os.getenv("STATE_FILE", "/state/config.json")).parent
SETTINGS = STATE_DIR / "settings.json"
DB = STATE_DIR / "index.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS done (asset TEXT, engine TEXT, ok INTEGER, PRIMARY KEY (asset, engine));
CREATE TABLE IF NOT EXISTS face (asset TEXT, engine TEXT, emb BLOB, size REAL, faces INTEGER);
CREATE INDEX IF NOT EXISTS face_engine ON face (engine);
CREATE TABLE IF NOT EXISTS hash (asset TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS activity (at REAL, visitor TEXT, name TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS filetime (asset TEXT PRIMARY KEY, at REAL);
CREATE TABLE IF NOT EXISTS progress (key TEXT PRIMARY KEY, value TEXT);
"""


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def run(query: str, args: tuple = ()) -> list:
    db = connect()
    try:
        with db:
            return db.execute(query, args).fetchall()
    finally:
        db.close()


def settings() -> dict:
    """What the owner saved on the setup page. It overrides .env without a restart."""
    try:
        return json.loads(SETTINGS.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_settings(values: dict) -> None:
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, indent=1, ensure_ascii=False))
    tmp.chmod(0o600)
    tmp.replace(SETTINGS)


def log(visitor: str, name: str, action: str, detail: str = "") -> None:
    try:
        run("INSERT INTO activity VALUES (?,?,?,?,?)", (time.time(), visitor, name, action, detail[:200]))
    except sqlite3.Error as err:  # a full disk must not stop guests getting their photos
        print("activity log failed:", err)


def save_asset(asset: str, engine: str, faces: list, phash: int | None, ok: bool = True) -> None:
    """faces: (embedding, size of the face as a share of the picture, number of faces in the picture)."""
    db = connect()
    try:
        with db:
            if db.execute("DELETE FROM face WHERE asset=? AND engine=?", (asset, engine)).rowcount and not faces:
                db.execute("UPDATE progress SET value = value + 1 WHERE key = 'version'")
            db.executemany(
                "INSERT INTO face VALUES (?,?,?,?,?)",
                [(asset, engine, np.asarray(v, np.float32).tobytes(), size, n) for v, size, n in faces],
            )
            if phash is not None:
                db.execute("INSERT OR REPLACE INTO hash VALUES (?,?)", (asset, str(phash)))
            db.execute("INSERT OR REPLACE INTO done VALUES (?,?,?)", (asset, engine, int(ok)))
            if faces:  # tells the search to reload its copy of the index
                db.execute("INSERT INTO progress VALUES ('version', 1)"
                           " ON CONFLICT(key) DO UPDATE SET value = value + 1")
    finally:
        db.close()


_cache: dict[str, tuple] = {}
_lock = threading.Lock()


def _matrix(engine: str) -> tuple:
    """All embeddings of one engine as a normalised matrix, reloaded only when the index changes."""
    with _lock:
        version = run("SELECT (SELECT value FROM progress WHERE key = 'version'), count(*) FROM face WHERE engine=?",
                      (engine,))[0]
        if engine not in _cache or _cache[engine][0] != version:
            rows = run("SELECT asset, emb, size, faces FROM face WHERE engine=?", (engine,))
            matrix = np.stack([np.frombuffer(r[1], np.float32) for r in rows]) if rows else np.empty((0, 0))
            if rows:
                matrix = matrix / np.linalg.norm(matrix, axis=1, keepdims=True).clip(1e-9)
            _cache[engine] = (version, [(r[0], r[2], r[3]) for r in rows], matrix)
        return _cache[engine][1], _cache[engine][2]


def search(engine: str, embedding: list, max_distance: float) -> dict:
    """asset id -> (face size, faces in picture) for every indexed face close to this one."""
    info, matrix = _matrix(engine)
    query = np.asarray(embedding, np.float32)
    if not info or matrix.shape[1] != query.shape[0]:
        return {}
    near = np.nonzero(1 - matrix @ (query / max(np.linalg.norm(query), 1e-9)) <= max_distance)[0]
    return {info[i][0]: (info[i][1], info[i][2]) for i in near}


def save_file_times(times: list) -> None:
    db = connect()
    try:
        with db:
            db.executemany("INSERT OR REPLACE INTO filetime VALUES (?,?)", times)
    finally:
        db.close()


def file_times() -> dict:
    return dict(run("SELECT asset, at FROM filetime"))


def hashes(assets: list) -> dict:
    wanted = set(assets)
    return {a: int(v) for a, v in run("SELECT asset, value FROM hash") if a in wanted}
