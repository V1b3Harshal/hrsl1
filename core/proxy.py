import re
import requests
from urllib.parse import urljoin, quote, unquote
from fastapi import Request, Response
from fastapi.responses import StreamingResponse

STREAM_UA = "Mozilla/5.0 (Linux; Android 13; Pixel 5 Build/TQ3A.230901.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/149.0.7827.91 Safari/537.36 /OS.Gatuv3.0"

def proxy_m3u8(target_url: str, base_server_url: str) -> Response:
    """
    Fetches an upstream M3U8, rewrites internal segment and sub-playlist URLs
    to pass through this server's proxy, so that ANY media player / browser
    can play it without needing custom Referer or User-Agent headers.
    """
    headers = {
        "User-Agent": STREAM_UA,
        "Referer": "https://net52.cc/"
    }

    resp = requests.get(target_url, headers=headers, timeout=15)
    if resp.status_code != 200:
        return Response(content=resp.content, status_code=resp.status_code)

    content = resp.text
    base_target = target_url.rsplit("/", 1)[0] + "/"

    rewritten_lines = []
    for line in content.splitlines():
        line_s = line.strip()
        if not line_s:
            continue

        # Handle URI in tags like #EXT-X-MEDIA:...,URI="..."
        if line_s.startswith("#EXT-X-MEDIA") and 'URI="' in line_s:
            def replace_uri(m):
                original_uri = m.group(1)
                abs_uri = urljoin(base_target, original_uri)
                proxied = f"{base_server_url}/api/proxy/m3u8?url={quote(abs_uri)}"
                return f'URI="{proxied}"'
            line_s = re.sub(r'URI="([^"]+)"', replace_uri, line_s)
            rewritten_lines.append(line_s)
        elif line_s.startswith("#"):
            rewritten_lines.append(line_s)
        else:
            # Media playlist line or segment line
            abs_url = urljoin(base_target, line_s)
            if ".m3u8" in abs_url:
                proxied_url = f"{base_server_url}/api/proxy/m3u8?url={quote(abs_url)}"
            else:
                proxied_url = f"{base_server_url}/api/proxy/ts?url={quote(abs_url)}"
            rewritten_lines.append(proxied_url)

    rewritten_body = "\n".join(rewritten_lines)
    return Response(
        content=rewritten_body,
        media_type="application/vnd.apple.mpegurl",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Cache-Control": "no-cache"
        }
    )

def proxy_segment(target_url: str, request: Request):
    """
    Streams media segments (.woff2 / .ts / .aac) from upstream CDN
    with correct headers back to the player.
    """
    req_headers = {
        "User-Agent": STREAM_UA,
        "Referer": "https://net52.cc/"
    }
    # Pass along Range headers if client requested seeking
    if "range" in request.headers:
        req_headers["Range"] = request.headers["range"]

    upstream_resp = requests.get(target_url, headers=req_headers, stream=True, timeout=20)

    passthrough_headers = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, OPTIONS"
    }
    for h in ["Content-Type", "Content-Range", "Accept-Ranges", "Content-Length"]:
        if h in upstream_resp.headers:
            passthrough_headers[h] = upstream_resp.headers[h]

    return StreamingResponse(
        upstream_resp.iter_content(chunk_size=64 * 1024),
        status_code=upstream_resp.status_code,
        headers=passthrough_headers
    )
