# Troubleshooting

## Every photo disappeared, or "Bad file descriptor"

Docker lost its connection to your drive, often after the drive was unplugged or the computer slept. Your files are
not touched. Quit Docker Desktop, check that the drive opens, start Docker again and run `./photos.sh start`. The
next scan brings the photos back; it can take a while for a large library.

Start with `docker compose ps` and `docker compose logs <service>`.

| Problem | Likely cause and fix |
|---|---|
| `bind source path does not exist` | Drive unplugged or renamed. Fix `PHOTOS_PATH` in `.env` |
| macOS: `bind source path does not exist` or `mkdir /host_mnt/Volumes/...: file exists`, though Terminal can read the folder | Seen with an exFAT drive on Docker VMM. In Docker Desktop → Settings → General, set the Virtual Machine Manager to **Apple Virtualization framework** with **VirtioFS**, apply, and retry |
| Docker cannot read `/Volumes/...` | Add it in Docker Desktop → Settings → Resources → File sharing. On macOS also allow Docker access to removable volumes |
| Immich restarts repeatedly | Give Docker more memory |
| "No matches" for everyone | Face jobs still running, or model not downloaded. Check `docker compose logs immich-machine-learning` |
| "Face search is not ready" after you fixed the internet | The model service remembers a failed load: `docker compose restart immich-machine-learning` |
| First selfie is very slow | The model is loading. Try again |
| "Too many tries" | Wait 10 minutes, or `docker compose restart finder` |
| "Please enter the passcode again" | The app restarted; sessions are not saved |
| "Could not read that file" | The drive disconnected. Reconnect, then `docker compose restart` |
| Guests cannot open the link | Computer asleep, or check `docker compose logs cloudflared quicktunnel` |
| Some photos never appear | Unsupported format, or the face is too small or turned away |
| Changed `FACE_MODEL` in Immich | Set the same model for `finder`; embeddings from different models do not compare |
