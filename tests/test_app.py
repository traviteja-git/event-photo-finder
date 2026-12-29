"""Guest-app tests: real Postgres + pgvector, with stand-ins for Immich and the face model.

    docker run -d --rm -p 55432:5432 -e POSTGRES_PASSWORD=test pgvector/pgvector:pg17
    pip install -r finder/requirements.txt pytest
    PYTHONPATH=finder pytest tests
"""

import io
import json
import os
import tempfile
import uuid
import zipfile

import psycopg
import pytest

ADMIN = os.getenv("TEST_DSN", "host=127.0.0.1 port=55432 user=postgres password=test dbname=postgres")
STATE = os.path.join(tempfile.mkdtemp(), "config.json")
with open(STATE, "w") as fh:
    json.dump({"apiKey": "k"}, fh)
os.environ.update(
    GUEST_PASSCODE="testpass123",
    STATE_FILE=STATE,
    SHARED_ALBUMS="Wedding videos",
    FINDER_DSN=ADMIN.replace("user=postgres", "user=finder").replace("password=test", "password=ro-pass"),
)

from fastapi.responses import PlainTextResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import bootstrap, faces, main  # noqa: E402

ALICE, BOB = [1.0] + [0.0] * 511, [0.0, 1.0] + [0.0] * 510
IDS = {name: str(uuid.uuid4()) for name in ("alice", "alice_side", "bob", "video", "hidden", "trashed")}


def add(db, key, emb=None, group=None, kind="IMAGE", visibility="timeline", deleted=False, path="/photos/IMG.jpg"):
    db.execute(
        'INSERT INTO asset VALUES (%s, %s, %s, now(), %s, false, %s, %s)',
        (IDS[key], kind, "IMG.jpg", "2026-01-01" if deleted else None, visibility, path),
    )
    if emb:
        face = uuid.uuid4()
        db.execute('INSERT INTO asset_face VALUES (%s, %s, %s, true, NULL)', (face, IDS[key], group))
        db.execute("INSERT INTO face_search VALUES (%s, %s::vector)", (face, json.dumps(emb)))


@pytest.fixture(scope="module", autouse=True)
def database():
    with psycopg.connect(ADMIN, autocommit=True) as db:
        db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        db.execute("DROP TABLE IF EXISTS asset, asset_face, face_search, album, album_asset, secrets")
        db.execute(
            'CREATE TABLE asset (id uuid, type text, "originalFileName" text, "localDateTime" timestamptz,'
            ' "deletedAt" timestamptz, "isOffline" bool, visibility text, "originalPath" text)'
        )
        db.execute(
            'CREATE TABLE asset_face (id uuid, "assetId" uuid, "personGroupId" uuid, "isVisible" bool,'
            ' "deletedAt" timestamptz)'
        )
        db.execute('CREATE TABLE face_search ("faceId" uuid, embedding vector(512))')
        db.execute('CREATE TABLE album (id uuid, "albumName" text, "deletedAt" timestamptz)')
        db.execute('CREATE TABLE album_asset ("albumId" uuid, "assetId" uuid)')
        db.execute("CREATE TABLE secrets (x int)")
        group = uuid.uuid4()
        add(db, "alice", ALICE, group, path="/photos/01_Haldi /cam/IMG.jpg")
        add(db, "alice_side", BOB[:2] + [1.0] + BOB[3:], group)  # far from the selfie, same person
        add(db, "bob", BOB, uuid.uuid4())
        add(db, "video", kind="VIDEO", path="/photos/02_Reception/C1.MP4")
        add(db, "hidden", ALICE, visibility="hidden")
        add(db, "trashed", ALICE, deleted=True)
        album = uuid.uuid4()
        db.execute("INSERT INTO album VALUES (%s, 'Wedding videos', NULL)", (album,))
        db.execute("INSERT INTO album_asset VALUES (%s, %s)", (album, IDS["video"]))
    bootstrap.readonly_role(ADMIN, "ro-pass")
    bootstrap.readonly_role(ADMIN, "ro-pass")  # must be safe to run twice


@pytest.fixture
def client(monkeypatch):
    main.sessions.clear()
    main.attempts.clear()
    monkeypatch.setattr(faces, "embed", lambda image: json.dumps(ALICE))
    monkeypatch.setattr(main, "proxy", lambda path, *a, **k: PlainTextResponse(path))
    monkeypatch.setattr(main, "original_chunks", lambda asset_id, key: iter([asset_id.encode()]))
    return TestClient(main.app)


def enter(client):
    assert client.post("/api/enter", data={"passcode": "testpass123"}).status_code == 200


def selfie(client):
    return client.post("/api/match", files={"selfie": ("me.jpg", b"x")})


def test_nothing_without_passcode(client):
    assert selfie(client).status_code == 401
    assert client.get(f"/media/{IDS['alice']}/download").status_code == 401
    assert client.get("/download-photos.zip").status_code == 401
    assert client.get("/api/assets").status_code == 401
    assert client.post("/api/enter", data={"passcode": "wrong-guess"}).status_code == 403


def test_passcode_guessing_is_limited(client):
    codes = [client.post("/api/enter", data={"passcode": "nope-nope"}).status_code for _ in range(12)]
    assert codes[-1] == 429


def listing(client, **query):
    return client.get("/api/assets", params=query).json()


def zip_names(client, **query):
    return zipfile.ZipFile(io.BytesIO(client.get("/download-photos.zip", params=query).content)).namelist()


def test_guest_gets_own_photos_plus_shared_album(client):
    enter(client)
    assert selfie(client).json()["events"] == [
        {"name": "01_Haldi", "photos": 1, "videos": 0},
        {"name": "02_Reception", "photos": 0, "videos": 1},
        {"name": "Others", "photos": 1, "videos": 0},
    ]
    got = {a["id"] for kind in (False, True) for a in listing(client, video=kind)["assets"]}
    assert got == {IDS["alice"], IDS["alice_side"], IDS["video"]}
    assert [a["id"] for a in listing(client, event="01_Haldi")["assets"]] == [IDS["alice"]]
    assert client.get(f"/media/{IDS['alice']}/download").status_code == 200
    assert client.get(f"/media/{IDS['bob']}/download").status_code == 404
    assert client.get(f"/media/{IDS['video']}/play").text.endswith("/video/playback")
    assert client.get(f"/media/{IDS['alice']}/play").status_code == 404
    names = zip_names(client)
    assert len(names) == len(set(names)) == 2
    assert len(zip_names(client, event="01_Haldi")) == 1


def test_pages_and_zip_parts(client, monkeypatch):
    monkeypatch.setattr(main, "PAGE_SIZE", 1)
    monkeypatch.setattr(main, "ZIP_PART_SIZE", 1)
    enter(client)
    selfie(client)
    first, second = listing(client), listing(client, offset=1)
    assert first["total"] == 2 and first["assets"][0]["id"] != second["assets"][0]["id"]
    assert len(zip_names(client, part=1)) == len(zip_names(client, part=2)) == 1
    for part in (0, 3):
        assert client.get("/download-photos.zip", params={"part": part}).status_code == 404


def test_only_small_images_may_be_cached(client):
    enter(client)
    selfie(client)
    assert "max-age" in client.get(f"/media/{IDS['alice']}/thumb").headers["cache-control"]
    for url in (f"/media/{IDS['alice']}/download", f"/media/{IDS['bob']}/thumb", "/api/assets"):
        assert "no-store" in client.get(url).headers["cache-control"]


def test_results_survive_a_page_reload(client):
    assert client.get("/api/results").status_code == 401
    enter(client)
    assert client.get("/api/results").json()["events"] == []
    found = selfie(client).json()
    assert client.get("/api/results").json() == found


def test_folders_can_be_mapped_to_events(tmp_path, monkeypatch):
    rules = tmp_path / "event-map.txt"
    rules.write_text("# note = ignored\nVideos_Raw = Other videos\nVideos_Raw/01-11 cam = 02_Haldi\n")
    monkeypatch.setattr(faces, "EVENT_MAP", faces.load_event_map(str(rules)))
    assert faces.event_of("/photos/Videos_Raw /01-11 cam/M4ROOT/CLIP/C1.MP4") == "02_Haldi"
    assert faces.event_of("/photos/Videos_Raw/03-11/C2.MP4") == "Other videos"
    assert faces.event_of("/photos/01_Engagement /a.jpg") == "01_Engagement"
    assert faces.event_of("/photos/a.jpg") == "Others"
    assert faces.load_event_map(str(tmp_path / "missing")) == []


def test_hidden_folders_never_reach_a_guest(client, monkeypatch):
    monkeypatch.setattr(faces, "EVENT_MAP", [(["01_Haldi"], "hide")])
    enter(client)
    assert [e["name"] for e in selfie(client).json()["events"]] == ["02_Reception", "Others"]
    assert client.get(f"/media/{IDS['alice']}/download").status_code == 404


def test_stranger_gets_nothing_not_even_videos(client, monkeypatch):
    monkeypatch.setattr(faces, "embed", lambda image: json.dumps([0.0] * 511 + [1.0]))
    enter(client)
    assert selfie(client).json()["events"] == []


def test_database_role_cannot_read_or_write_other_things():
    with psycopg.connect(faces.dsn(), autocommit=True) as db:
        for query in ("SELECT * FROM secrets", "DELETE FROM asset"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(query)
