# Privacy and security

## What is protected

| Risk | What the project does |
|---|---|
| Strangers finding the link | Passcode (8+ characters), limited attempts per address, `noindex` headers |
| Guest opening other people's files | Each session can fetch only the files its selfie matched |
| Originals being changed or deleted | Drive mounted read-only |
| Attacks on Immich | Not reachable from the tunnel; bound to `127.0.0.1` |
| Database damage from the public app | It logs in with a role that can only read five tables |
| Selfies being stored | Held in memory for the search, never written by this app |

## What is NOT protected

- **Impersonation.** Anyone with the passcode can search with a photo of someone else.
  There is no liveness check. Use Cloudflare Access if this matters.
- **Shared albums** are visible to every guest whose selfie matches at least one photo.
- **Wrong matches** can show a guest a lookalike's photos, often a sibling's.
- Traffic passes through Cloudflare, which terminates HTTPS.
- The `finder` app holds an Immich API key that can view and download any of your assets.
  Its own checks decide what each guest gets.

## Be fair to your guests

Face data is personal data (in India, see the Digital Personal Data Protection Act, 2023).

- Tell guests the gallery uses face matching.
- Remove someone's photos from the gallery if they ask (archive them in Immich).
- Take it offline after a set date.
- Delete the face index when finished: `docker compose down -v && rm -rf data`

## Keep secrets out of Git

`.env` holds your passwords and tunnel token. It is in `.gitignore`. Never commit it, and never commit photos.

## Reporting a problem

Please report security problems privately through GitHub's **Security → Report a vulnerability**,
if enabled on the repository, rather than in a public issue.

## What the app records

- **Activity:** time, the name a guest typed (optional, not verified), searches and downloads. Kept on your
  computer; clear it from your page. Tell guests, as the selfie page does.
- **Faces inside videos** (and in photos with `FACE_ENGINE=opencv`): stored as numbers in the app's own volume.
  `docker compose down -v` deletes them with everything else the app created. Your originals are not touched.
- **Selfies:** never stored.

The owner page has no password. It is published on `127.0.0.1` only and is not on the tunnel's network, so
anyone who can use your computer can use it. Do not add it to your Cloudflare tunnel.
