import os, time, threading
import logging
from typing import Optional
from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, HTMLResponse

from core.engine import NetMirrorEngine, APP_UA, STREAM_UA
from core.proxy import proxy_m3u8, proxy_segment

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("newsource.server")

app = FastAPI(
    title="NewSource Stream Extraction API",
    description="Universal API for streaming links reverse-engineered from NetMirror / CNC Verse Mobile",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

engine = NetMirrorEngine(cache_file="/tmp/newsource_cookie.json")
def _clean_id(raw_id: str) -> str:
    raw = (raw_id or "").strip()
    if raw.startswith("{"):
        try:
            import json
            data = json.loads(raw)
            return str(data.get("id") or raw)
        except Exception:
            import re
            m = re.search(r'"id"\s*:\s*["\']?([^"\'}]+)["\']?', raw)
            if m:
                return m.group(1).strip()
    if "|" in raw:
        raw = raw.split("|")[0].strip()
    if "/" in raw:
        raw = raw.split("/")[-1].strip()
    return raw

def _keepalive_loop():
    while True:
        try:
            time.sleep(600)
            now = time.time()
            if not engine.cookie_value or (now - engine.cookie_timestamp > 21600):
                logger.info("Background keepalive: refreshing net52 cookie...")
                engine.get_valid_cookie(force_refresh=True)
        except Exception as e:
            logger.warning(f"Background keepalive error: {e}")

@app.on_event("startup")
def on_startup():
    t = threading.Thread(target=_keepalive_loop, daemon=True)
    t.start()

@app.api_route("/ping", methods=["GET", "HEAD"])
def ping():
    return {"status": "ok", "uptime_keepalive": True}
@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    return {"status": "healthy", "service": "Render HRSL Backend"}




@app.api_route("/", methods=["GET", "HEAD"])
def index():
    return {
        "status": "online",
        "service": "NewSource Stream Engine",
        "endpoints": {
            "search": "/api/search?q={query}&ott={nf|hs|pv|dp}",
            "post": "/api/post?id={id}&ott={nf|hs|pv|dp}",
            "episodes": "/api/episodes?s={season_id}&series={series_id}&page={1}&ott={nf|hs|pv|dp}",
            "streams": "/api/streams?id={id}&title={title}&ott={nf|hs|pv|dp}",
            "cookie_status": "/api/cookie"
        },
        "supported_providers": {
            "nf / netflix": "Netflix Mirror",
            "hs / hotstar": "Hotstar Mirror",
            "pv / prime": "Prime Video Mirror",
            "dp / disney": "Disney+ Mirror"
        }
    }

@app.get("/api/cookie")
def cookie_status(refresh: bool = False):
    try:
        cookie = engine.get_valid_cookie(force_refresh=refresh)
        return {
            "success": True,
            "cookie_present": bool(cookie),
            "cookie_timestamp": engine.cookie_timestamp,
            "cookie_snippet": cookie[:32] + "..." if cookie else None
        }
    except Exception as e:
        logger.exception("Cookie error")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/search")
def search_media(
    q: str = Query(..., description="Query title to search"),
    ott: str = Query("nf", description="OTT platform: nf, hs, pv, dp")
):
    try:
        results = engine.search(query=q, ott=ott)
        return {
            "success": True,
            "query": q,
            "ott": ott,
            "count": len(results),
            "results": results
        }
    except Exception as e:
        logger.exception("Search error")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/post")
def post_details(
    id: str = Query(..., description="Post or Series ID"),
    ott: str = Query("nf", description="OTT platform: nf, hs, pv, dp")
):
    try:
        details = engine.get_post(post_id=_clean_id(id), ott=ott)
        if not details:
            raise HTTPException(status_code=404, detail="Media post not found")
        return {
            "success": True,
            "ott": ott,
            "data": details
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Post detail error")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/episodes")
def episodes_list(
    s: str = Query(..., description="Season code or ID"),
    series: str = Query(..., description="Series ID"),
    page: int = Query(1, description="Page number"),
    ott: str = Query("nf", description="OTT platform: nf, hs, pv, dp")
):
    try:
        episodes = engine.get_episodes(series_id=_clean_id(series), s=_clean_id(s), page=page, ott=ott)
        return {
            "success": True,
            "ott": ott,
            "data": episodes
        }
    except Exception as e:
        logger.exception("Episodes error")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/streams")
def stream_links(
    request: Request,
    id: str = Query(..., description="Episode ID or Movie Post ID"),
    title: str = Query("", description="Title of the media (optional)"),
    ott: str = Query("nf", description="OTT platform: nf, hs, pv, dp")
):
    try:
        clean_item_id = _clean_id(id)
        res = engine.get_streams(post_id=clean_item_id, item_id=clean_item_id, title=title, ott=ott)
        if not res or "error" in res or not res.get("sources"):
            return JSONResponse(status_code=404, content=res or {"error": "No streams found"})
        base_url = str(request.base_url).rstrip("/")

        # Add proxied play URLs for seamless direct playback in VLC / MPV / browser players
        for s in res.get("sources", []):
            raw_url = s.get("url", "")
            if raw_url:
                from urllib.parse import quote
                s["proxied_url"] = f"{base_url}/api/proxy/m3u8?url={quote(raw_url)}"

        return {
            "success": True,
            "ott": ott,
            "data": res
        }
    except Exception as e:
        logger.exception("Stream link error")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/proxy/m3u8")
def proxy_m3u8_endpoint(request: Request, url: str = Query(...)):
    base_url = str(request.base_url).rstrip("/")
    return proxy_m3u8(target_url=url, base_server_url=base_url)

@app.get("/api/proxy/ts")
def proxy_segment_endpoint(request: Request, url: str = Query(...)):
    return proxy_segment(target_url=url, request=request)

@app.get("/api/debug/probe")
def debug_probe(url: str = "https://net52.cc/mobile/home?app=1", cookie: Optional[str] = None, use_curl: bool = True):
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Linux; Android 13; Pixel 5 Build/TQ3A.230901.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/149.0.7827.91 Safari/537.36 /OS.Gatu v3.0",
            "X-Requested-With": "app.netmirror.netmirrornew"
        }
        if cookie:
            headers["Cookie"] = f"t_hash_t={cookie}; hd=on; ott=nf"
            headers["Referer"] = "https://net52.cc/mobile/home?app=1"

        if use_curl:
            from curl_cffi import requests as cf_requests
            r = cf_requests.get(url, headers=headers, impersonate="chrome124", timeout=15)
        else:
            import requests
            r = requests.get(url, headers=headers, timeout=15)

        return {
            "status": r.status_code,
            "headers": dict(r.headers),
            "body_snippet": r.text[:500]
        }
    except Exception as e:
        return {"error": str(e)}
@app.get("/api/debug/matrix")
def debug_matrix(url: str = Query("https://net52.cc/mobile/home?app=1"), cookie: Optional[str] = None):
    """Probe which UA / TLS-fingerprint combination Cloudflare accepts from this egress IP."""
    import re as _re
    from curl_cffi import requests as cf_requests

    uas = {
        "app_android12": APP_UA,
        "stream_android13": STREAM_UA,
        "chrome_win124": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "firefox_win136": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0",
        "none": None,
    }
    combos = [
        ("app_android12", "chrome124"),
        ("app_android12", None),
        ("stream_android13", "chrome124"),
        ("chrome_win124", "chrome124"),
        ("chrome_win124", "chrome131"),
        ("firefox_win136", "firefox133"),
        ("chrome_win124", None),
        ("none", "chrome124"),
    ]
    markers = ["Just a moment", "challenges.cloudflare.com", "turnstile", "cf-chl",
               "challenge-platform", "sitekey", "cf_chl_opt", "Ray ID"]

    headers_base = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}

    results = []
    for ua_key, imp in combos:
        headers = dict(headers_base)
        headers["X-Requested-With"] = "app.netmirror.netmirrornew"
        if uas[ua_key]:
            headers["User-Agent"] = uas[ua_key]
        if cookie:
            headers["Cookie"] = f"t_hash_t={cookie}; hd=on; ott=nf"
            headers["Referer"] = "https://net52.cc/mobile/home?app=1"

        entry = {"ua": ua_key, "impersonate": imp}
        try:
            kwargs = {"headers": headers, "timeout": 25}
            if imp:
                kwargs["impersonate"] = imp
            r = cf_requests.get(url, **kwargs)
            text = r.text or ""
            title = _re.search(r"<title[^>]*>(.*?)</title>", text, _re.S | _re.I)
            entry.update({
                "status": r.status_code,
                "cf_mitigated": r.headers.get("cf-mitigated"),
                "server": r.headers.get("server"),
                "cf_ray": r.headers.get("cf-ray"),
                "len": len(text),
                "title": title.group(1).strip() if title else None,
                "markers": [m for m in markers if m.lower() in text.lower()],
            })
        except Exception as e:
            entry["error"] = f"{type(e).__name__}: {e}"
        results.append(entry)

    try:
        import requests as _rq
        entry_ip = _rq.get("https://api.ipify.org", timeout=10).text.strip()
    except Exception as e:
        entry_ip = f"error: {e}"

    return {"url": url, "egress_ip": entry_ip, "probe": results}

@app.post("/api/cookie/sync")
def sync_cookie(payload: dict):
    cookie = payload.get("cookie")
    if not cookie:
        raise HTTPException(status_code=400, detail="Missing cookie in payload")
    engine._save_cached_cookie(cookie)
    return {"success": True, "saved_cookie": cookie[:30] + "..."}
