# Event Photo Finder

**Guests open a link, take a selfie, and download the photos they are in.**
Your photos stay on your own hard disk. Nothing is uploaded to a photo service.

For weddings, birthdays, reunions and office events. Built for the classic problem: a hard disk full of photos and 60 people asking for "my pics" on WhatsApp.

```
Guest's phone ──HTTPS──> Cloudflare Tunnel ──> finder (selfie page)
                                                 │  private Docker network
                                                 ├─> Immich (face detection, thumbnails)
                                                 ├─> Postgres + pgvector (face matching)
                                                 └─> your hard disk (read-only)
```

## Quick start

You need [Docker Desktop](https://docs.docker.com/get-docker/), about 8 GB of RAM for Docker,
some free space on the computer's internal disk, and your drive plugged in.

```bash
git clone https://github.com/traviteja-git/event-photo-finder.git
cd event-photo-finder
./setup.sh
```

The script asks for your photo folder, a gallery name, a guest passcode and how to share it.
Choose `local` first, open http://localhost:8080, and try your own selfie.

Full walkthrough for non-engineers: **[docs/SETUP.md](docs/SETUP.md)**

## What you get

| | |
|---|---|
| Selfie search | Guests see only the photos and videos their face matched |
| Together | After your selfie, add one more person to see only the photos and videos with both of you |
| Events | One tab for each top-level folder; map other folders to events, hide folders, or split one folder by time |
| Videos | Finds faces inside videos, not only on the cover frame |
| Cinematic clips | Optional third list beside Photos and Videos, chosen by file name (for example `C0001.MP4`) |
| Best first | Close-up and small-group shots come first, and burst shots are grouped |
| Preview | Full screen, position counter, swipe on a phone, arrow keys on a computer |
| Smooth playback | `./photos.sh smooth` makes small viewing copies of heavy videos |
| Downloads | Single files, up to 10 at once to a phone, or ZIPs of up to 200 photos each |
| Languages | English and Telugu |
| Owner page | `http://localhost:8081`: name, passcode, events, progress, who searched and downloaded |
| Daily use | `./photos.sh start`, `stop`, `status`, or double-click `Start.command` on a Mac |
| Shared albums | Items in an album named in `SHARED_ALBUMS` are shown to every matched guest |
| Face model | Immich's (non-commercial) by default; `FACE_ENGINE=opencv` uses MIT and Apache-2.0 models |
| Originals | Mounted **read-only**. The app cannot change or delete them |
| Exposure | Only the selfie page is public. Immich, the owner page and the database are not |
| Cost | Free and open source. A permanent link needs your own domain |

## Know the limits before you share

- A selfie is **not proof of identity**. Someone who has the passcode and a clear photo of another guest
  could search with it. Share the passcode only with invited people, and stop the app when you are done.
- Matching is good, not perfect: side profiles, small faces and young children get missed, more so in videos.
- Searching inside a large video library takes many hours, often more than a day. Photos are ready much sooner.
- Large camera videos stutter over the internet until you make viewing copies with `./photos.sh smooth`.
- Your computer must stay **on, awake and connected** to the drive while people use it.

## Documentation

- [Setup, step by step](docs/SETUP.md)
- [Sharing over the internet](docs/CLOUDFLARE.md)
- [Privacy and security](docs/SECURITY.md)
- [How it works](docs/ARCHITECTURE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Contributing](CONTRIBUTING.md)

## Credits and licence

The heavy lifting is done by [Immich](https://immich.app) (AGPL-3.0), run unmodified from its official images.
The code in this repository is [MIT](LICENSE).

Immich's default face model (`buffalo_l`, from InsightFace) is published for
**non-commercial research use**. Check its terms before using this for paid work such as a photography business.

## Author

[Raviteja Tholupunoori](https://traviteja.com)
