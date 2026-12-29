# How it works

## Services

| Service | Job | Network |
|---|---|---|
| `immich-server` | Scans the drive, makes thumbnails, groups faces | private |
| `immich-machine-learning` | Face detection and 512-number face embeddings | private |
| `database` | Postgres with vector search | private |
| `redis` | Immich job queue | private |
| `finder` | The selfie page (FastAPI) | private + public |
| `cloudflared` / `quicktunnel` | Public HTTPS address | public only |

## A selfie search

1. `finder` sends the selfie to Immich's ML service and gets one embedding back.
2. It finds indexed faces within `MATCH_THRESHOLD` cosine distance of that embedding.
3. It expands to every photo in the same face groups, which catches side angles the selfie alone would miss.
4. It adds the `SHARED_ALBUMS`, and remembers this list for the guest's session.
5. The page shows 60 items at a time, grouped by the top-level folder each file is in.
6. Every thumbnail and download is checked against that list, then streamed from Immich.

If nothing matches, the guest gets nothing, shared albums included.

## Setup automation (`finder/app/bootstrap.py`)

Creates the Immich admin, turns off jobs that are not needed (video transcoding, smart search, OCR,
duplicate detection, maps), creates a view/download-only API key, creates the read-only database role,
adds `/photos` as an external library and starts a scan. It is safe to run again.

## Upgrading Immich

The image version is pinned (`IMMICH_VERSION`). `finder` reads Immich's database directly, and Immich
does not promise a stable schema. Before changing the version, check the tables used in
`finder/app/faces.py`, then repeat the selfie test.

## Services from the same image

| Service | Job | Network |
|---|---|---|
| `finder` | Guest page. The only thing the tunnel can reach | backend, public |
| `admin` | Owner page on 127.0.0.1:8081 | backend |
| `indexer` | Faces inside videos, fingerprints for similar shots | backend |

They share the `finder-state` volume: `settings.json` (owner changes) and `index.db` (SQLite: faces,
fingerprints, activity). Immich's database stays read-only for all three.
