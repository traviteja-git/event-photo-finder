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

import httpx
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

from app import admin, bootstrap, engine, faces, indexer, main, smooth, store  # noqa: E402

ALICE, BOB = [1.0] + [0.0] * 511, [0.0, 1.0] + [0.0] * 510
IDS = {name: str(uuid.uuid4()) for name in ("alice", "alice_side", "bob", "video", "hidden", "trashed")}


def add(db, key, emb=None, group=None, kind="IMAGE", visibility="timeline", deleted=False, path="/photos/IMG.jpg"):
    db.execute(
        'INSERT INTO asset VALUES (%s, %s, %s, now(), %s, false, %s, %s)',
        (IDS[key], kind, "IMG.jpg", "2026-01-01" if deleted else None, visibility, path),
    )
    if emb:
        face = uuid.uuid4()
        db.execute('INSERT INTO asset_face VALUES (%s, %s, %s, true, NULL, 0, 0, 10, 10, 100, 100)', (face, IDS[key], group))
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
            ' "deletedAt" timestamptz, "boundingBoxX1" int, "boundingBoxY1" int, "boundingBoxX2" int,'
            ' "boundingBoxY2" int, "imageWidth" int, "imageHeight" int)'
        )
        db.execute('CREATE TABLE face_search ("faceId" uuid, embedding vector(512))')
        db.execute('CREATE TABLE album (id uuid, "albumName" text, "deletedAt" timestamptz)')
        db.execute('CREATE TABLE album_asset ("albumId" uuid, "assetId" uuid)')
        db.execute('CREATE TABLE asset_file ("assetId" uuid, type text)')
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
    store.SETTINGS.unlink(missing_ok=True)
    for table in ("done", "face", "hash", "activity"):
        store.run(f"DELETE FROM {table}")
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


def test_camera_preview_pictures_are_not_photos(monkeypatch):
    monkeypatch.setattr(faces, "EVENT_MAP", [(["Videos_Raw"], "02_Haldi")])
    assert faces.event_of("/photos/Videos_Raw/cam/M4ROOT/THMBNL/C0001T01.JPG") == "hide"
    assert faces.event_of("/photos/Videos_Raw/cam/M4ROOT/CLIP/C0001.MP4") == "02_Haldi"


def test_stranger_gets_nothing_not_even_videos(client, monkeypatch):
    monkeypatch.setattr(faces, "embed", lambda image: json.dumps([0.0] * 511 + [1.0]))
    enter(client)
    assert selfie(client).json()["events"] == []


def test_database_role_cannot_read_or_write_other_things():
    with psycopg.connect(faces.dsn(), autocommit=True) as db:
        for query in ("SELECT * FROM secrets", "DELETE FROM asset"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(query)


def test_faces_found_inside_a_video_are_matched(client):
    enter(client)
    with psycopg.connect(ADMIN, autocommit=True) as db:
        clip = str(uuid.uuid4())
        db.execute("INSERT INTO asset VALUES (%s, 'VIDEO', 'C9.MP4', now(), NULL, false, 'timeline', '/photos/03_Sangeeth/C9.MP4')", (clip,))
    try:
        store.save_asset(clip, "immich", [(ALICE, 0.1, 3)], None)
        assert {"name": "03_Sangeeth", "photos": 0, "videos": 1} in selfie(client).json()["events"]
        assert client.get(f"/media/{clip}/play").status_code == 200
        store.save_asset(clip, "immich", [(BOB, 0.1, 3)], None)  # someone else's face only
        assert "03_Sangeeth" not in [e["name"] for e in selfie(client).json()["events"]]
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as db:
            db.execute("DELETE FROM asset WHERE id = %s", (clip,))


def test_similar_shots_are_grouped_and_the_best_comes_first():
    def shot(i, second, look, score, event="01"):
        return {"id": i, "video": False, "name": i, "event": event, "time": second, "hash": look, "score": score}

    burst = [shot("a", 0, 0b1111, 0.2), shot("b", 3, 0b1110, 0.9), shot("c", 6, 0b0111, 0.1)]
    others = [shot("later", 100, 0b1111, 0.5), shot("different", 7, 2**64 - 1, 0.4), shot("other_event", 1, 0b1111, 0.3, "02"),
              {**shot("unhashed", 2, 0, 0.05), "hash": None}]
    main.sessions["s"] = {"expires": 2**40, "passcode": "testpass123", "assets": {a["id"]: a for a in burst + others}}
    shown, hidden = main.selection("s", None, False)
    assert hidden >= 1 and shown[0]["id"] == "b"
    assert [a["score"] for a in shown] == sorted((a["score"] for a in shown), reverse=True)
    assert {"later", "different", "other_event", "unhashed"} <= {a["id"] for a in shown}
    everything, none_hidden = main.selection("s", None, False, similar=True)
    assert len(everything) == 7 and none_hidden == 0


def test_owner_settings_apply_without_a_restart(client):
    owner = TestClient(admin.app, base_url="http://localhost:8081")
    enter(client)
    values = {"gallery": "Ravi & Siri", "passcode": "new-passcode-1", "threshold": 0.45,
              "folders": {"01_Haldi": "hide"}}
    assert owner.post("/api/setup", json=values).status_code == 200
    assert client.get("/api/info").json() == {"gallery": "Ravi & Siri"}
    assert selfie(client).status_code == 401  # old passcode signed out
    assert client.post("/api/enter", data={"passcode": "new-passcode-1", "name": "Cousin"}).status_code == 200
    assert "01_Haldi" not in [e["name"] for e in selfie(client).json()["events"]]
    people = owner.get("/api/activity").json()["people"]
    assert any(p["name"] == "Cousin" and p["searches"] == 1 for p in people)
    assert owner.post("/api/setup", json=values | {"passcode": "short"}).status_code == 422
    assert {"folder": "01_Haldi/cam", "files": 1, "event": "", "now": "hide"} in owner.get("/api/setup").json()["folders"]


def test_one_folder_can_be_split_into_two_functions_by_time(client):
    owner = TestClient(admin.app, base_url="http://localhost:8081")
    hours = owner.get("/api/timeline", params={"event": "01_Haldi"}).json()["hours"]
    assert hours[0]["photos"] == 1
    rule = {"event": "01_Haldi", "at": "2000-01-01T17:00", "before": "Haldi", "after": "Sangeeth"}
    assert owner.post("/api/split", json=rule).status_code == 200
    enter(client)
    assert "Sangeeth" in [e["name"] for e in selfie(client).json()["events"]]
    assert owner.post("/api/split", json=rule | {"at": "2999-01-01T00:00"}).status_code == 200
    assert "Haldi" in [e["name"] for e in selfie(client).json()["events"]]
    keep = {"gallery": "G", "passcode": "testpass123", "threshold": 0.5, "folders": {}}
    assert owner.post("/api/setup", json=keep).status_code == 200
    assert store.settings()["splits"]  # saving other settings keeps the split
    assert owner.post("/api/split", json=rule | {"before": ""}).status_code == 422
    assert owner.post("/api/split", json={"event": "01_Haldi", "at": ""}).status_code == 200
    assert "01_Haldi" in [e["name"] for e in selfie(client).json()["events"]]


def test_videos_can_be_split_by_the_file_time():
    from datetime import datetime, timezone

    rule = {"at": "2025-11-01T17:00", "before": "Haldi", "after": "Sangeeth", "fileTime": 5.5}
    store.save_settings({"splits": {"E": rule}})
    wrong = datetime(2025, 11, 1, 12, 0, tzinfo=timezone.utc)  # what the camera recorded
    evening = datetime(2025, 11, 1, 13, 0, tzinfo=timezone.utc).timestamp()  # 18:30 in India
    assert faces.split_event("E", wrong, True, evening) == "Sangeeth"
    assert faces.split_event("E", wrong, True, evening - 4 * 3600) == "Haldi"
    assert faces.split_event("E", wrong, False, evening) == "Haldi"  # photos keep their own time
    assert faces.split_event("E", wrong, True) == "Haldi"  # no file time known yet
    owner = TestClient(admin.app, base_url="http://localhost:8081")
    assert owner.post("/api/split", json=rule | {"event": "E", "fileTime": 0}).status_code == 200
    assert store.settings()["splits"]["E"]["fileTime"] == 5.5
    store.SETTINGS.unlink()


def test_cinematic_videos_get_their_own_list(client, monkeypatch):
    store.save_settings({"cinematic": "C"})
    assert faces.is_cinematic("C1921.MP4", True) and not faces.is_cinematic("FX30004.MP4", True)
    assert not faces.is_cinematic("Cousins.MP4", True) and not faces.is_cinematic("C1921.JPG", False)
    monkeypatch.setattr(faces, "find_assets", lambda *_: [
        {"id": n, "video": True, "cine": faces.is_cinematic(n, True), "name": n, "event": "E"} for n in ("C1.MP4", "FX3.MP4")])
    enter(client)
    assert selfie(client).json()["events"] == [{"name": "E", "photos": 0, "videos": 1, "cinematic": 1}]
    assert [a["id"] for a in listing(client, video=True)["assets"]] == ["FX3.MP4"]
    assert [a["id"] for a in listing(client, video=True, cinematic=True)["assets"]] == ["C1.MP4"]
    owner = TestClient(admin.app, base_url="http://localhost:8081")
    keep = {"gallery": "G", "passcode": "testpass123", "threshold": 0.5, "folders": {}}
    assert owner.post("/api/setup", json=keep).status_code == 200
    assert store.settings()["cinematic"] == "C"
    assert owner.post("/api/setup", json=keep | {"cinematic": ""}).status_code == 200
    assert "cinematic" not in store.settings()
    store.SETTINGS.unlink()


def test_viewing_copies_cover_the_chosen_events_shortest_first():
    long, short = str(uuid.uuid4()), str(uuid.uuid4())
    with psycopg.connect(ADMIN, autocommit=True) as db:
        db.execute("ALTER TABLE asset ADD COLUMN IF NOT EXISTS duration int")
        for asset, ms in ((long, 600_000), (short, 5_000)):
            db.execute(
                'INSERT INTO asset (id, type, "originalFileName", "localDateTime", "originalPath", duration)'
                " VALUES (%s, 'VIDEO', 'v.mp4', now(), '/photos/07_Party/v.mp4', %s)", (asset, ms))
        db.execute("INSERT INTO asset_file VALUES (%s, 'encoded_video')", (long,))
    try:
        assert smooth.videos("party") == [(short, 5.0, False), (long, 600.0, True)]
        assert smooth.videos("nothing like it") == []
        assert smooth.seconds("0:01:05.000") == 65
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as db:
            db.execute("DELETE FROM asset WHERE id = ANY(%s)", ([long, short],))


def test_adding_a_person_only_narrows_my_results(client, monkeypatch):
    def match(*ids):
        return lambda *_: [{"id": i, "video": False, "name": i, "event": "E"} for i in ids]

    enter(client)
    picture = {"selfie": ("p.jpg", b"x", "image/jpeg")}
    assert client.post("/api/together", files=picture).status_code == 409  # my own selfie comes first
    monkeypatch.setattr(faces, "embed", lambda image: "x")
    monkeypatch.setattr(faces, "find_assets", match("a", "b", "c"))
    selfie(client)
    monkeypatch.setattr(faces, "find_assets", match("b", "c", "theirs-alone"))
    both = client.post("/api/together", files=picture).json()
    assert both["together"] == 1 and both["events"][0]["photos"] == 2
    assert sorted(a["id"] for a in listing(client)["assets"]) == ["b", "c"]
    assert client.get("/media/theirs-alone/thumb").status_code == 404
    monkeypatch.setattr(faces, "find_assets", match("nobody"))
    assert client.post("/api/together", files=picture).status_code == 422  # results stay as they were
    assert listing(client)["total"] == 2
    assert client.delete("/api/together").json()["events"][0]["photos"] == 3


def test_a_broken_download_can_resume(monkeypatch):
    sent = {}

    def upstream(request):
        sent.update(request.headers)
        return httpx.Response(206, content=b"rest", headers={
            "content-range": "bytes 5-8/9", "accept-ranges": "bytes", "etag": 'W/"9"',
            "last-modified": "Mon, 01 Dec 2025 10:00:00 GMT", "set-cookie": "private=1"})

    real = httpx.Client
    monkeypatch.setattr(main.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(upstream), **kw))
    monkeypatch.setattr(main, "api_key", lambda: "k")

    class Request:
        headers = {"range": "bytes=5-", "if-range": "Mon, 01 Dec 2025 10:00:00 GMT", "cookie": "sid=x"}

    res = main.proxy("/x", Request(), "C1.MP4")
    assert sent["range"] == "bytes=5-" and sent["if-range"] and "cookie" not in sent
    assert res.status_code == 206 and res.headers["last-modified"] and res.headers["etag"]
    assert res.headers["content-range"] == "bytes 5-8/9" and "set-cookie" not in res.headers


def test_owner_page_is_for_this_computer_only():
    assert TestClient(admin.app, base_url="http://evil.example").get("/api/setup").status_code == 403
    assert TestClient(main.app).get("/api/setup").status_code == 404


def test_downloads_are_logged_without_the_selfie(client):
    enter(client)
    selfie(client)
    client.get(f"/media/{IDS['alice']}/download")
    actions = [r[0] for r in store.run("SELECT action FROM activity")]
    assert actions == ["entered", "searched", "downloaded"]


def test_scanner_skips_bad_files_but_keeps_unreachable_ones(tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in ("damaged", "busy", "fine")}
    for path in paths.values():
        path.write_bytes(b"x")
    rows = [(name, "IMAGE", str(path)) for name, path in paths.items()] + [("unplugged", "IMAGE", str(tmp_path / "no"))]

    class Library:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, _):
            return type("Rows", (), {"fetchall": lambda _: rows})()

    def process(asset, kind, path):
        if asset == "busy":
            raise engine.Unavailable("later")
        if asset == "damaged":
            raise OSError("broken file")
        store.save_asset(asset, engine.NAME, [], 1)

    store.run("DELETE FROM done")
    monkeypatch.setattr(indexer.psycopg, "connect", lambda *_: Library())
    monkeypatch.setattr(indexer, "process", process)
    assert indexer.one_pass() == 2
    assert dict(store.run("SELECT asset, ok FROM done")) == {"damaged": 0, "fine": 1}


def test_long_videos_get_a_zoomed_search_and_old_results_are_redone(tmp_path, monkeypatch):
    import io

    from PIL import Image

    picture = io.BytesIO()
    Image.new("RGB", (640, 360)).save(picture, "JPEG")
    frame = tmp_path / "0001.jpg"
    frame.write_bytes(picture.getvalue())
    calls = []
    monkeypatch.setattr(engine, "faces", lambda image: calls.append(image) or [])
    monkeypatch.setattr(indexer, "video_frames", lambda path, folder: [frame] * 4)
    indexer.video_faces("short.mp4")
    assert len(calls) == 4
    calls.clear()
    monkeypatch.setattr(indexer, "video_frames", lambda path, folder: [frame] * 40)
    indexer.video_faces("dance.mp4")
    assert len(calls) == 40 + 20 * 4

    store.run("DELETE FROM progress WHERE key='scan'")
    store.run("DELETE FROM done")
    store.save_asset("v", engine.NAME, [], None)
    store.save_asset("p", engine.NAME, [], 1)
    assets = [("v", "VIDEO", ""), ("p", "IMAGE", "")]
    indexer.recheck_old_videos(assets)
    assert [r[0] for r in store.run("SELECT asset FROM done")] == ["p"]
    store.save_asset("v", engine.NAME, [], None)
    indexer.recheck_old_videos(assets)  # only once per upgrade
    assert len(store.run("SELECT asset FROM done")) == 2


def test_largest_videos_are_searched_first(tmp_path):
    for name, size in (("small", 1), ("big", 9), ("photo", 99)):
        (tmp_path / name).write_bytes(b"x" * size)
    todo = [(n, "IMAGE" if n == "photo" else "VIDEO", str(tmp_path / n)) for n in ("photo", "small", "big", "gone")]
    assert [a[0] for a in indexer.queue(todo)] == ["big", "small", "gone", "photo"]


def test_chosen_events_are_searched_first(tmp_path, monkeypatch):
    for name, size in (("haldi", 9), ("sangeeth", 1), ("wedding", 99)):
        (tmp_path / name).write_bytes(b"x" * size)
    monkeypatch.setattr(faces, "event_of", lambda path: path.rsplit("/", 1)[-1])
    store.save_settings({"first": ["Sangeeth", "Haldi"]})
    todo = [(n, "VIDEO", str(tmp_path / n), None) for n in ("wedding", "haldi", "sangeeth")]
    assert [a[0] for a in indexer.queue(todo)] == ["sangeeth", "haldi", "wedding"]
    store.SETTINGS.unlink()


def test_video_search_can_be_limited_to_one_event(monkeypatch):
    monkeypatch.setattr(faces, "event_of", lambda path: path)
    store.save_settings({"videos_only": ["Sangeeth"]})
    assert indexer.wanted("VIDEO", "02_2_Sangeeth") and not indexer.wanted("VIDEO", "05_Wedding")
    assert indexer.wanted("IMAGE", "05_Wedding")
    owner = TestClient(admin.app, base_url="http://localhost:8081")
    assert owner.get("/api/status").json()["progress"]["VIDEO"]["total"] == 0
    keep = {"gallery": "G", "passcode": "testpass123", "threshold": 0.5, "folders": {}}
    assert owner.post("/api/setup", json=keep).status_code == 200
    assert store.settings()["videos_only"] == ["Sangeeth"]
    store.SETTINGS.unlink()


def test_video_scanner_reads_past_the_first_frame(tmp_path, monkeypatch):
    import subprocess

    import imageio_ffmpeg

    clip = tmp_path / "clip.mp4"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=d=12:s=320x240:r=10",
                    "-g", "10", "-pix_fmt", "yuv420p", str(clip)], check=True)
    seen = iter([[], [(ALICE, 0.1)], [(ALICE, 0.1)], [(BOB, 0.2)]])
    monkeypatch.setattr(engine, "faces", lambda frame: next(seen, []))
    found = indexer.video_faces(str(clip))
    assert len(found) == 2  # Alice once although seen twice, and Bob who appears later
