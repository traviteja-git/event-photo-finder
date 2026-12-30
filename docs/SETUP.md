# Setup, step by step

## 1. Before you start

- Install [Docker Desktop](https://docs.docker.com/get-docker/) and open it.
  On Windows, install WSL2 and run everything inside it.
- In Docker Desktop → Settings → Resources, give Docker at least **8 GB** of memory if your machine has it.
- Keep free space on the internal disk for thumbnails, previews and models.
  As a rough guess, allow 15 GB for 10,000 photos.
- Plug in the drive. On macOS it appears under `/Volumes/`. If Docker cannot see it, add it under
  Settings → Resources → File sharing.

## 2. Run the setup

```bash
git clone https://github.com/traviteja-git/event-photo-finder.git
cd event-photo-finder
./setup.sh
```

| Question | Example |
|---|---|
| Folder with your photos | `/Volumes/MyDrive/Photos` (drag the folder into the terminal) |
| Gallery name | `Priya & Arjun` or `Annual Day 2026` |
| Passcode | Press Enter for a random one |
| How should guests reach it | `local` for the first run |

The first run downloads several GB of Docker images, so give it time.

## 3. Wait for face detection

Open http://localhost:2283 and log in with `ADMIN_EMAIL` and `ADMIN_PASSWORD` from the `.env` file.
Go to **Administration → Job Queues**. Wait until thumbnail generation, face detection and
facial recognition are all at zero. How long this takes depends on your computer and the number of photos.

> The face model is downloaded the first time it is needed, so you need internet for this step.

When it finishes, open **Administration → Job Queues** and run **Facial Recognition** for *missing* items once more.
This picks up faces that were too early to be grouped.

> **Event tabs** come from the folders directly inside your photo folder, such as `01_Engagement`
> and `02_Haldi`. Files that are not in a folder appear under **Others**.
> Leading numbers set the tab order and are hidden: `02_Haldi` is shown as **Haldi**.

**Videos kept in a separate folder?** List them in `event-map.txt`, one `folder = event` per line,
so they appear under the right tab. See `event-map.example.txt`, then run `./setup.sh` again.

## 4. Test with your own face

Open http://localhost:8080, enter the passcode, take a selfie.

| You see | Change in `.env` |
|---|---|
| Other people's photos | `MATCH_THRESHOLD=0.4` |
| Many of your photos missing | `MATCH_THRESHOLD=0.6` |

Apply changes with `./setup.sh` again.

## 5. Show some items to everyone (optional)

Videos in your photo folder are searched by face automatically. To also show certain items to every matched
guest, such as the edited highlight video or family portraits, create an album in the admin UI, add them, then set:

```bash
SHARED_ALBUMS='Highlights,Family portraits'
```

Run `./setup.sh` again. Album names must match exactly.

## 6. Share it

Follow [CLOUDFLARE.md](CLOUDFLARE.md), then send guests something like:

> Our photos are ready! Open https://photos.example.com, enter the passcode `……`,
> take a selfie and download yours. Available until 15 January.

## 7. Keep the computer awake

- macOS: keep it plugged in with the lid open. `./photos.sh start` stops it sleeping.
- Linux: disable automatic suspend.
- Windows: set sleep to *Never* while plugged in.

## 8. Stop, restart, remove

```bash
docker compose down        # stop sharing (keeps the face index)
./setup.sh                 # start again
docker compose down -v && rm -rf data .env   # remove everything this tool created
```

Run stop commands **before** unplugging the drive. None of these touch your original photos.

## Every day

```bash
./photos.sh start    # start everything; on a Mac it also stops the computer sleeping
./photos.sh status   # what is running, the guest link, indexing progress
./photos.sh stop     # stop; settings and index are kept
```

On a Mac you can double-click `Start.command`, `Status.command` and `Stop.command` instead. On the very first
start they ask for your photo folder in a window. Docker Desktop must already be installed and running.

## Your page: http://localhost:8081

Opens only on the computer running the gallery. Change the gallery name, passcode and match strictness, move
folders under events or hide them, watch indexing and see who searched and downloaded. Changing the photo
folder itself still means editing `PHOTOS_PATH` in `.env` and running `./setup.sh`.

Camera preview pictures (the `THMBNL` folders video cameras create) are left out automatically.

**Cinematic clips:** if one camera's files follow a pattern (`C0001.MP4`, `C0002.MP4` …), enter `C` under
"Cinematic videos" on your page. Guests then get Photos, Videos and Cinematic in each event.

## Videos buffer or stutter

Camera files are large, often several GB each. Make small 720p copies for watching; **Download** still gives the
original:

```bash
./photos.sh smooth Sangeeth   # only events with this word in their name
./photos.sh smooth            # every video
```

It shows how many there are and the most space they can take, then asks before starting. Copies are kept in
`data/library` on this computer. Making them takes hours for a large library and slows face search meanwhile.
Run the command again and answer `n` to see how many are
ready. Videos that are already light never get a copy, so they stay counted as "without a copy".

## Looking inside videos

The `indexer` service takes about one frame every few seconds from each video and records the faces it sees.
Clips over a minute, such as dances, are also searched in zoomed sections to catch small faces.
On a large library this takes many hours; it can be stopped and resumes where it left off. Until a video has
been processed, only its cover frame is matched.

## Using the gallery commercially

Immich's face model is licensed for non-commercial research only. Set `FACE_ENGINE=opencv` in `.env` and run
`./setup.sh` to use OpenCV's YuNet (MIT) and SFace (Apache-2.0) instead. Photos and videos are indexed again,
accuracy may differ, so test it on your own pictures. Check the licences yourself, including for the data the
models were trained on; this is not legal advice.

## Two functions in one folder

On your page, under **Split an event by time**, pick the event, choose the time the second function starts and
name both parts. It uses the time each file was taken, so check that the camera clocks were right. If a video
camera recorded wrong times but the files show the right "Modified" time, add `"fileTime": 5.5` (your UTC offset)
to that split with this command, changing `My Event` to the folder you split:

```bash
docker compose exec -T admin python - <<'PY'
from app import store
s = store.settings()
s["splits"]["My Event"]["fileTime"] = 5.5
store.save_settings(s)
PY
```
