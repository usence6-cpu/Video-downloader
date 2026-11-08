from __future__ import annotations

import abc
import base64
import functools
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel
import yt_dlp

# Automatically add static ffmpeg to PATH if installed
try:
    import static_ffmpeg
    static_ffmpeg.add_paths(weak=True)
except Exception:
    pass


# ==============================================================================
# BUILT-IN YOUTUBE PO-TOKEN PROVIDER (BgUtil HTTP + CLI for Datacenter IPs)
# Registers directly into yt-dlp's PoTokenProvider registry so Railway containers
# always generate valid PLAYER & GVS PO-Tokens via bgutil-pot (port 4416 or CLI)
# even without external plugin directories.
# ==============================================================================
try:
    from yt_dlp.extractor.youtube.pot.provider import (
        ExternalRequestFeature,
        PoTokenContext,
        PoTokenProvider,
        PoTokenProviderError,
        PoTokenProviderRejectedRequest,
        PoTokenRequest,
        PoTokenResponse,
        register_preference,
        register_provider,
    )
    from yt_dlp.extractor.youtube.pot.utils import (
        WEBPO_CLIENTS,
        get_webpo_content_binding,
    )
    from yt_dlp.networking.common import Request as YdlRequest
    from yt_dlp.utils import Popen as YdlPopen, js_to_json
    from yt_dlp.utils.traversal import traverse_obj

    class OmniBgUtilPTPBase(PoTokenProvider, abc.ABC):
        PROVIDER_VERSION = '0.8.1'
        BUG_REPORT_LOCATION = 'https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/issues'
        _SUPPORTED_EXTERNAL_REQUEST_FEATURES = (
            ExternalRequestFeature.PROXY_SCHEME_HTTP,
            ExternalRequestFeature.PROXY_SCHEME_HTTPS,
            ExternalRequestFeature.PROXY_SCHEME_SOCKS4,
            ExternalRequestFeature.PROXY_SCHEME_SOCKS4A,
            ExternalRequestFeature.PROXY_SCHEME_SOCKS5,
            ExternalRequestFeature.PROXY_SCHEME_SOCKS5H,
            ExternalRequestFeature.SOURCE_ADDRESS,
            ExternalRequestFeature.DISABLE_TLS_VERIFICATION,
        )
        _SUPPORTED_CLIENTS = WEBPO_CLIENTS
        _SUPPORTED_CONTEXTS = (
            PoTokenContext.GVS,
            PoTokenContext.PLAYER,
            PoTokenContext.SUBS,
        )
        _GETPOT_TIMEOUT = 20.0
        _GET_SERVER_VSN_TIMEOUT = 5.0

        def _get_attestation(self, webpage: str | None):
            if not webpage:
                return None
            raw_cd = (
                traverse_obj(
                    self.ie._search_regex(
                        r'''(?sx)window\s*\.\s*ytAtN\s*\(\s*(?P<js>\{.+?}\s*)\s*\)\s*;''',
                        webpage,
                        'ytAtN challenge',
                        default=None,
                    ),
                    ({js_to_json}, {json.loads}, 'R'),
                )
                or traverse_obj(
                    self.ie._search_regex(
                        r'''(?sx)window\.ytAtR\s*=\s*(?P<raw_cd>(?P<q>['"])(?:\\.|(?!(?P=q)).)*(?P=q))\s*;''',
                        webpage,
                        'ytAtR challenge',
                        default=None,
                    ),
                    ({js_to_json}, {json.loads}),
                )
            )
            if att_txt := traverse_obj(raw_cd, ({json.loads}, 'bgChallenge')):
                return att_txt
            return None

    @register_provider
    class OmniBgUtilHTTPPTP(OmniBgUtilPTPBase):
        PROVIDER_NAME = 'omnibgutil:http'
        DEFAULT_BASE_URL = 'http://127.0.0.1:4416'

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._last_server_check = 0
            self._server_available = True

        def _check_server_availability(self):
            if self._last_server_check + 30 > time.time() and self._server_available:
                return True
            ensure_bgutil_pot_server()
            try:
                response = json.load(
                    self._request_webpage(
                        YdlRequest(
                            f'{self.DEFAULT_BASE_URL}/ping',
                            extensions={'timeout': self._GET_SERVER_VSN_TIMEOUT},
                            proxies={'all': None},
                        ),
                        note=False,
                    )
                )
                self._server_available = bool(response)
            except Exception:
                self._server_available = False
            self._last_server_check = time.time()
            return self._server_available

        def is_available(self):
            return self._server_available or (self._last_server_check + 30 < time.time())

        def _real_request_pot(self, request: PoTokenRequest) -> PoTokenResponse:
            if not self._check_server_availability():
                raise PoTokenProviderRejectedRequest(f'{self.PROVIDER_NAME} server is not available')

            challenge = self._get_attestation(request.video_webpage)
            disable_innertube = bool(not challenge and request.internal_client_name == 'web_music')

            try:
                response = self._request_webpage(
                    request=YdlRequest(
                        f'{self.DEFAULT_BASE_URL}/get_pot',
                        data=json.dumps({
                            'bypass_cache': request.bypass_cache,
                            'challenge': challenge,
                            'content_binding': get_webpo_content_binding(request)[0],
                            'disable_innertube': disable_innertube,
                            'disable_tls_verification': not request.request_verify_tls,
                            'proxy': request.request_proxy,
                            'innertube_context': request.innertube_context,
                            'source_address': request.request_source_address,
                        }).encode(),
                        headers={'Content-Type': 'application/json'},
                        extensions={'timeout': self._GETPOT_TIMEOUT},
                        proxies={'all': None},
                    ),
                    note=f'Generating {request.context.value} PO Token for {request.internal_client_name} via bgutil HTTP server',
                )
                response_json = json.load(response)
            except Exception as e:
                raise PoTokenProviderError(f'Error calling bgutil /get_pot: {e!r}') from e

            if error_msg := response_json.get('error'):
                raise PoTokenProviderError(error_msg)
            if 'poToken' not in response_json:
                raise PoTokenProviderError(f'Server did not respond with poToken: {response_json}')

            return PoTokenResponse(po_token=response_json['poToken'])

    @register_preference(OmniBgUtilHTTPPTP)
    def omni_bgutil_http_preference(provider, request):
        return 150

    @register_provider
    class OmniBgUtilCliPTP(OmniBgUtilPTPBase):
        PROVIDER_NAME = 'omnibgutil:cli'

        def _get_cli_bin(self) -> Optional[str]:
            return find_bgutil_binary()

        def is_available(self):
            return self._get_cli_bin() is not None

        def _real_request_pot(self, request: PoTokenRequest) -> PoTokenResponse:
            exe = self._get_cli_bin()
            if not exe:
                raise PoTokenProviderRejectedRequest('bgutil-pot binary not found')
            cmd = [exe, '-c', get_webpo_content_binding(request)[0]]
            if request.request_proxy:
                cmd.extend(['-p', request.request_proxy])
            if request.bypass_cache:
                cmd.append('--bypass-cache')
            try:
                stdout, stderr, returncode = YdlPopen.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=self._GETPOT_TIMEOUT,
                )
            except Exception as e:
                raise PoTokenProviderError(f'bgutil-pot CLI execution failed: {e!r}') from e
            if returncode != 0 or not stdout.strip():
                raise PoTokenProviderError(f'bgutil-pot CLI exited {returncode}: {stderr}')
            try:
                data = json.loads(stdout.strip().splitlines()[-1])
            except Exception as e:
                raise PoTokenProviderError(f'Invalid JSON from bgutil-pot CLI: {e!r}') from e
            if 'poToken' not in data:
                raise PoTokenProviderError('No poToken in bgutil-pot CLI output')
            return PoTokenResponse(po_token=data['poToken'])

    @register_preference(OmniBgUtilCliPTP)
    def omni_bgutil_cli_preference(provider, request):
        return 140

except Exception as _pot_reg_err:
    print(f"Warning: Could not register in-process PO-Token provider: {_pot_reg_err}")


_BGUTIL_PROCESS: Optional[subprocess.Popen] = None


def find_bgutil_binary() -> Optional[str]:
    """Finds or downloads the bgutil-pot binary on Linux (Railway)."""
    for candidate in (
        shutil.which("bgutil-pot"),
        "/usr/local/bin/bgutil-pot",
        "/tmp/bgutil-pot",
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    if sys.platform.startswith("linux"):
        target = "/tmp/bgutil-pot"
        try:
            url = "https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/releases/latest/download/bgutil-pot-linux-x86_64"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp, open(target, "wb") as f:
                shutil.copyfileobj(resp, f)
            os.chmod(target, 0o755)
            if os.path.getsize(target) > 100_000:
                return target
        except Exception as e:
            print(f"Warning: Auto-download of bgutil-pot failed: {e}")
    return None


def is_bgutil_http_up() -> bool:
    """Checks if bgutil-pot HTTP server on 127.0.0.1:4416 is responding."""
    try:
        with socket.create_connection(("127.0.0.1", 4416), timeout=0.4):
            return True
    except Exception:
        return False


def ensure_bgutil_pot_server() -> bool:
    """Ensures bgutil-pot server is listening on 127.0.0.1:4416."""
    global _BGUTIL_PROCESS
    if is_bgutil_http_up():
        return True

    exe = find_bgutil_binary()
    if not exe:
        return False

    try:
        _BGUTIL_PROCESS = subprocess.Popen(
            [exe, "server", "--host", "127.0.0.1", "--port", "4416"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(12):
            time.sleep(0.2)
            if is_bgutil_http_up():
                return True
    except Exception as e:
        print(f"Warning: Could not start bgutil-pot server: {e}")
    return is_bgutil_http_up()


# Start PO-Token server on module load if on Linux
if sys.platform.startswith("linux"):
    ensure_bgutil_pot_server()


app = FastAPI(title="OmniSave Universal Video Downloader API")

# Enable CORS for all web clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TEMP_DIR = Path(tempfile.gettempdir()) / "omnisave_downloads"
TEMP_DIR.mkdir(parents=True, exist_ok=True)
COOKIES_FILE = TEMP_DIR / "youtube_cookies.txt"

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


class CookiePayload(BaseModel):
    cookies: str


def normalize_to_netscape_cookies(raw: str) -> str:
    """
    Converts Netscape cookies.txt, JSON Cookie-Editor export, or raw Cookie header string
    into a valid Netscape HTTP Cookie File for yt-dlp.
    """
    text = raw.strip()
    if not text:
        return ""

    # Check if base64 encoded
    if "\n" not in text and " " not in text and ";" not in text and len(text) > 40:
        try:
            decoded = base64.b64decode(text).decode("utf-8", errors="ignore").strip()
            if decoded and ("youtube" in decoded or "Netscape" in decoded or ";" in decoded or "[" in decoded):
                text = decoded
        except Exception:
            pass

    # Case 1: Already Netscape format
    if "# Netscape HTTP Cookie File" in text or "# HTTP Cookie File" in text or "\tTRUE\t" in text or "\tFALSE\t" in text:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        out = ["# Netscape HTTP Cookie File"]
        for line in lines:
            if line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                out.append("\t".join(parts[:7]))
                if "google.com" in parts[0] and "youtube" not in parts[0]:
                    yt_parts = list(parts[:7])
                    yt_parts[0] = ".youtube.com"
                    out.append("\t".join(yt_parts))
        return "\n".join(out) + "\n"

    # Case 2: JSON array from Cookie-Editor / EditThisCookie Chrome extensions
    if text.startswith("[") and text.endswith("]"):
        try:
            items = json.loads(text)
            if isinstance(items, list):
                out = ["# Netscape HTTP Cookie File"]
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name", "")).strip()
                    value = str(item.get("value", "")).strip()
                    if not name:
                        continue
                    domain = str(item.get("domain", ".youtube.com")).strip() or ".youtube.com"
                    include_sub = "TRUE" if domain.startswith(".") else "FALSE"
                    path = str(item.get("path", "/")).strip() or "/"
                    secure = "TRUE" if item.get("secure", True) else "FALSE"
                    exp = int(item.get("expirationDate") or 2147483647)
                    out.append(f"{domain}\t{include_sub}\t{path}\t{secure}\t{exp}\t{name}\t{value}")
                if len(out) > 1:
                    return "\n".join(out) + "\n"
        except Exception:
            pass

    # Case 3: Raw Cookie header string (e.g., "VISITOR_INFO1_LIVE=xyz; PREF=abc; __Secure-1PSID=...")
    out = ["# Netscape HTTP Cookie File"]
    pairs = []
    for line in text.splitlines():
        line = line.strip()
        if line.lower().startswith("cookie:"):
            line = line[7:].strip()
        for segment in line.split(";"):
            if "=" in segment:
                k, v = segment.split("=", 1)
                k, v = k.strip(), v.strip()
                if k:
                    pairs.append((k, v))

    for k, v in pairs:
        for dom in (".youtube.com", ".google.com"):
            out.append(f"{dom}\tTRUE\t/\tTRUE\t2147483647\t{k}\t{v}")

    return "\n".join(out) + "\n" if len(out) > 1 else ""


def analyze_cookies(netscape_text: str) -> dict:
    """Checks which important YouTube login cookies are present in a Netscape cookie file."""
    names = set()
    for line in netscape_text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            names.add(parts[5].strip())
    important = ["SID", "HSID", "SSID", "APISID", "SAPISID",
                 "__Secure-1PSID", "__Secure-3PSID", "__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO"]
    missing = [n for n in important if n not in names]
    has_auth = any(n in names for n in ("SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"))
    return {"total": len(names), "missing": missing, "has_auth": has_auth, "complete": not missing}


def get_active_cookiefile() -> Optional[str]:
    """Returns path to valid Netscape cookies file if configured via UI or YOUTUBE_COOKIES env var."""
    if COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 35:
        return str(COOKIES_FILE)

    env_cookies = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if env_cookies:
        normalized = normalize_to_netscape_cookies(env_cookies)
        if normalized:
            try:
                COOKIES_FILE.write_text(normalized, encoding="utf-8")
                return str(COOKIES_FILE)
            except Exception:
                pass
    return None


def is_youtube_url(url: str) -> bool:
    u = url.lower()
    return "youtube.com" in u or "youtu.be" in u


def has_playable_media(info: Optional[dict]) -> bool:
    """
    Verifies that the extracted info dictionary contains at least one real playable
    video or audio stream, rejecting storyboard-only (sb0..sb3 / mhtml) responses.
    """
    if not info:
        return False
    formats = info.get("formats") or []
    for f in formats:
        fmt_id = str(f.get("format_id", ""))
        ext = str(f.get("ext", "")).lower()
        if ext == "mhtml" or fmt_id.startswith("sb"):
            continue
        vcodec = f.get("vcodec")
        acodec = f.get("acodec")
        if (vcodec and vcodec != "none") or (acodec and acodec != "none"):
            return True
    if info.get("url") and str(info.get("ext", "")).lower() != "mhtml":
        return True
    return False


def get_base_ydl_opts(use_impersonate: bool = True, for_download: bool = False):
    """Helper to return base yt-dlp options with Node.js runtime, plugins enabled, and Chrome impersonation."""
    opts = {
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
        'geo_bypass': True,
        'ignore_no_formats_error': False,
        # JS runtimes for YouTube n/sig challenges (Deno >= 2.3 or Node >= 22 required by yt-dlp)
        'js_runtimes': {'deno': {}, 'node': {}},
        # Allow fetching the EJS challenge solver scripts if the bundled package is missing/outdated
        'remote_components': ['ejs:github'],
    }

    if use_impersonate:
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            opts['impersonate'] = ImpersonateTarget.from_str('chrome')
        except Exception:
            pass
    return opts


def build_youtube_strategy_list() -> list[dict]:
    """
    Builds ordered multi-layer fallback configurations for YouTube extraction on datacenter IPs (Railway).
    1. If user cookies exist, tries authenticated session with PO-Token support first.
    2. Always includes cookie-less PO-Token strategies (webpage_skip=['player_response'] + fetch_pot=['always'])
       so that even without cookies (or if cookies expire/rotate), bgutil-pot generates valid PLAYER & GVS
       PO-Tokens to bypass 'Sign in to confirm you're not a bot' on Railway.
    """
    strategies = []
    cookie_path = get_active_cookiefile()

    # Tier 1: Authenticated Cookies + PO-Token strategies (if cookies are configured)
    if cookie_path:
        strategies.append({
            'name': 'cookies_web_pot',
            'use_impersonate': True,
            'cookiefile': cookie_path,
            'extractor_args': {
                'youtube': {
                    'webpage_skip': ['player_response'],
                    'fetch_pot': ['always'],
                    'player_client': ['tv_samsung', 'web', 'mweb', 'web_embedded'],
                }
            }
        })
        strategies.append({
            'name': 'cookies_standard',
            'use_impersonate': True,
            'cookiefile': cookie_path,
        })

    # Tier 2: Anonymous PO-Token Datacenter Bypass (tv_samsung + mweb + web + web_embedded with PLAYER & GVS PO-Tokens)
    # webpage_skip=['player_response'] keeps the webpage (for visitor_data & bgChallenge) while skipping
    # the unauthenticated initial player response, and fetch_pot=['always'] attaches a PLAYER PO-Token!
    strategies.append({
        'name': 'pot_tv_mweb_web_always',
        'use_impersonate': True,
        'extractor_args': {
            'youtube': {
                'webpage_skip': ['player_response'],
                'fetch_pot': ['always'],
                'player_client': ['tv_samsung', 'mweb', 'web', 'web_embedded'],
            }
        }
    })

    # Tier 3: Anonymous PO-Token with TV / Web Embedded + fetch_pot=always
    strategies.append({
        'name': 'pot_tv_embedded_always',
        'use_impersonate': False,
        'extractor_args': {
            'youtube': {
                'webpage_skip': ['player_response'],
                'fetch_pot': ['always'],
                'player_client': ['tv_samsung', 'web_embedded', 'tv_simply', 'mweb'],
            }
        }
    })

    # Tier 4: Webpage-skip with PO-Token always (generates Innertube PO-Token directly)
    strategies.append({
        'name': 'pot_no_webpage',
        'use_impersonate': False,
        'extractor_args': {
            'youtube': {
                'player_skip': ['webpage'],
                'fetch_pot': ['always'],
                'player_client': ['mweb', 'tv_simply', 'web_embedded', 'tv_samsung'],
            }
        }
    })

    return strategies


def extract_info_with_fallback(url: str, download: bool = False, extra_opts: Optional[dict] = None):
    """
    Multi-strategy extraction:
    - For YouTube: ensures bgutil-pot server is running and cycles through PO-Token and cookie strategies,
      only accepting a strategy if it yields real playable video/audio streams (not storyboards).
    - For TikTok/Instagram/Facebook: tries Chrome TLS impersonation first, then standard extraction.
    """
    last_error = None

    if is_youtube_url(url):
        if sys.platform.startswith("linux"):
            ensure_bgutil_pot_server()
        strategies = build_youtube_strategy_list()
        for strat in strategies:
            ydl_opts = get_base_ydl_opts(use_impersonate=strat.get('use_impersonate', False), for_download=download)
            if not download:
                ydl_opts['skip_download'] = True
            if 'cookiefile' in strat:
                ydl_opts['cookiefile'] = strat['cookiefile']
            if 'extractor_args' in strat:
                ydl_opts['extractor_args'] = strat['extractor_args']
            if extra_opts:
                ydl_opts.update(extra_opts)
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=download)
                    if has_playable_media(info):
                        return info, ydl
                    else:
                        last_error = Exception("No playable video formats returned by strategy.")
            except Exception as e:
                last_error = e
                continue
    else:
        for use_imp in (True, False):
            ydl_opts = get_base_ydl_opts(use_impersonate=use_imp, for_download=download)
            if not download:
                ydl_opts['skip_download'] = True
            if extra_opts:
                ydl_opts.update(extra_opts)
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=download)
                    if info:
                        return info, ydl
            except Exception as e:
                last_error = e
                continue

    raise last_error or Exception("Video could not be extracted.")


def cleanup_file(path: str):
    """Background task to delete temporary download file after serving"""
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception as e:
        print(f"Error cleaning up {path}: {e}")


def format_bytes(bytes_num: Optional[int]) -> str:
    """Helper to convert bytes into human readable size string"""
    if not bytes_num:
        return "Auto size"
    for unit in ['B', 'KB', 'MB', 'GB']:
        if bytes_num < 1024.0:
            return f"{bytes_num:.1f} {unit}"
        bytes_num /= 1024.0
    return f"{bytes_num:.1f} GB"


@app.get("/api/cookies/status")
def get_cookies_status():
    """Returns whether YouTube authentication cookies are currently active on the server."""
    cookie_path = get_active_cookiefile()
    if cookie_path and os.path.exists(cookie_path):
        return {"configured": True, "size": os.path.getsize(cookie_path)}
    return {"configured": False, "size": 0}


@app.post("/api/cookies")
def save_youtube_cookies(payload: CookiePayload):
    """Saves Netscape, JSON, or Cookie-header YouTube cookies to bypass datacenter bot checks."""
    normalized = normalize_to_netscape_cookies(payload.cookies)
    if not normalized or len(normalized.splitlines()) < 2:
        raise HTTPException(
            status_code=400,
            detail="Invalid cookies format. Paste Netscape cookies.txt, JSON from Cookie-Editor, or raw Cookie header."
        )
    COOKIES_FILE.write_text(normalized, encoding="utf-8")

    # Check if user exported from youtube.com vs google.com
    is_yt = any(k in payload.cookies.lower() for k in ["youtube.com", "login_info", "visitor_info1_live", "__secure-1psid", "sapisid"])
    if not is_yt and ("google.com" in payload.cookies.lower()):
        return {
            "status": "warning",
            "configured": True,
            "message": "Dhyan Dein: Aap ne Google.com ki cookies copy ki hain. YouTube video download ke liye https://www.youtube.com open kar ke wahan se extension se Export karein!"
        }

    check = analyze_cookies(normalized)
    if not check["has_auth"]:
        return {
            "status": "warning",
            "configured": True,
            "check": check,
            "message": "Cookies save ho gayin, lekin in mein login cookies (SAPISID / __Secure-3PAPISID) nahi hain. YouTube par login kar ke dobara Export karein."
        }
    if check["missing"]:
        return {
            "status": "ok",
            "configured": True,
            "check": check,
            "lines": len(normalized.splitlines()) - 1,
            "message": f"Cookies saved ({check['total']} cookies). Note: kuch login cookies missing hain ({', '.join(check['missing'][:6])}). Agar phir bhi error aaye to Incognito window se dobara Export karein."
        }

    return {
        "status": "ok",
        "configured": True,
        "check": check,
        "lines": len(normalized.splitlines()) - 1,
        "message": "YouTube cookies successfully saved! Ab har YouTube video bina bot-error ke download hogi."
    }


@app.delete("/api/cookies")
def clear_youtube_cookies():
    """Deletes stored YouTube cookies."""
    if COOKIES_FILE.exists():
        COOKIES_FILE.unlink()
    return {"status": "cleared", "configured": False}


@app.get("/api/debug")
def debug_extraction(url: str = Query("https://youtu.be/38tbtivKIyE")):
    import traceback
    from yt_dlp.extractor.youtube.pot._registry import _pot_providers

    ensure_bgutil_pot_server()
    ping_resp = None
    try:
        with urllib.request.urlopen("http://127.0.0.1:4416/ping", timeout=2) as r:
            ping_resp = json.loads(r.read().decode())
    except Exception as e:
        ping_resp = f"error: {e}"

    def _runtime_version(cmd):
        try:
            out = subprocess.run([cmd, "--version"], capture_output=True, text=True, timeout=5)
            return (out.stdout or out.stderr).strip().splitlines()[0]
        except Exception as e:
            return f"missing ({e.__class__.__name__})"

    result = {
        "yt_dlp_version": yt_dlp.version.__version__,
        "deno": _runtime_version("deno"),
        "node": _runtime_version("node"),
        "cookie_check": analyze_cookies(Path(get_active_cookiefile()).read_text(encoding="utf-8")) if get_active_cookiefile() else None,
        "cookiefile_exists": get_active_cookiefile() is not None,
        "bgutil_binary": find_bgutil_binary(),
        "bgutil_http_ping": ping_resp,
        "pot_providers_registered": list(_pot_providers.value.keys()),
        "strategies_tested": []
    }
    strategies = build_youtube_strategy_list()
    for idx, strat in enumerate(strategies):
        strat_info = {"index": idx, "name": strat.get("name"), "config": str(strat)}
        opts = get_base_ydl_opts(use_impersonate=strat.get('use_impersonate', False), for_download=False)
        opts['skip_download'] = True
        if 'cookiefile' in strat:
            opts['cookiefile'] = strat['cookiefile']
        if 'extractor_args' in strat:
            opts['extractor_args'] = strat['extractor_args']
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                formats = info.get("formats", [])
                playable = [
                    f for f in formats
                    if str(f.get("ext", "")).lower() != "mhtml"
                    and not str(f.get("format_id", "")).startswith("sb")
                    and ((f.get("vcodec") and f.get("vcodec") != "none") or (f.get("acodec") and f.get("acodec") != "none"))
                ]
                strat_info["status"] = "success" if has_playable_media(info) else "storyboard_only"
                strat_info["title"] = info.get("title")
                strat_info["formats_count"] = len(formats)
                strat_info["playable_formats_count"] = len(playable)
                strat_info["sample_playable_formats"] = [
                    {"id": f.get("format_id"), "ext": f.get("ext"), "height": f.get("height"), "vcodec": f.get("vcodec"), "acodec": f.get("acodec")}
                    for f in playable[:10]
                ]
        except Exception as e:
            strat_info["status"] = "error"
            strat_info["error"] = str(e)
            strat_info["trace"] = traceback.format_exc()[-600:]
        result["strategies_tested"].append(strat_info)
    return result


@app.get("/api/info")
def get_video_info(url: str = Query(..., description="Target video URL")):
    """
    Extracts metadata, thumbnails, and available format resolutions (1080p, 720p, etc.)
    using yt-dlp across TikTok, YouTube, Instagram, Facebook, and more.
    """
    try:
        info, _ = extract_info_with_fallback(url, download=False)

        title = info.get('title', 'Social Video')
        thumbnail = info.get('thumbnail', '')
        duration = info.get('duration', 0)
        uploader = info.get('uploader') or info.get('channel') or info.get('extractor_key', 'Creator')

        formats = info.get('formats', [])
        video_formats = []
        audio_formats = []

        seen_res = set()
        standard_resolutions = [2160, 1440, 1080, 720, 576, 540, 480, 360, 240]

        # Sort formats so direct https mp4 formats with known filesize come before m3u8 streams
        sorted_formats = sorted(
            formats,
            key=lambda x: (
                0 if x.get('protocol') == 'https' and x.get('ext') == 'mp4' else 1,
                0 if (x.get('filesize') or x.get('filesize_approx')) else 1,
            )
        )

        for f in sorted_formats:
            width = f.get('width')
            height = f.get('height')
            vcodec = f.get('vcodec', 'none')
            filesize = f.get('filesize') or f.get('filesize_approx')

            if not vcodec or vcodec == 'none' or not height:
                continue

            # Support both horizontal (1920x1080) and vertical (1080x1920) videos
            res = min(width, height) if width and height else height

            if res in standard_resolutions and res not in seen_res:
                seen_res.add(res)
                display_res = 540 if res == 576 else res
                quality_label = f"{display_res}p"
                if display_res >= 1080:
                    quality_label += " Full HD"
                elif display_res >= 720:
                    quality_label += " HD"
                else:
                    quality_label += " SD"

                video_formats.append({
                    "quality": quality_label,
                    "ext": "MP4",
                    "format_id": str(display_res),
                    "height": display_res,
                    "size": format_bytes(filesize),
                    "note": "Crisp" if display_res >= 720 else "Fast"
                })

        video_formats.sort(key=lambda x: x.get('height', 0), reverse=True)

        if not video_formats:
            video_formats.extend([
                {"quality": "1080p Full HD", "ext": "MP4", "format_id": "1080", "height": 1080, "size": "Crisp MP4", "note": "High Quality"},
                {"quality": "720p HD", "ext": "MP4", "format_id": "720", "height": 720, "size": "Fast MP4", "note": "Standard"},
                {"quality": "480p SD", "ext": "MP4", "format_id": "480", "height": 480, "size": "Light MP4", "note": "Fast"},
            ])

        audio_formats.append({
            "quality": "High Quality (320 kbps)",
            "ext": "MP3",
            "format_id": "bestaudio/best",
            "size": "~4 MB"
        })
        audio_formats.append({
            "quality": "Standard (128 kbps)",
            "ext": "MP3",
            "format_id": "worstaudio/bestaudio",
            "size": "~2 MB"
        })

        return {
            "title": title,
            "thumbnail": thumbnail,
            "duration": duration,
            "uploader": uploader,
            "extractor": info.get('extractor_key', 'General'),
            "video_formats": video_formats,
            "audio_formats": audio_formats,
        }

    except Exception as e:
        err = str(e)
        if "unavailable" in err.lower() or "dastiyab" in err.lower():
            detail = "Yeh video YouTube par unavailable ya delete ho chuki hai. Bara-e-karam YouTube par chalne wali koi doosri video try karein."
        elif "bot" in err.lower() or "sign in" in err.lower():
            detail = "YouTube bot verification trigger ho gaya hai. Bara-e-karam YouTube Cookies add karein."
        else:
            detail = f"Error extracting video: {err}"
        raise HTTPException(status_code=400, detail=detail)


@app.get("/api/download")
def download_video(
    background_tasks: BackgroundTasks,
    url: str = Query(...),
    format_id: str = Query("best"),
    type: str = Query("video", pattern="^(video|audio)$")
):
    """
    Downloads and streams the video or audio file to the user's browser.
    Uses resilient resolution selectors so no stream format errors occur on datacenter IPs.
    """
    out_template = str(TEMP_DIR / "%(id)s_%(title).50s.%(ext)s")
    extra_opts = {'outtmpl': out_template}

    if type == "audio":
        extra_opts['format'] = 'bestaudio/best'
        extra_opts['postprocessors'] = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }]
    else:
        # Multi-tier fallback format selector for maximum reliability across YouTube and social platforms
        if format_id.isdigit():
            h = int(format_id)
            format_selector = (
                f"bestvideo[height<={h}]+bestaudio/"
                f"best[height<={h}]/"
                f"bestvideo+bestaudio/"
                f"best"
            )
        else:
            format_selector = "bestvideo+bestaudio/best"

        extra_opts['format'] = format_selector
        extra_opts['merge_output_format'] = 'mp4'

    try:
        info, ydl = extract_info_with_fallback(url, download=True, extra_opts=extra_opts)
        filename = ydl.prepare_filename(info)

        base, orig_ext = os.path.splitext(filename)
        if type == "audio":
            cand = f"{base}.mp3"
            final_file = cand if os.path.exists(cand) else filename
            media_type = "audio/mpeg"
            raw_title = info.get('title', 'audio')
            safe_title = "".join(c for c in raw_title if c.isalnum() or c in (' ', '_', '-')).strip()[:40] or "audio"
            download_name = f"{safe_title}.mp3"
        else:
            # Check for merged mp4, mkv, webm, or original extension
            found = None
            for ext in [".mp4", ".mkv", ".webm", orig_ext]:
                cand = f"{base}{ext}"
                if os.path.exists(cand):
                    found = cand
                    break
            final_file = found or filename
            media_type = "video/mp4" if final_file.endswith(".mp4") else "video/x-matroska" if final_file.endswith(".mkv") else "video/webm"
            raw_title = info.get('title', 'video')
            safe_title = "".join(c for c in raw_title if c.isalnum() or c in (' ', '_', '-')).strip()[:40] or "video"
            download_name = f"{safe_title}{os.path.splitext(final_file)[1]}"

        if not os.path.exists(final_file):
            raise HTTPException(status_code=500, detail="Downloaded file could not be prepared.")

        background_tasks.add_task(cleanup_file, final_file)

        return FileResponse(
            path=final_file,
            media_type=media_type,
            filename=download_name
        )

    except Exception as e:
        err = str(e)
        if "unavailable" in err.lower() or "dastiyab" in err.lower():
            detail = "Download failed: Yeh video YouTube par unavailable ya delete ho chuki hai."
        elif "requested format is not available" in err.lower():
            detail = "Download failed: Yeh format is video ke liye available nahi hai ya video remove ho chuki hai."
        else:
            detail = f"Download failed: {err}"
        raise HTTPException(status_code=500, detail=detail)


# Embedded Production Frontend JavaScript (No Demo Mode, Direct Live Railway Calls + YouTube Cookie Setup)
JS_CODE = """// OmniSave Production Frontend Logic (Live Railway Connected)
const API_BASE = window.location.origin.includes('http')
  ? window.location.origin
  : 'https://omnisave-video-downloader-production.up.railway.app';

let currentVideoData = null;

document.addEventListener('DOMContentLoaded', () => {
  lucide.createIcons();
  checkCookiesStatus();

  const urlInput = document.getElementById('video-url');
  const clearBtn = document.getElementById('clear-btn');

  if (urlInput && clearBtn) {
    urlInput.addEventListener('input', () => {
      if (urlInput.value.trim().length > 0) {
        clearBtn.classList.remove('hidden');
      } else {
        clearBtn.classList.add('hidden');
      }
    });
  }
});

async function checkCookiesStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/cookies/status`);
    if (!res.ok) return;
    const data = await res.json();
    const badge = document.getElementById('cookie-status-text');
    const dot = document.getElementById('cookie-status-dot');
    if (badge && dot) {
      if (data.configured) {
        badge.innerText = 'YT Cookies Active';
        dot.className = 'w-2 h-2 rounded-full bg-emerald-400';
      } else {
        badge.innerText = 'YT Cookies Setup';
        dot.className = 'w-2 h-2 rounded-full bg-amber-400';
      }
    }
  } catch (e) {
    // ignore status check error
  }
}

function openCookieModal() {
  const modal = document.getElementById('cookie-modal');
  if (modal) {
    modal.classList.remove('hidden');
    lucide.createIcons();
  }
}

function closeCookieModal() {
  const modal = document.getElementById('cookie-modal');
  if (modal) {
    modal.classList.add('hidden');
  }
}

async function saveCookies() {
  const input = document.getElementById('cookie-textarea');
  const msgBox = document.getElementById('cookie-save-msg');
  if (!input || !input.value.trim()) {
    alert('Bara-e-karam YouTube cookies paste karein.');
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/cookies`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cookies: input.value.trim() })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || 'Cookies save nahi ho sakein.');
    }
    if (data.status === 'warning') {
      if (msgBox) {
        msgBox.className = 'text-xs text-amber-300 bg-amber-500/20 border border-amber-500/40 p-2.5 rounded-lg font-medium mt-2 leading-relaxed';
        msgBox.innerText = data.message;
        msgBox.classList.remove('hidden');
      }
      return;
    }
    if (msgBox) {
      msgBox.className = 'text-xs text-emerald-400 font-medium mt-2';
      msgBox.innerText = data.message || 'Cookies saved!';
      msgBox.classList.remove('hidden');
    }
    await checkCookiesStatus();
    const hasMissing = data.check && data.check.missing && data.check.missing.length > 0;
    setTimeout(() => {
      closeCookieModal();
      const urlInput = document.getElementById('video-url');
      if (urlInput && urlInput.value.trim()) {
        fetchVideoInfo();
      }
    }, hasMissing ? 4000 : 900);
  } catch (err) {
    if (msgBox) {
      msgBox.className = 'text-xs text-red-400 font-medium mt-2';
      msgBox.innerText = err.message;
      msgBox.classList.remove('hidden');
    }
  }
}

async function clearCookies() {
  try {
    await fetch(`${API_BASE}/api/cookies`, { method: 'DELETE' });
    const input = document.getElementById('cookie-textarea');
    if (input) input.value = '';
    await checkCookiesStatus();
    closeCookieModal();
  } catch (e) {}
}

async function pasteClipboard() {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      const input = document.getElementById('video-url');
      input.value = text.trim();
      document.getElementById('clear-btn').classList.remove('hidden');
      input.focus();
    }
  } catch (err) {
    alert('Clipboard read permission denied. Please paste manually (Ctrl+V).');
  }
}

function clearInput() {
  const input = document.getElementById('video-url');
  input.value = '';
  document.getElementById('clear-btn').classList.add('hidden');
  document.getElementById('error-card').classList.add('hidden');
  document.getElementById('result-card').classList.add('hidden');
  input.focus();
}

function switchTab(type) {
  const videoBtn = document.getElementById('tab-video-btn');
  const audioBtn = document.getElementById('tab-audio-btn');
  const videoFormats = document.getElementById('video-formats');
  const audioFormats = document.getElementById('audio-formats');

  if (type === 'video') {
    videoBtn.className = 'px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition';
    audioBtn.className = 'px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition';
    videoFormats.classList.remove('hidden');
    audioFormats.classList.add('hidden');
  } else {
    audioBtn.className = 'px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition';
    videoBtn.className = 'px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition';
    audioFormats.classList.remove('hidden');
    videoFormats.classList.add('hidden');
  }
}

function detectPlatform(url) {
  const u = url.toLowerCase();
  if (u.includes('youtube.com') || u.includes('youtu.be')) {
    return { name: 'YouTube', color: 'bg-red-600' };
  }
  if (u.includes('tiktok.com')) {
    return { name: 'TikTok', color: 'bg-emerald-600' };
  }
  if (u.includes('instagram.com')) {
    return { name: 'Instagram', color: 'bg-gradient-to-r from-purple-500 to-pink-500' };
  }
  if (u.includes('facebook.com') || u.includes('fb.watch')) {
    return { name: 'Facebook', color: 'bg-blue-600' };
  }
  return { name: 'Social Video', color: 'bg-indigo-600' };
}

async function fetchVideoInfo() {
  const urlInput = document.getElementById('video-url');
  const url = urlInput.value.trim();
  const errorCard = document.getElementById('error-card');
  const resultCard = document.getElementById('result-card');
  const btnSpinner = document.getElementById('btn-spinner');
  const btnText = document.getElementById('btn-text');
  const btnIcon = document.getElementById('btn-icon');

  if (!url) {
    showError('Bara-e-karam koi valid video URL paste karein.');
    return;
  }

  errorCard.classList.add('hidden');
  resultCard.classList.add('hidden');
  btnSpinner.classList.remove('hidden');
  btnIcon.classList.add('hidden');
  btnText.innerText = 'Extracting...';

  try {
    const response = await fetch(`${API_BASE}/api/info?url=${encodeURIComponent(url)}`, {
      method: 'GET',
      headers: { 'Accept': 'application/json' }
    });

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error(errData.detail || `Server error (${response.status}): Video extract nahi ho saki.`);
    }

    const data = await response.json();
    currentVideoData = data;
    renderVideoResult(data, url);

  } catch (error) {
    console.error('API Error:', error);
    showError(error.message || 'Server se connection establish nahi ho saka. Barah-e-karam link check karein.');
  } finally {
    btnSpinner.classList.add('hidden');
    btnIcon.classList.remove('hidden');
    btnText.innerText = 'Download Now';
  }
}

function renderVideoResult(data, sourceUrl) {
  const resultCard = document.getElementById('result-card');
  const platform = detectPlatform(sourceUrl);

  document.getElementById('res-thumbnail').src = data.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600&auto=format&fit=crop';
  document.getElementById('res-title').innerText = data.title || 'Extracted Social Video';
  document.getElementById('res-author').innerText = data.uploader || 'Creator';
  document.getElementById('res-duration').innerText = formatDuration(data.duration);

  const badge = document.getElementById('res-platform-badge');
  badge.className = `absolute top-2 left-2 px-2.5 py-0.5 rounded-md text-[11px] font-bold uppercase tracking-wider text-white flex items-center gap-1 ${platform.color}`;
  document.getElementById('res-platform-text').innerText = platform.name;

  const videoContainer = document.getElementById('video-formats');
  videoContainer.innerHTML = '';

  const formats = data.video_formats && data.video_formats.length > 0 ? data.video_formats : [
    { quality: 'Best Quality (Original)', ext: 'MP4', format_id: 'best', size: 'HD', note: 'Original' }
  ];

  formats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-blue-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-blue-500/20 text-blue-400 border border-blue-500/30">
          ${f.ext || 'MP4'}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200 flex items-center gap-2">
            ${f.quality}
            ${f.note ? `<span class="text-[10px] text-gray-400 font-normal px-1.5 py-0.2 bg-gray-700 rounded">${f.note}</span>` : ''}
          </div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'video', this)" 
        class="px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-blue-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download</span>
      </button>
    `;
    videoContainer.appendChild(item);
  });

  const audioContainer = document.getElementById('audio-formats');
  audioContainer.innerHTML = '';

  const audioFormats = data.audio_formats && data.audio_formats.length > 0 ? data.audio_formats : [
    { quality: 'High Quality (320 kbps)', ext: 'MP3', format_id: 'bestaudio/best', size: 'Audio' }
  ];

  audioFormats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-violet-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-purple-500/20 text-purple-400 border border-purple-500/30">
          ${f.ext || 'MP3'}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200">${f.quality}</div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'audio', this)" 
        class="px-4 py-2 bg-gradient-to-r from-purple-600 to-indigo-600 hover:from-purple-500 hover:to-indigo-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-purple-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download MP3</span>
      </button>
    `;
    audioContainer.appendChild(item);
  });

  resultCard.classList.remove('hidden');
  lucide.createIcons();
  resultCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function downloadMedia(encodedUrl, formatId, type, btnElement) {
  if (btnElement) {
    const originalContent = btnElement.innerHTML;
    btnElement.disabled = true;
    btnElement.classList.add('opacity-75');
    btnElement.innerHTML = `
      <div class="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin"></div>
      <span>Starting...</span>
    `;

    setTimeout(() => {
      btnElement.disabled = false;
      btnElement.classList.remove('opacity-75');
      btnElement.innerHTML = originalContent;
      lucide.createIcons();
    }, 4500);
  }

  const downloadUrl = `${API_BASE}/api/download?url=${encodedUrl}&format_id=${encodeURIComponent(formatId)}&type=${type}`;
  window.location.href = downloadUrl;
}

function showError(msg) {
  const errorCard = document.getElementById('error-card');
  const errorMsg = document.getElementById('error-msg');
  const cookieFixBtn = document.getElementById('error-cookie-btn');
  errorMsg.innerText = msg;
  if (cookieFixBtn) {
    if (msg.toLowerCase().includes('bot') || msg.toLowerCase().includes('cookies') || msg.toLowerCase().includes('sign in')) {
      cookieFixBtn.classList.remove('hidden');
    } else {
      cookieFixBtn.classList.add('hidden');
    }
  }
  errorCard.classList.remove('hidden');
  errorCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function formatDuration(sec) {
  if (!sec) return '00:00';
  const mins = Math.floor(sec / 60);
  const remainder = Math.floor(sec % 60);
  return `${mins.toString().padStart(2, '0')}:${remainder.toString().padStart(2, '0')}`;
}
"""

HTML_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>OmniSave - Universal Social Video Downloader</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://unpkg.com/lucide@latest"></script>
  <script>
    tailwind.config = {{
      darkMode: 'class',
      theme: {{
        extend: {{
          colors: {{
            brand: {{
              50: '#eff6ff',
              500: '#3b82f6',
              600: '#2563eb',
              700: '#1d4ed8',
            }},
            dark: {{
              900: '#0b0f19',
              800: '#111827',
              700: '#1f2937',
              600: '#374151'
            }}
          }}
        }}
      }}
    }}
  </script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&display=swap');
    body {{
      font-family: 'Plus Jakarta Sans', sans-serif;
    }}
    .glassmorphism {{
      background: rgba(17, 24, 39, 0.75);
      backdrop-filter: blur(16px);
      -webkit-backdrop-filter: blur(16px);
      border: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .gradient-glow {{
      background: radial-gradient(circle at 50% 0%, rgba(59, 130, 246, 0.25) 0%, rgba(139, 92, 246, 0.15) 35%, transparent 70%);
    }}
  </style>
</head>
<body class="bg-dark-900 text-gray-100 min-h-screen flex flex-col relative overflow-x-hidden">
  <div class="absolute top-0 left-1/2 -translate-x-1/2 w-full max-w-7xl h-[500px] gradient-glow pointer-events-none -z-10"></div>

  <header class="w-full border-b border-gray-800/80 sticky top-0 bg-dark-900/80 backdrop-blur-md z-40">
    <div class="max-w-6xl mx-auto px-4 h-16 flex items-center justify-between">
      <div class="flex items-center space-x-3 cursor-pointer" onclick="location.reload()">
        <div class="w-10 h-10 rounded-xl bg-gradient-to-tr from-blue-600 via-indigo-600 to-violet-500 flex items-center justify-center shadow-lg shadow-blue-500/20">
          <i data-lucide="download-cloud" class="w-5 h-5 text-white"></i>
        </div>
        <span class="text-xl font-bold tracking-tight bg-gradient-to-r from-white via-gray-200 to-blue-400 bg-clip-text text-transparent">
          OmniSave<span class="text-blue-500">.io</span>
        </span>
      </div>

      <nav class="hidden md:flex items-center space-x-6 text-sm text-gray-400 font-medium">
        <a href="#how-it-works" class="hover:text-white transition">How it Works</a>
        <a href="#faq" class="hover:text-white transition">FAQ</a>
      </nav>

      <div class="flex items-center space-x-2.5">
        <button
          onclick="openCookieModal()"
          class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-gray-800 hover:bg-gray-700 text-gray-200 border border-gray-700 transition cursor-pointer"
          title="Configure YouTube Cookies for Cloud Anti-Bot Bypass"
        >
          <span id="cookie-status-dot" class="w-2 h-2 rounded-full bg-amber-400"></span>
          <span id="cookie-status-text">YT Cookies Setup</span>
        </button>
        <span class="hidden sm:inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
          <span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
          Live Production API
        </span>
      </div>
    </div>
  </header>

  <main class="flex-grow max-w-4xl mx-auto px-4 py-12 md:py-16 w-full">
    <div class="text-center space-y-4 mb-10">
      <div class="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full bg-blue-500/10 border border-blue-500/20 text-blue-400 text-xs font-medium uppercase tracking-wider">
        <i data-lucide="sparkles" class="w-3.5 h-3.5"></i>
        All-in-One Social Video Downloader
      </div>
      <h1 class="text-3xl sm:text-5xl md:text-6xl font-extrabold tracking-tight text-white">
        Download Videos from <br class="hidden sm:inline">
        <span class="bg-gradient-to-r from-red-500 via-pink-500 to-blue-500 bg-clip-text text-transparent">
          Any Social Platform
        </span>
      </h1>
      <p class="text-gray-400 max-w-xl mx-auto text-base sm:text-lg">
        TikTok, YouTube, Facebook, and Instagram videos download karein bina watermark ke, high resolution (1080p, 720p, MP3) format mn.
      </p>
    </div>

    <div class="glassmorphism p-2 sm:p-3 rounded-2xl shadow-2xl mb-8">
      <form id="download-form" class="flex flex-col sm:flex-row items-center gap-2" onsubmit="event.preventDefault(); fetchVideoInfo();">
        <div class="relative flex-grow w-full flex items-center">
          <div class="absolute left-4 text-gray-500 pointer-events-none">
            <i data-lucide="link-2" class="w-5 h-5"></i>
          </div>
          <input 
            type="url" 
            id="video-url" 
            required 
            placeholder="Paste video link here (YouTube, TikTok, Facebook, Instagram)..." 
            class="w-full bg-dark-800/90 text-white placeholder-gray-500 text-sm sm:text-base pl-12 pr-28 py-4 rounded-xl border border-gray-700/60 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20 transition"
          >
          <div class="absolute right-3 flex items-center space-x-1.5">
            <button 
              type="button" 
              id="clear-btn" 
              onclick="clearInput()" 
              title="Clear" 
              class="hidden p-1.5 text-gray-400 hover:text-white rounded-lg hover:bg-gray-700 transition"
            >
              <i data-lucide="x" class="w-4 h-4"></i>
            </button>
            <button 
              type="button" 
              id="paste-btn" 
              onclick="pasteClipboard()" 
              class="inline-flex items-center gap-1 px-3 py-1.5 text-xs font-semibold bg-gray-700/70 hover:bg-gray-700 text-gray-200 rounded-lg border border-gray-600/50 transition cursor-pointer"
            >
              <i data-lucide="clipboard" class="w-3.5 h-3.5"></i>
              Paste
            </button>
          </div>
        </div>

        <button 
          type="submit" 
          id="fetch-btn" 
          class="w-full sm:w-auto px-7 py-4 bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white font-semibold rounded-xl flex items-center justify-center gap-2 shadow-lg shadow-blue-600/30 transition transform active:scale-95 whitespace-nowrap"
        >
          <span id="btn-text">Download Now</span>
          <i data-lucide="arrow-right" id="btn-icon" class="w-5 h-5"></i>
          <div id="btn-spinner" class="hidden w-5 h-5 border-2 border-white border-t-transparent rounded-full animate-spin"></div>
        </button>
      </form>

      <div class="flex flex-wrap items-center justify-center gap-3 pt-3.5 pb-1 text-xs text-gray-400">
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="youtube" class="w-4 h-4 text-red-500"></i> YouTube
        </span>
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="music-2" class="w-4 h-4 text-cyan-400"></i> TikTok (No Watermark)
        </span>
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="instagram" class="w-4 h-4 text-pink-500"></i> Instagram Reels
        </span>
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="facebook" class="w-4 h-4 text-blue-500"></i> Facebook
        </span>
      </div>
    </div>

    <div id="error-card" class="hidden mb-8 p-4 rounded-xl bg-red-500/10 border border-red-500/30 text-red-400 flex items-start gap-3">
      <i data-lucide="alert-circle" class="w-5 h-5 flex-shrink-0 mt-0.5"></i>
      <div class="flex-grow">
        <h4 class="font-semibold text-sm">Download Error</h4>
        <p id="error-msg" class="text-xs text-red-300/90 mt-0.5">Link invalid hai ya video private hai. Bara-e-karam link check karein.</p>
        <button
          id="error-cookie-btn"
          onclick="openCookieModal()"
          class="hidden mt-3 px-3.5 py-1.5 bg-red-500/20 hover:bg-red-500/30 text-red-200 border border-red-500/40 rounded-lg text-xs font-semibold inline-flex items-center gap-1.5 transition cursor-pointer"
        >
          <i data-lucide="key" class="w-3.5 h-3.5"></i>
          YouTube Anti-Bot Cookies Add Karein (1-Minute Fix)
        </button>
      </div>
    </div>

    <div id="result-card" class="hidden glassmorphism rounded-2xl p-6 sm:p-8 shadow-2xl mb-12 border border-gray-800 transition-all">
      <div class="flex flex-col lg:flex-row gap-6 items-start">
        <div class="relative w-full lg:w-72 flex-shrink-0 rounded-xl overflow-hidden bg-black/50 aspect-video shadow-md border border-gray-700/50">
          <img id="res-thumbnail" src="" alt="Thumbnail" class="w-full h-full object-cover">
          <div class="absolute bottom-2 right-2 px-2 py-0.5 rounded-md bg-black/80 text-[11px] font-mono text-white">
            <span id="res-duration">00:00</span>
          </div>
          <div id="res-platform-badge" class="absolute top-2 left-2 px-2.5 py-0.5 rounded-md text-[11px] font-bold uppercase tracking-wider bg-red-600 text-white flex items-center gap-1">
            <span id="res-platform-text">YouTube</span>
          </div>
        </div>

        <div class="flex-grow w-full">
          <h2 id="res-title" class="text-lg sm:text-xl font-bold text-white leading-snug line-clamp-2 mb-2">
            Video Title
          </h2>
          <div class="flex items-center gap-4 text-xs text-gray-400 mb-5">
            <span class="flex items-center gap-1">
              <i data-lucide="user" class="w-3.5 h-3.5 text-gray-500"></i>
              <span id="res-author">Author</span>
            </span>
            <span class="flex items-center gap-1">
              <i data-lucide="check-circle" class="w-3.5 h-3.5 text-emerald-400"></i>
              <span id="res-views">Direct HD Stream</span>
            </span>
          </div>

          <div class="flex border-b border-gray-700/60 mb-4 gap-2">
            <button 
              id="tab-video-btn" 
              onclick="switchTab('video')" 
              class="px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition"
            >
              <i data-lucide="video" class="w-4 h-4"></i>
              Video (MP4)
            </button>
            <button 
              id="tab-audio-btn" 
              onclick="switchTab('audio')" 
              class="px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition"
            >
              <i data-lucide="music" class="w-4 h-4"></i>
              Audio (MP3)
            </button>
          </div>

          <div id="video-formats" class="space-y-2.5"></div>
          <div id="audio-formats" class="hidden space-y-2.5"></div>
        </div>
      </div>
    </div>

    <div id="how-it-works" class="grid grid-cols-1 md:grid-cols-3 gap-6 pt-6 mb-16">
      <div class="glassmorphism p-6 rounded-2xl border border-gray-800 text-center">
        <div class="w-12 h-12 rounded-xl bg-blue-500/10 border border-blue-500/20 text-blue-400 flex items-center justify-center mx-auto mb-4">
          <i data-lucide="copy" class="w-6 h-6"></i>
        </div>
        <h3 class="font-bold text-white text-base mb-1">1. Copy Video URL</h3>
        <p class="text-xs text-gray-400 leading-relaxed">
          TikTok, YouTube Shorts, Instagram Reels ya Facebook video ka link copy karein.
        </p>
      </div>

      <div class="glassmorphism p-6 rounded-2xl border border-gray-800 text-center">
        <div class="w-12 h-12 rounded-xl bg-indigo-500/10 border border-indigo-500/20 text-indigo-400 flex items-center justify-center mx-auto mb-4">
          <i data-lucide="sliders" class="w-6 h-6"></i>
        </div>
        <h3 class="font-bold text-white text-base mb-1">2. Choose Format</h3>
        <p class="text-xs text-gray-400 leading-relaxed">
          Apni marzi ka format aur quality select karein jesy 1080p, 720p, ya direct MP3 Audio.
        </p>
      </div>

      <div class="glassmorphism p-6 rounded-2xl border border-gray-800 text-center">
        <div class="w-12 h-12 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-400 flex items-center justify-center mx-auto mb-4">
          <i data-lucide="check-circle-2" class="w-6 h-6"></i>
        </div>
        <h3 class="font-bold text-white text-base mb-1">3. Fast Download</h3>
        <p class="text-xs text-gray-400 leading-relaxed">
          High-speed download button dabayein or video bina kisi watermark ke save karein.
        </p>
      </div>
    </div>

    <div id="faq" class="glassmorphism p-8 rounded-2xl border border-gray-800 mb-12">
      <h3 class="text-xl font-bold text-white mb-6 flex items-center gap-2">
        <i data-lucide="help-circle" class="w-5 h-5 text-blue-400"></i>
        Aksar Poochey Janay Walay Sawalat (FAQ)
      </h3>
      <div class="space-y-4 text-sm">
        <div class="border-b border-gray-800/80 pb-3">
          <h4 class="font-semibold text-gray-200 mb-1">Kia ye website bilkul free ha?</h4>
          <p class="text-xs text-gray-400">Ji haan! Ye tool 100% free hai aur koi subscription ya account creation ki zaroorat nahi hai.</p>
        </div>
        <div class="border-b border-gray-800/80 pb-3">
          <h4 class="font-semibold text-gray-200 mb-1">Kia TikTok videos bina watermark ke download hongi?</h4>
          <p class="text-xs text-gray-400">Beshak, hamara backend scraper TikTok ki original HD video directly extract karta hai bina kisi watermark ke.</p>
        </div>
        <div class="border-b border-gray-800/80 pb-3">
          <h4 class="font-semibold text-gray-200 mb-1">Download kahan save hoga?</h4>
          <p class="text-xs text-gray-400">Aap k browser ka default Downloads folder (mobile ya PC) mn video direct save ho jayegi.</p>
        </div>
      </div>
    </div>
  </main>

  <!-- YouTube Anti-Bot Cookie Setup Modal -->
  <div id="cookie-modal" class="hidden fixed inset-0 bg-black/75 backdrop-blur-sm z-50 flex items-center justify-center p-4">
    <div class="glassmorphism max-w-lg w-full rounded-2xl p-6 border border-gray-700 shadow-2xl">
      <div class="flex items-center justify-between mb-4">
        <h3 class="text-lg font-bold text-white flex items-center gap-2">
          <i data-lucide="shield-check" class="w-5 h-5 text-emerald-400"></i>
          YouTube Cloud Anti-Bot Cookies Setup
        </h3>
        <button onclick="closeCookieModal()" class="text-gray-400 hover:text-white p-1 rounded-lg">
          <i data-lucide="x" class="w-5 h-5"></i>
        </button>
      </div>
      <p class="text-xs text-gray-300 leading-relaxed mb-3">
        Agar Railway ke cloud IP par YouTube <b>"Sign in to confirm you're not a bot"</b> dikhaye, to apni YouTube cookies yahan paste kar dein (Netscape <code>cookies.txt</code>, <b>Cookie-Editor JSON</b>, ya raw Cookie header):
      </p>
      <ol class="text-xs text-gray-400 list-decimal list-inside space-y-1.5 mb-4">
        <li>Chrome mn <b><a href="https://www.youtube.com" target="_blank" class="text-blue-400 underline font-semibold">https://www.youtube.com</a></b> open karein (google.com par nahi, youtube.com par kholna hai).</li>
        <li>YouTube page par extension icon par click kar ke <b>Export / Copy</b> karein (domain .youtube.com hona chahiye).</li>
        <li>Niche box mn paste kar ke <b>Save Cookies</b> par click karein.</li>
      </ol>
      <textarea
        id="cookie-textarea"
        rows="6"
        placeholder="# Netscape HTTP Cookie File&#10;.youtube.com&#9;TRUE&#9;/&#9;TRUE&#9;... (ya JSON / Cookie header paste karein)"
        class="w-full bg-dark-900/90 text-gray-200 font-mono text-xs p-3 rounded-xl border border-gray-700 focus:border-blue-500 focus:outline-none"
      ></textarea>
      <div id="cookie-save-msg" class="hidden"></div>
      <div class="flex items-center justify-between mt-4 pt-2 border-t border-gray-800">
        <button
          onclick="clearCookies()"
          class="px-3 py-2 text-xs font-medium text-red-400 hover:text-red-300 transition cursor-pointer"
        >
          Clear Saved Cookies
        </button>
        <div class="flex items-center gap-2">
          <button
            onclick="closeCookieModal()"
            class="px-4 py-2 text-xs font-semibold text-gray-300 hover:text-white bg-gray-800 rounded-lg transition cursor-pointer"
          >
            Cancel
          </button>
          <button
            onclick="saveCookies()"
            class="px-5 py-2 text-xs font-semibold text-white bg-blue-600 hover:bg-blue-500 rounded-lg shadow-lg shadow-blue-600/30 transition cursor-pointer"
          >
            Save Cookies
          </button>
        </div>
      </div>
    </div>
  </div>

  <footer class="w-full border-t border-gray-800/80 py-8 bg-dark-900 text-center text-xs text-gray-500">
    <div class="max-w-6xl mx-auto px-4 flex flex-col sm:flex-row items-center justify-between gap-4">
      <p>&copy; 2026 OmniSave Downloader. All rights reserved.</p>
      <p class="text-gray-600">Educational purpose only. Respect platform copyright & terms of service.</p>
    </div>
  </footer>

  <script>
{JS_CODE}
  </script>
</body>
</html>
"""


@app.get("/")
def serve_index():
    return HTMLResponse(content=HTML_PAGE, headers=NO_CACHE_HEADERS)


@app.get("/app.js")
def serve_app_js():
    return Response(content=JS_CODE, media_type="application/javascript", headers=NO_CACHE_HEADERS)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
