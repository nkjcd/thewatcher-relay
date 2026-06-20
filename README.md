# theWatcher yfinance relay

A tiny FastAPI service that runs `yfinance` on a clean (home/residential) IP so
[theWatcher](https://github.com/nkjcd/theWatcher) — hosted on Railway, whose
datacenter IP Yahoo blocks — can still get TSX/Canadian price history and
fundamentals. theWatcher calls this relay over a Tailscale Funnel URL.

No secrets are baked into the image; the access token is supplied at runtime.

## Run on the cube (Unraid)

Build straight from this public repo (no clone needed):

```sh
docker build -t yf-relay https://github.com/nkjcd/thewatcher-relay.git
```

Run it (use the token theWatcher gives you):

```sh
docker run -d --name yf-relay --restart unless-stopped \
  -p 8077:8077 -e RELAY_TOKEN='<YOUR_TOKEN>' yf-relay
```

Verify locally (should return JSON with daily closes, incl. TSX `.TO` names):

```sh
curl -s -H "X-Relay-Token: <YOUR_TOKEN>" "http://localhost:8077/daily?symbol=SHOP.TO" | head -c 300
```

## Expose via Tailscale Funnel

1. Install **Tailscale** from Unraid Community Apps and sign in.
2. In the Tailscale admin console, enable **HTTPS certificates** and **Funnel**
   for this machine.
3. Funnel the relay's port:

   ```sh
   tailscale funnel 8077
   ```

   It prints a public URL like `https://cube63697.<your-tailnet>.ts.net`.

4. Give that URL + the token to theWatcher (set `RELAY_URL` and `RELAY_TOKEN`).

## Endpoints

- `GET /health`
- `GET /daily?symbol=SHOP.TO` → `{symbol, points:[{date, close}]}` (full daily history)
- `GET /fundamentals?symbol=SHOP.TO` → revenue history + key fundamentals

All except `/health` require the `X-Relay-Token` header.
