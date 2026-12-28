# Sharing over the internet

No router port forwarding is needed. A Cloudflare Tunnel makes an outbound connection from your
computer and gives guests an HTTPS address. Do **not** expose ports 2283 or 8080 on your router.

## Option A: quick link (no domain, for testing)

Set in `.env`, then run `./setup.sh`:

```bash
COMPOSE_PROFILES=quick
```

The script prints a random `https://….trycloudflare.com` address. It changes every time the tunnel
restarts and has no uptime guarantee, so use it for a trial with a few people.

## Option B: your own domain (recommended for real sharing)

Your domain must be managed by Cloudflare (the free plan is enough). Menu names in the dashboard
change from time to time.

1. In the Cloudflare dashboard, open **Zero Trust** and find **Tunnels**.
2. Create a **Cloudflared** tunnel and name it, for example `wedding`.
3. Copy the **token** (the long string in the install command).
4. Add a **public hostname**: e.g. `photos.yourdomain.com`, service type `HTTP`, URL `finder:8080`.
5. Set in `.env`:

```bash
COMPOSE_PROFILES=tunnel
TUNNEL_TOKEN='paste-the-token'
PUBLIC_URL='https://photos.yourdomain.com'
```

6. Run `./setup.sh`.

Point the hostname at `finder:8080` only. Never at `immich-server`.

## Optional: email one-time code

For stronger protection, add a **Cloudflare Access** application on the same hostname and allow only
your guests' email addresses. Guests then receive a code by email before they see the page.
Free-plan user limits apply, so check the current number.

## A note on big videos

Cloudflare's service terms limit serving large amounts of video through its network on standard plans.
A few family downloads are a very different thing from running a video service, but read the current terms.
For hundreds of GB of video, handing out a USB drive is often the better answer.

Upload speed matters: guests download from **your** home internet connection.
