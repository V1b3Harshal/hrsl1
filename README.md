# NewSource Stream Extraction API

Turnkey backend server that extracts direct M3U8 streaming links, audio tracks, and subtitles reverse-engineered from NetMirror / CNC Verse Mobile (`com.horis.cncversemobile`).

---

## 1. Supported Providers

| Code | Platform | Base Endpoint |
|---|---|---|
| `nf` / `netflix` | Netflix Mirror | `/mobile/search.php`, `/mobile/post.php`, `/mobile/playlist.php` |
| `pv` / `prime` | Prime Video Mirror | `/mobile/pv/search.php`, `/mobile/pv/post.php`, `/mobile/pv/playlist.php` |
| `hs` / `hotstar` | Hotstar Mirror | `/mobile/hs/search.php`, `/mobile/hs/post.php`, `/mobile/hs/playlist.php` |
| `dp` / `disney` | Disney+ Mirror | `/mobile/hs/search.php`, `/mobile/hs/post.php`, `/mobile/hs/playlist.php` |

---

## 2. Architecture & How It Works Under The Hood

1. **Verification & Token Handshake**:
   - Hits `GET https://net52.cc/mobile/home?app=1` with `User-Agent` and `X-Requested-With: app.netmirror.netmirrornew`.
   - Extracts the HTML `body` attribute `data-addhash="<hash1>::<hash2>::<timestamp>::ni"`.
   - Fires a background ping to `https://userver.net52.cc/?hee5=<addhash>&a=y&t=<rand>`.
   - Polls `POST https://net52.cc/mobile/verify2.php` with `verify=<addhash>` at 7s intervals until the server returns `{"c":"y","statusup":"All Done"}`.
   - Saves the issued `t_hash_t` session cookie (`<server_hash>::<subhash>::<expiry_ts>::ni::m`).
   - Cookie is valid for ~15 hours and cached automatically in memory and `/tmp/newsource_cookie.json`.

2. **Stream URL Resolution**:
   - Sends `GET https://net52.cc/mobile[/{ott}]/playlist.php?id=<ep_id>&t=<title>&tm=<now>` with cookie `t_hash_t=<cookie>; ott=<code_id>; hd=on`.
   - Returns stream links (Auto, 1080p, 720p) and multi-audio tracks.
   - Video segments are standard MPEG-TS byte streams disguised with `.woff2` extension to bypass ISP / firewall blocks.
   - Requires `Referer: https://net52.cc/` to stream. The built-in proxy `/api/proxy/m3u8` rewrites streams on-the-fly so players like VLC, browser `<video>`, and web apps can play directly without custom headers.

---

## 3. Free-Tier Deployment Options

### Recommended Option: Render (Free Web Service)
- **Why Render is best**: The verification handshake requires ~35s of polling. Once solved, the cookie remains valid for 15 hours. Render runs a persistent container where the cookie stays warm in memory. Subsequent API calls resolve in `<200ms`.
- **How to deploy to Render**:
  1. Push this folder to a GitHub repository.
  2. Create a new **Web Service** on [render.com](https://render.com).
  3. Connect your repository.
  4. Render automatically detects `render.yaml` or set:
     - **Build Command**: `pip install -r requirements.txt`
     - **Start Command**: `uvicorn app:app --host 0.0.0.0 --port $PORT`
     - **Plan**: Free

### Option 2: Koyeb / Hugging Face Spaces (100% Free Container)
- **Koyeb**: Connect GitHub -> Select Docker or Python -> Port 8000.
- **Hugging Face Spaces**: Select Docker SDK or Gradio/FastAPI -> Port 7860 -> 100% free perpetual container.

### Option 3: Railway
- Includes `$5` trial credit. Connect GitHub, uses `railway.json` and starts automatically.

### Option 4: Vercel / Cloudflare Workers (Serverless Caveats)
- **Vercel**: `vercel.json` and `api/index.py` are included. Note that the initial cold-start cookie handshake takes ~35s; Hobby plan has a 10s default execution timeout (can be raised to 60s in `vercel.json` if on modern runtime).
- **Cloudflare Workers**: Workers free has a 30s CPU/wall-clock limit. If deploying on Workers, run a Cron trigger to refresh the `t_hash_t` cookie into Cloudflare KV/D1 every 4 hours rather than solving it inside user request threads.

---

## 4. API Endpoints

### 1. Search Catalog
```bash
GET /api/search?q=Stranger+Things&ott=nf
```
Response:
```json
{
  "success": true,
  "query": "Stranger Things",
  "ott": "nf",
  "count": 7,
  "results": [
    { "id": "80057281", "t": "Stranger Things" },
    { "id": "81398721", "t": "Stranger Things: Tales '85" }
  ]
}
```

### 2. Series / Movie Details & Episodes
```bash
GET /api/post?id=80057281&ott=nf
```

### 3. Get Direct & Proxied M3U8 Stream Links
```bash
GET /api/streams?id=81599029&title=Crawl&ott=nf
```
Response:
```json
{
  "success": true,
  "ott": "nf",
  "data": {
    "id": "81599029",
    "title": "Crawl",
    "sources": [
      {
        "label": "Auto",
        "url": "https://net52.cc/mobile/hls/81599029.m3u8?in=...",
        "proxied_url": "https://your-server.onrender.com/api/proxy/m3u8?url=https%3A//net52.cc/mobile/hls/81599029.m3u8...",
        "headers": { "Referer": "https://net52.cc/mobile/home?app=1" }
      }
    ],
    "tracks": [
      { "kind": "subtitles", "label": "English", "url": "https://net52.cc/mobile/subs/..." }
    ]
  }
}
```

### 4. Check & Refresh Cookie
```bash
GET /api/cookie
GET /api/cookie?refresh=true
```
