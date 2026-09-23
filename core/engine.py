import os
import re
import time
import random
import logging
import threading
from urllib.parse import quote, urlparse
from typing import Optional, Dict, Any, List

try:
    from curl_cffi import requests as cf_requests
except ImportError:
    cf_requests = None

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger("newsource.engine")

BASE_URL = "https://net52.cc"
USERVER_URL = "https://userver.net52.cc"

# Optional upstream proxy for the Cloudflare-protected API hosts only.
# Datacenter egress IPs (Render free tier) are challenged by Cloudflare Bot
# Management on net52.cc, so those calls may need a residential exit node.
# Video/CDN traffic (freecdn*.top) is NOT proxied - it is not IP-gated.
PROXY_URL = (os.environ.get("PROXY_URL") or "").strip() or "http://gqyhirww:y09errjl3b1e@198.23.243.226:6361"
PROXY_HOSTS = ("net52.cc",)
IMPERSONATE = (os.environ.get("IMPERSONATE") or "").strip() or "chrome124"


def _proxies_for(url: str) -> Optional[Dict[str, str]]:
    """Return a requests-style proxy map when `url` targets a proxied host."""
    if not PROXY_URL or not url:
        return None
    host = (urlparse(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in PROXY_HOSTS):
        return {"http": PROXY_URL, "https": PROXY_URL}
    return None

APP_UA = "Mozilla/5.0 (Linux; Android 12; RMX2117 Build/SP1A.210812.016; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/147.0.7727.55 Mobile Safari/537.36 /OS.Gatuv3.0"
STREAM_UA = "Mozilla/5.0 (Linux; Android 13; Pixel 5 Build/TQ3A.230901.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/149.0.7827.91 Safari/537.36 /OS.Gatuv3.0"

OTT_PREFIXES = {
    "nf": "",
    "netflix": "",
    "hs": "/hs",
    "hotstar": "/hs",
    "pv": "/pv",
    "prime": "/pv",
    "dp": "/hs",
    "disney": "/hs"
}

OTT_CODES = {
    "nf": "nf",
    "netflix": "nf",
    "hs": "hs",
    "hotstar": "hs",
    "pv": "pv",
    "prime": "pv",
    "dp": "dp",
    "disney": "dp"
}

class NetMirrorEngine:
    """
    Reverse-engineered NetMirror core client with TLS fingerprint spoofing.
    Handles auto-bypass, token acquisition, search, post/metadata resolution,
    and playlist link extraction.
    """
    def __init__(self, cache_file: Optional[str] = "/tmp/newsource_cookie.json"):
        self.cache_file = cache_file
        self.lock = threading.Lock()
        self.cookie_value: Optional[str] = None
        self.cookie_timestamp: float = 0.0
        self.cookie_ttl = 54000.0  # ~15 hours in seconds
        self._load_cached_cookie()

    def _http_get(self, url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 15):
        proxies = _proxies_for(url)
        if cf_requests is not None:
            return cf_requests.get(url, headers=headers, impersonate=IMPERSONATE, proxies=proxies, timeout=timeout)
        return requests.get(url, headers=headers, proxies=proxies, timeout=timeout)

    def _http_post(self, url: str, data: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: int = 15):
        proxies = _proxies_for(url)
        if cf_requests is not None:
            return cf_requests.post(url, data=data, headers=headers, impersonate=IMPERSONATE, proxies=proxies, timeout=timeout)
        return requests.post(url, data=data, headers=headers, proxies=proxies, timeout=timeout)

    def _create_session(self):
        if cf_requests is not None:
            session = cf_requests.Session(impersonate=IMPERSONATE)
        else:
            session = requests.Session()
        # Sessions are used exclusively for net52.cc / userver.net52.cc calls.
        if PROXY_URL:
            session.proxies.update({"http": PROXY_URL, "https": PROXY_URL})
        return session

    def _load_cached_cookie(self):
        if self.cache_file and os.path.exists(self.cache_file):
            try:
                import json
                with open(self.cache_file, "r") as f:
                    data = json.load(f)
                    val = data.get("t_hash_t")
                    ts = data.get("timestamp", 0)
                    if val and (time.time() - ts) < self.cookie_ttl:
                        self.cookie_value = val
                        self.cookie_timestamp = ts
                        logger.info(f"Loaded valid cached cookie (age: {int(time.time() - ts)}s)")
            except Exception as e:
                logger.warning(f"Error loading cached cookie: {e}")

    def _save_cached_cookie(self, cookie: str):
        self.cookie_value = cookie
        self.cookie_timestamp = time.time()
        if self.cache_file:
            try:
                import json
                with open(self.cache_file, "w") as f:
                    json.dump({"t_hash_t": cookie, "timestamp": self.cookie_timestamp}, f)
            except Exception as e:
                logger.warning(f"Error saving cached cookie: {e}")

    def get_valid_cookie(self, force_refresh: bool = False) -> str:
        with self.lock:
            if not force_refresh and self.cookie_value and (time.time() - self.cookie_timestamp) < self.cookie_ttl:
                return self.cookie_value
            return self._bypass()

    def _bypass(self) -> str:
        """
        Executes mobile app verification handshake:
        1. GET /mobile/home?app=1 to extract `data-addhash`
        2. Ping https://userver.net52.cc/?hee5=<addhash>&a=y&t=<rand>
        3. Poll POST /mobile/verify2.php with verify=<addhash> until "All Done"
        4. Capture returned `t_hash_t` cookie
        """
        logger.info("Executing mobile bypass handshake...")
        session = self._create_session()
        session.headers.update({
            "User-Agent": APP_UA,
            "X-Requested-With": "app.netmirror.netmirrornew"
        })

        # 1. Fetch mobile home
        home_resp = session.get(f"{BASE_URL}/mobile/home?app=1", timeout=15)
        if home_resp.status_code != 200:
            raise RuntimeError(f"Failed to fetch /mobile/home?app=1: HTTP {home_resp.status_code}")

        soup = BeautifulSoup(home_resp.text, "html.parser")
        body = soup.find("body")
        addhash = body.get("data-addhash") if body else None
        if not addhash:
            match = re.search(r'data-addhash="([^"]+)"', home_resp.text)
            if match:
                addhash = match.group(1)

        if not addhash:
            raise RuntimeError("Could not find data-addhash attribute on /mobile/home?app=1")

        logger.info(f"Obtained addhash: {addhash}")

        # 2. Ping userver
        try:
            session.get(f"{USERVER_URL}/?hee5={addhash}&a=y&t={random.random()}", timeout=10)
        except Exception as e:
            logger.debug(f"Userver ping warning: {e}")

        # 3. Verification polling loop
        verified = False
        verify_cookie = None
        for attempt in range(1, 8):
            time.sleep(7 if attempt > 1 else 5)
            verify_resp = session.post(
                f"{BASE_URL}/mobile/verify2.php",
                data={"verify": addhash},
                headers={
                    "User-Agent": APP_UA,
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": f"{BASE_URL}/mobile/home?app=1",
                    "Origin": BASE_URL
                },
                timeout=15
            )

            if "statusup" in verify_resp.text and "All Done" in verify_resp.text:
                verified = True
                cookie = session.cookies.get("t_hash_t")
                if not cookie and "t_hash_t" in verify_resp.cookies:
                    cookie = verify_resp.cookies["t_hash_t"]
                if not cookie:
                    sc = verify_resp.headers.get("Set-Cookie", "")
                    m = re.search(r't_hash_t=([^;]+)', sc)
                    if m:
                        cookie = m.group(1)
                verify_cookie = cookie
                break
            logger.info(f"Verification in progress (attempt {attempt}/7): {verify_resp.text.strip()}")

        if not verified or not verify_cookie:
            raise RuntimeError("Bypass failed: could not verify or receive t_hash_t cookie within timeout")

        logger.info(f"Bypass successful! New cookie: {verify_cookie}")
        self._save_cached_cookie(verify_cookie)
        return verify_cookie

    def _get_headers(self, ott: str = "nf") -> Dict[str, str]:
        cookie = self.get_valid_cookie()
        ott_code = OTT_CODES.get(ott.lower(), "nf")
        return {
            "User-Agent": STREAM_UA,
            "X-Requested-With": "app.netmirror.netmirrornew",
            "Referer": f"{BASE_URL}/mobile/home?app=1",
            "Cookie": f"t_hash_t={cookie}; ott={ott_code}; hd=on"
        }

    def search(self, query: str, ott: str = "nf") -> List[Dict[str, Any]]:
        """
        Search catalog for query across provider (nf/hs/pv/dp).
        """
        ott_prefix = OTT_PREFIXES.get(ott.lower(), "")
        now_ts = int(time.time())
        url = f"{BASE_URL}/mobile{ott_prefix}/search.php?s={quote(query)}&t={now_ts}"
        headers = self._get_headers(ott)

        resp = self._http_get(url, headers=headers, timeout=15)
        if resp.status_code == 403 or "statusup" in resp.text:
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code != 200:
            return []

        try:
            data = resp.json()
            return data.get("searchResult", [])
        except Exception:
            return []

    def get_post(self, post_id: str, ott: str = "nf") -> Dict[str, Any]:
        """
        Get metadata, seasons, and episodes for a post/series ID.
        """
        ott_prefix = OTT_PREFIXES.get(ott.lower(), "")
        now_ts = int(time.time())
        url = f"{BASE_URL}/mobile{ott_prefix}/post.php?id={post_id}&t={now_ts}"
        headers = self._get_headers(ott)

        resp = self._http_get(url, headers=headers, timeout=15)
        if resp.status_code == 403 or "statusup" in resp.text:
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code != 200:
            return {}

        try:
            return resp.json()
        except Exception:
            return {}

    def get_episodes(self, s: str, series: str, page: int = 1, ott: str = "nf") -> Dict[str, Any]:
        """
        Get additional episodes list for a series season.
        """
        ott_prefix = OTT_PREFIXES.get(ott.lower(), "")
        now_ts = int(time.time())
        url = f"{BASE_URL}/mobile{ott_prefix}/episodes.php?s={s}&series={series}&t={now_ts}&page={page}"
        headers = self._get_headers(ott)

        resp = self._http_get(url, headers=headers, timeout=15)
        if resp.status_code == 403 or "statusup" in resp.text:
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code != 200:
            return {}

        try:
            return resp.json()
        except Exception:
            return {}

    def get_streams(self, item_id: str, title: str = "", ott: str = "nf") -> Dict[str, Any]:
        """
        Extract direct HLS streaming links, audio tracks, and subtitles for an episode or movie.
        """
        ott_prefix = OTT_PREFIXES.get(ott.lower(), "")
        now_ts = int(time.time())
        url = f"{BASE_URL}/mobile{ott_prefix}/playlist.php?id={item_id}&t={quote(title)}&tm={now_ts}"
        headers = self._get_headers(ott)

        resp = self._http_get(url, headers=headers, timeout=15)
        if resp.status_code == 403 or "statusup" in resp.text:
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code != 200:
            return {"error": f"HTTP {resp.status_code}", "sources": [], "tracks": []}

        try:
            data = resp.json()
        except Exception as e:
            return {"error": f"JSON parse error: {e}", "raw": resp.text[:200], "sources": [], "tracks": []}

        if not isinstance(data, list) or len(data) == 0:
            return {"error": "Empty playlist", "sources": [], "tracks": []}

        entry = data[0]
        raw_sources = entry.get("sources", [])
        raw_tracks = entry.get("tracks", [])

        sources = []
        for s in raw_sources:
            path = s.get("file", "")
            full_url = f"{BASE_URL}{path}" if path.startswith("/") else path
            sources.append({
                "label": s.get("label", "Auto"),
                "type": s.get("type", "application/vnd.apple.mpegurl"),
                "url": full_url,
                "default": s.get("default") == "true",
                "headers": {
                    "Referer": "https://net52.cc/mobile/home?app=1",
                    "User-Agent": STREAM_UA
                }
            })

        tracks = []
        for t in raw_tracks:
            t_path = t.get("file", "")
            t_url = f"{BASE_URL}{t_path}" if t_path.startswith("/") else t_path
            tracks.append({
                "kind": t.get("kind", "subtitles"),
                "label": t.get("label", "Unknown"),
                "url": t_url
            })

        return {
            "id": item_id,
            "title": title or entry.get("title", ""),
            "image": entry.get("image"),
            "image2": entry.get("image2"),
            "sources": sources,
            "tracks": tracks
        }
