"""Spotify Web API (needs Premium): search, then play on the user's Spotify web player.

Setup (`aurora --setup-spotify`): the user creates a Spotify developer app, gives Aurora
its Client ID, and logs in once in the browser (PKCE: no client secret is stored). The
refresh token is kept in ~/.config/aurora/spotify-token.json (chmod 600).

Development Mode apps (2026 rules): owner must have Premium, search returns at most 10
results per type, playlist contents only for the user's own playlists, no popularity.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import logging
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from typing import Any

from aurora.config import CONFIG_DIR
from aurora.tools.registry import ToolError

log = logging.getLogger("aurora.spotify")

REDIRECT_PORT = 8898
REDIRECT_URI = f"http://127.0.0.1:{REDIRECT_PORT}/callback"
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
          "playlist-read-private playlist-read-collaborative user-library-read")
TOKEN_PATH = CONFIG_DIR / "spotify-token.json"
API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"
WEB_PLAYER = "https://open.spotify.com"


class SpotifyError(ToolError):
    pass


# ---------- auth ----------

def _post_form(url: str, data: dict[str, str]) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SpotifyError(f"Spotify login failed: {e.code} {e.read()[:200].decode(errors='replace')}") from None


def _save_token(tok: dict, client_id: str) -> None:
    old = _load_token() or {}
    data = {
        "client_id": client_id,
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token") or old.get("refresh_token"),
        "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60,
    }
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.touch(mode=0o600, exist_ok=True)
    TOKEN_PATH.chmod(0o600)
    TOKEN_PATH.write_text(json.dumps(data))


def _load_token() -> dict | None:
    try:
        return json.loads(TOKEN_PATH.read_text())
    except (OSError, ValueError):
        return None


def is_configured() -> bool:
    tok = _load_token()
    return bool(tok and tok.get("refresh_token"))


def login(client_id: str, open_browser=None) -> str:
    """Authorization Code with PKCE through a one-shot local web server. Returns a message."""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not self.path.startswith("/callback"):
                self.send_response(404)
                self.end_headers()
                return
            if query.get("state", [""])[0] != state:
                result["error"] = "state mismatch"
            elif "error" in query:
                result["error"] = query["error"][0]
            else:
                result["code"] = query.get("code", [""])[0]
            ok = "code" in result
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("<h2>Aurora is connected to Spotify. You can close this tab.</h2>" if ok else
                              f"<h2>Spotify login failed: {result.get('error')}</h2>").encode())
            done.set()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"{ACCOUNTS}/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT_URI,
        "code_challenge_method": "S256", "code_challenge": challenge, "scope": SCOPES, "state": state})
    (open_browser or _open)(url)
    try:
        if not done.wait(300):
            raise SpotifyError("Timed out waiting for the Spotify login (5 minutes).")
    finally:
        server.shutdown()
    if "code" not in result:
        raise SpotifyError(f"Spotify login failed: {result.get('error')}")
    tok = _post_form(f"{ACCOUNTS}/api/token", {
        "grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT_URI,
        "client_id": client_id, "code_verifier": verifier})
    _save_token(tok, client_id)
    return "Connected to Spotify."


def _access_token() -> str:
    tok = _load_token()
    if not tok or not tok.get("refresh_token"):
        raise SpotifyError("Spotify isn't connected. Run `aurora --setup-spotify`.")
    if time.time() < tok.get("expires_at", 0):
        return tok["access_token"]
    new = _post_form(f"{ACCOUNTS}/api/token", {
        "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": tok["client_id"]})
    _save_token(new, tok["client_id"])
    return new["access_token"]


# ---------- API ----------

def api(method: str, path: str, params: dict | None = None, body: Any = None) -> Any:
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else (b"" if method in ("PUT", "POST") else None)
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        try:
            detail = json.loads(detail)["error"]["message"]
        except Exception:
            pass
        if e.code == 404 and "device" in str(detail).lower():
            raise SpotifyError("No active Spotify player.") from None
        if e.code == 403 and "premium" in str(detail).lower():
            raise SpotifyError("Spotify says this needs Premium.") from None
        raise SpotifyError(f"Spotify API error {e.code}: {detail}") from None


def _norm(s: str) -> str:
    return " ".join("".join(c for c in s.lower() if c.isalnum() or c.isspace()).split())


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _describe(item: dict) -> str:
    kind = item["type"]
    if kind == "track":
        return f"“{item['name']}” by {', '.join(a['name'] for a in item['artists'])}"
    if kind == "album":
        return f"the album “{item['name']}” by {', '.join(a['name'] for a in item['artists'])}"
    if kind == "artist":
        return f"{item['name']}"
    if kind == "playlist":
        return f"the playlist “{item['name']}”"
    return item.get("name", kind)


def _my_playlist(query: str) -> dict | None:
    data = api("GET", "/me/playlists", {"limit": 50})
    best, score = None, 0.0
    q = _norm(query).replace("playlist", "").strip()
    for p in (data or {}).get("items", []):
        if not p:
            continue
        s = 1.0 if _norm(p["name"]) == q else _sim(p["name"], q)
        if s > score:
            best, score = p, s
    return best if score >= 0.75 else None


def find(query: str, kind: str = "any") -> dict:
    """Pick the best item for a spoken request. kind: any|track|artist|album|playlist|liked."""
    q = query.strip()
    if kind == "liked" or _norm(q) in ("liked songs", "my liked songs", "my likes", "favourites", "favorites"):
        return {"type": "liked", "name": "your Liked Songs"}
    if kind in ("playlist", "any") and ("playlist" in q.lower() or kind == "playlist"):
        mine = _my_playlist(q)
        if mine:
            return mine
    types = ["track", "artist", "album", "playlist"] if kind == "any" else [kind]
    data = api("GET", "/search", {"q": q.replace("playlist", "").strip() or q, "type": ",".join(types),
                                  "limit": 5})
    found = {t: [i for i in (data.get(f"{t}s") or {}).get("items", []) if i] for t in types}
    if kind != "any":
        if not found[kind]:
            raise SpotifyError(f"Nothing on Spotify matched '{query}'.")
        return found[kind][0]
    # "Burna Boy" → the artist; "Last Last" → the track; "Love, Damini album" → the album.
    artists = found.get("artist", [])
    if artists and _sim(artists[0]["name"], q) >= 0.85:
        return artists[0]
    if "album" in q.lower() and found.get("album"):
        return found["album"][0]
    if found.get("track"):
        return found["track"][0]
    for t in ("artist", "album", "playlist"):
        if found.get(t):
            return found[t][0]
    raise SpotifyError(f"Nothing on Spotify matched '{query}'.")


def devices() -> list[dict]:
    return (api("GET", "/me/player/devices") or {}).get("devices", [])


def _pick_device(devs: list[dict]) -> dict | None:
    usable = [d for d in devs if not d.get("is_restricted")]
    for d in usable:
        if d.get("is_active"):
            return d
    for d in usable:  # prefer the web player in the user's browser
        if "web player" in d.get("name", "").lower() or d.get("type") == "Computer":
            return d
    return usable[0] if usable else None


def _open(url: str) -> None:
    subprocess.Popen(["gio", "open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def ensure_device(wait: float = 20.0) -> tuple[dict, bool]:
    """A device to play on. Opens the web player in the user's browser if none is running.
    Returns (device, just_opened)."""
    dev = _pick_device(devices())
    if dev:
        return dev, False
    _open(WEB_PLAYER)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(2)
        dev = _pick_device(devices())
        if dev:
            return dev, True
    raise SpotifyError("Opened Spotify in the browser, but it didn't show up as a player yet "
                       "(it may need you to log in). Try again in a moment.")


def play(query: str = "", kind: str = "any") -> str:
    if not query:
        dev, opened = ensure_device()
        api("PUT", "/me/player/play", {"device_id": dev["id"]})
        return f"Resumed Spotify on {dev['name']}."
    item = find(query, kind)
    dev, opened = ensure_device()
    if item["type"] == "liked":
        tracks = [t["track"]["uri"] for t in (api("GET", "/me/tracks", {"limit": 50}) or {}).get("items", [])
                  if t.get("track")]
        if not tracks:
            raise SpotifyError("Your Liked Songs list is empty.")
        body: dict[str, Any] = {"uris": tracks}
    elif item["type"] == "track":
        body = {"uris": [item["uri"]]}
    else:
        body = {"context_uri": item["uri"]}
    if not dev.get("is_active"):
        api("PUT", "/me/player", body={"device_ids": [dev["id"]], "play": False})
        time.sleep(0.8)
    api("PUT", "/me/player/play", {"device_id": dev["id"]}, body)
    note = (" (I opened the Spotify web player; if nothing plays, click anywhere in its tab once — "
            "browsers block sound until you interact with a page)") if opened else ""
    return f"Playing {_describe(item)} on {dev['name']}{note}."


def queue(query: str) -> str:
    item = find(query, "track")
    api("POST", "/me/player/queue", {"uri": item["uri"]})
    return f"Queued {_describe(item)}."


def now_playing() -> str:
    state = api("GET", "/me/player")
    if not state or not state.get("item"):
        return "Nothing is playing on Spotify."
    item = state["item"]
    status = "Playing" if state.get("is_playing") else "Paused"
    extra = f" on {state['device']['name']}" if state.get("device") else ""
    return f"{status}: {_describe(item)}{extra}."


def control(action: str) -> str:
    dev = _pick_device(devices())
    if not dev:
        raise SpotifyError("No active Spotify player.")
    p = {"device_id": dev["id"]}
    if action == "pause":
        api("PUT", "/me/player/pause", p)
    elif action in ("play", "toggle"):
        state = api("GET", "/me/player") or {}
        api("PUT", "/me/player/pause" if (action == "toggle" and state.get("is_playing")) else "/me/player/play", p)
    elif action == "next":
        api("POST", "/me/player/next", p)
    elif action == "previous":
        api("POST", "/me/player/previous", p)
    time.sleep(0.6)
    return now_playing()


def set_shuffle(on: bool) -> str:
    api("PUT", "/me/player/shuffle", {"state": "true" if on else "false"})
    return f"Shuffle {'on' if on else 'off'}."
