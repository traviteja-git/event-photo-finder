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

## 5. Add videos and group shots

In the admin UI, create an album (for example `Wedding videos`), add the videos, then set:

```bash
SHARED_ALBUMS='Wedding videos,Family portraits'
```

Run `./setup.sh` again. Album names must match exactly.

## 6. Share it

Follow [CLOUDFLARE.md](CLOUDFLARE.md), then send guests something like:

> Our photos are ready! Open https://photos.example.com, enter the passcode `……`,
> take a selfie and download yours. Available until 15 January.

## 7. Keep the computer awake

- macOS: keep it plugged in, lid open, and run `caffeinate -dims` in a terminal.
- Linux: disable automatic suspend.
- Windows: set sleep to *Never* while plugged in.

## 8. Stop, restart, remove

```bash
docker compose down        # stop sharing (keeps the face index)
./setup.sh                 # start again
docker compose down -v && rm -rf data .env   # remove everything this tool created
```

Run stop commands **before** unplugging the drive. None of these touch your original photos.
