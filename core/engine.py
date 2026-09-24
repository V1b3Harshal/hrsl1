import os, re, time, random, logging, threading, itertools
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

# Multi-account Webshare Proxy Pool
# Spans all 3 verified accounts:
# 1. ujzmxsxh:wyu2fw1etk69 (Account clq112...)
# 2. gqyhirww:y09errjl3b1e (Account pafwr4...)
# 3. abzfoljz:8uan6evd653b (Account zzgx11...)
DEFAULT_PROXY_POOL = [
    # Account 1
    "http://ujzmxsxh:wyu2fw1etk69@198.23.243.226:6361",
    "http://ujzmxsxh:wyu2fw1etk69@38.154.185.97:6370",
    "http://ujzmxsxh:wyu2fw1etk69@191.96.254.138:6185",
    "http://ujzmxsxh:wyu2fw1etk69@142.111.67.146:5611",
    "http://ujzmxsxh:wyu2fw1etk69@64.137.96.74:6641",
    "http://ujzmxsxh:wyu2fw1etk69@31.59.20.176:6754",
    "http://ujzmxsxh:wyu2fw1etk69@45.38.107.97:6014",
    "http://ujzmxsxh:wyu2fw1etk69@198.105.121.200:6462",
    "http://ujzmxsxh:wyu2fw1etk69@84.247.60.125:6095",
    "http://ujzmxsxh:wyu2fw1etk69@31.58.9.4:6077",

    # Account 2
    "http://gqyhirww:y09errjl3b1e@198.23.243.226:6361",
    "http://gqyhirww:y09errjl3b1e@38.154.185.97:6370",
    "http://gqyhirww:y09errjl3b1e@191.96.254.138:6185",
    "http://gqyhirww:y09errjl3b1e@142.111.67.146:5611",
    "http://gqyhirww:y09errjl3b1e@64.137.96.74:6641",
    "http://gqyhirww:y09errjl3b1e@31.59.20.176:6754",
    "http://gqyhirww:y09errjl3b1e@45.38.107.97:6014",
    "http://gqyhirww:y09errjl3b1e@198.105.121.200:6462",
    "http://gqyhirww:y09errjl3b1e@84.247.60.125:6095",
    "http://gqyhirww:y09errjl3b1e@31.58.9.4:6077",

    # Account 3
    "http://abzfoljz:8uan6evd653b@198.23.243.226:6361",
    "http://abzfoljz:8uan6evd653b@38.154.185.97:6370",
    "http://abzfoljz:8uan6evd653b@191.96.254.138:6185",
    "http://abzfoljz:8uan6evd653b@142.111.67.146:5611",
    "http://abzfoljz:8uan6evd653b@64.137.96.74:6641",
    "http://abzfoljz:8uan6evd653b@31.59.20.176:6754",
    "http://abzfoljz:8uan6evd653b@45.38.107.97:6014",
    "http://abzfoljz:8uan6evd653b@198.105.121.200:6462",
    "http://abzfoljz:8uan6evd653b@84.247.60.125:6095",
    "http://abzfoljz:8uan6evd653b@31.58.9.4:6077",
]

_env_proxy = (os.environ.get("PROXY_URL") or "").strip()
PROXY_POOL = [_env_proxy] if _env_proxy else DEFAULT_PROXY_POOL
_proxy_cycle = itertools.cycle(PROXY_POOL)
_proxy_lock = threading.Lock()

def get_next_proxy() -> str:
    with _proxy_lock:
        return next(_proxy_cycle)

PROXY_HOSTS = ("net52.cc",)
IMPERSONATE = (os.environ.get("IMPERSONATE") or "").strip() or "chrome124"


def _proxies_for(url: str, proxy_url: Optional[str] = None) -> Optional[Dict[str, str]]:
    """Return requests-style proxy map when `url` targets a Cloudflare-protected host."""
    if not url:
        return None
    host = (urlparse(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in PROXY_HOSTS):
        p = proxy_url or get_next_proxy()
        return {"http": p, "https": p}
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


class NetMirrorEngine:
    def __init__(self, cache_file: str = "/tmp/newsource_cookie.json"):
        self.cache_file = cache_file
        self.lock = threading.Lock()
        self.cookie_value: Optional[str] = None
        self.cookie_timestamp: float = 0.0
        self.cookie_ttl = 54000.0  # ~15 hours
        self._load_cached_cookie()
    def _is_invalid_session(self, resp) -> bool:
        if resp is None:
            return True
        if resp.status_code in (401, 403):
            return True
        text = resp.text or ""
        return "statusup" in text or "Invalid User" in text or '"status":"n"' in text or '"error":"Invalid' in text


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
        p = get_next_proxy()
        session.proxies.update({"http": p, "https": p})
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
                logger.warning(f"Failed to read cached cookie file: {e}")

    def _save_cached_cookie(self, cookie_val: str):
        self.cookie_value = cookie_val
        self.cookie_timestamp = time.time()
        if self.cache_file:
            try:
                import json
                with open(self.cache_file, "w") as f:
                    json.dump({"t_hash_t": cookie_val, "timestamp": self.cookie_timestamp}, f)
            except Exception as e:
                logger.warning(f"Failed to save cached cookie file: {e}")

    def get_valid_cookie(self, force_refresh: bool = False) -> str:
        with self.lock:
            now = time.time()
            if not force_refresh and self.cookie_value and (now - self.cookie_timestamp < self.cookie_ttl):
                return self.cookie_value
            new_cookie = self._bypass()
            self._save_cached_cookie(new_cookie)
            return new_cookie

    def _bypass(self) -> str:
        logger.info("Executing mobile bypass handshake...")
        session = self._create_session()
        session.headers.update({
            "User-Agent": APP_UA,
            "X-Requested-With": "app.netmirror.netmirrornew"
        })

        home_url = f"{BASE_URL}/mobile/home?app=1"
        resp = session.get(home_url, timeout=15)
        if resp.status_code != 200:
            raise RuntimeError(f"Step 1 failed: HTTP {resp.status_code}")

        soup = BeautifulSoup(resp.text, 'html.parser')
        body = soup.find('body')
        addhash = body.get('data-addhash') if body else None
        if not addhash:
            match = re.search(r'data-addhash="([^"]+)"', resp.text)
            if match:
                addhash = match.group(1)

        if not addhash:
            raise RuntimeError("Step 1 failed: data-addhash attribute not found in HTML response")

        logger.info(f"Step 1 OK. Found addhash: {addhash[:10]}...")

        userver_url = f"{USERVER_URL}/?hee5={quote(addhash)}&a=y&t={random.random()}"
        resp2 = session.get(userver_url, timeout=15)
        logger.info(f"Step 2 OK: userver returned {resp2.status_code}")

        time.sleep(5)

        verify_url = f"{BASE_URL}/mobile/verify2.php"
        all_done = False
        for attempt in range(1, 8):
            data = {"verify": addhash}
            v_resp = session.post(verify_url, data=data, timeout=15)
            logger.info(f"Verify poll #{attempt}: HTTP {v_resp.status_code}")
            try:
                v_json = v_resp.json()
                if v_json.get("statusup") == "All Done":
                    all_done = True
                    break
            except Exception:
                pass
            time.sleep(7)

        if not all_done:
            raise RuntimeError("Step 3 failed: Did not receive 'All Done' from verify2.php")

        t_hash_t = session.cookies.get("t_hash_t")
        if not t_hash_t:
            for k, v in session.cookies.items():
                if "t_hash_t" in k:
                    t_hash_t = v
                    break

        if not t_hash_t:
            raise RuntimeError("Bypass succeeded but t_hash_t cookie not found in session jar")

        logger.info(f"Bypass complete! Cookie t_hash_t: {t_hash_t[:15]}...")
        return t_hash_t

    def _get_headers(self, ott: str = "nf") -> Dict[str, str]:
        cookie = self.get_valid_cookie()
        ott_code = ott.lower().strip()
        if ott_code in ("netflix", "nf"):
            ott_code = "nf"
        elif ott_code in ("hotstar", "hs"):
            ott_code = "hs"
        elif ott_code in ("prime", "pv"):
            ott_code = "pv"
        elif ott_code in ("disney", "dp"):
            ott_code = "dp"

        return {
            "User-Agent": STREAM_UA,
            "Referer": f"{BASE_URL}/mobile/home?app=1",
            "Cookie": f"t_hash_t={cookie}; ott={ott_code}; hd=on",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest"
        }

    def search(self, query: str, ott: str = "nf") -> List[Dict[str, Any]]:
        prefix = OTT_PREFIXES.get(ott.lower().strip(), "")
        ts = int(time.time() * 1000)
        url = f"{BASE_URL}{prefix}/mobile/search.php?s={quote(query)}&t={ts}"

        headers = self._get_headers(ott)
        resp = self._http_get(url, headers=headers, timeout=15)
        if self._is_invalid_session(resp):
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code == 200:
            try:
                data = resp.json()
                if isinstance(data, list):
                    return data
                elif isinstance(data, dict):
                    return data.get("searchResult", [])
            except Exception:
                pass
        return []
    def get_post(self, post_id: str = "", item_id: str = "", ott: str = "nf") -> Optional[Dict[str, Any]]:
        target_id = post_id or item_id
        prefix = OTT_PREFIXES.get(ott.lower().strip(), "")
        ts = int(time.time() * 1000)
        url = f"{BASE_URL}{prefix}/mobile/post.php?id={quote(target_id)}&t={ts}"

        headers = self._get_headers(ott)
        resp = self._http_get(url, headers=headers, timeout=15)
        if self._is_invalid_session(resp):
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code == 200:
            try:
                return resp.json()
            except Exception:
                pass
        return None

    def get_episodes(self, series_id: str = "", s: str = "", series: str = "", page: int = 1, ott: str = "nf") -> List[Dict[str, Any]]:
        target_id = series_id or series or s
        prefix = OTT_PREFIXES.get(ott.lower().strip(), "")
        ts = int(time.time() * 1000)
        url = f"{BASE_URL}{prefix}/mobile/episodes.php?s={quote(target_id)}&series={quote(target_id)}&t={ts}&page={page}"

        headers = self._get_headers(ott)
        resp = self._http_get(url, headers=headers, timeout=15)
        if self._is_invalid_session(resp):
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code == 200:
            try:
                data = resp.json()
                if isinstance(data, list):
                    return data
                elif isinstance(data, dict):
                    return data.get("episodes", [])
            except Exception:
                pass
        return []

    def get_streams(self, post_id: str = "", item_id: str = "", title: str = "", ott: str = "nf") -> Optional[Dict[str, Any]]:
        target_id = post_id or item_id
        prefix = OTT_PREFIXES.get(ott.lower().strip(), "")
        ts = int(time.time() * 1000)
        url = f"{BASE_URL}{prefix}/mobile/playlist.php?id={quote(target_id)}&t={quote(title)}&tm={ts}"

        headers = self._get_headers(ott)
        resp = self._http_get(url, headers=headers, timeout=15)
        if self._is_invalid_session(resp):
            self.get_valid_cookie(force_refresh=True)
            headers = self._get_headers(ott)
            resp = self._http_get(url, headers=headers, timeout=15)

        if resp.status_code == 200:
            try:
                data = resp.json()
                if isinstance(data, list) and len(data) > 0:
                    return data[0]
                elif isinstance(data, dict):
                    return data
            except Exception:
                pass
        return None
