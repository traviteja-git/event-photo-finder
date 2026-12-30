"""One-time (and safely repeatable) Immich setup, run by setup.sh inside the finder container."""

import json
import os
import sys
import time
from pathlib import Path

import httpx
import psycopg
from psycopg import sql

IMMICH = os.getenv("IMMICH_URL", "http://immich-server:2283")
STATE = Path(os.getenv("STATE_FILE", "/state/config.json"))


def wait_for_immich(client: httpx.Client) -> None:
    for _ in range(180):
        try:
            if client.get("/api/server/ping").is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    sys.exit("Immich did not start. Check: docker compose logs immich-server")


def login(client: httpx.Client, email: str, password: str) -> None:
    # Fails harmlessly if the admin already exists.
    client.post("/api/auth/admin-sign-up", json={"email": email, "password": password, "name": "Admin"})
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    if res.is_error:
        sys.exit(f"Could not log in to Immich as {email}: {res.text}")
    client.headers["Authorization"] = f"Bearer {res.json()['accessToken']}"


def viewing_copies(cfg: dict) -> None:
    """Make a 720p copy of any video that is too heavy to stream. See app.smooth."""
    cfg["ffmpeg"].update(transcode="bitrate", maxBitrate="3000k", targetResolution="720", targetVideoCodec="h264",
                         acceptedVideoCodecs=["h264"], preset="veryfast", crf=26)


def tune(client: httpx.Client) -> None:
    """Skip the slow jobs a photo finder does not need."""
    cfg = client.get("/api/system-config").raise_for_status().json()
    if os.getenv("VIDEO_COPIES"):
        viewing_copies(cfg)
    else:
        cfg["ffmpeg"]["transcode"] = "disabled"
    cfg["machineLearning"]["clip"]["enabled"] = False
    cfg["machineLearning"]["ocr"]["enabled"] = False
    cfg["machineLearning"]["duplicateDetection"]["enabled"] = False
    # With FACE_ENGINE=opencv, Immich's non-commercial face model is not used at all.
    cfg["machineLearning"]["facialRecognition"]["enabled"] = os.getenv("FACE_ENGINE") != "opencv"
    cfg["reverseGeocoding"]["enabled"] = False
    cfg["map"]["enabled"] = False
    client.put("/api/system-config", json=cfg).raise_for_status()


def library(client: httpx.Client) -> str:
    libs = client.get("/api/libraries").raise_for_status().json()
    lib = next((l for l in libs if "/photos" in l["importPaths"]), None)
    if lib is None:
        me = client.get("/api/users/me").raise_for_status().json()
        body = {
            "ownerId": me["id"],
            "name": "Event",
            "importPaths": ["/photos"],
            "exclusionPatterns": ["**/._*", "**/.Trashes/**", "**/$RECYCLE.BIN/**", "**/@eaDir/**"],
        }
        lib = client.post("/api/libraries", json=body).raise_for_status().json()
    client.post(f"/api/libraries/{lib['id']}/scan").raise_for_status()
    return lib["id"]


def api_key(client: httpx.Client) -> str:
    if STATE.exists():
        key = json.loads(STATE.read_text()).get("apiKey", "")
        probe = client.get("/api/api-keys/me", headers={"x-api-key": key, "Authorization": ""})
        if probe.is_success:
            return key
    body = {"name": "photo-finder", "permissions": ["asset.view", "asset.download"]}
    return client.post("/api/api-keys", json=body).raise_for_status().json()["secret"]


def readonly_role(superuser_dsn: str, password: str) -> None:
    """The guest-facing app may only SELECT the few tables it needs."""
    with psycopg.connect(superuser_dsn, autocommit=True) as db:
        exists = db.execute("SELECT 1 FROM pg_roles WHERE rolname = 'finder'").fetchone()
        verb = sql.SQL("ALTER") if exists else sql.SQL("CREATE")
        db.execute(sql.SQL("{} ROLE finder LOGIN PASSWORD {}").format(verb, sql.Literal(password)))
        db.execute("GRANT USAGE ON SCHEMA public TO finder")
        db.execute("GRANT SELECT ON asset, asset_face, face_search, album, album_asset, asset_file TO finder")


def main() -> None:
    env = os.environ
    with httpx.Client(base_url=IMMICH, timeout=60) as client:
        print("Waiting for Immich to start (first run takes a few minutes)...", flush=True)
        wait_for_immich(client)
        login(client, env["ADMIN_EMAIL"], env["ADMIN_PASSWORD"])
        tune(client)
        key = api_key(client)
        dsn = env.get("ADMIN_DSN") or f"host=database dbname=immich user=postgres password={env['DB_PASSWORD']}"
        readonly_role(dsn, env["FINDER_DB_PASSWORD"])
        STATE.write_text(json.dumps({"apiKey": key}))
        STATE.chmod(0o600)
        library(client)
    print("Immich is configured and is now scanning your photos.")


if __name__ == "__main__":
    main()
