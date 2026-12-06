"""Media playback (MPRIS over D-Bus), music, and volume (PipeWire via wpctl)."""

from __future__ import annotations

import re
import subprocess
import urllib.parse
from pathlib import Path

from aurora.tools.registry import ToolError, tool

AUDIO_EXTS = {".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wav", ".wma"}
MUSIC_DIR = Path.home() / "Music"
MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"

# Where to look when ~/Music has no match. Overwritten from config at startup.
MUSIC_SERVICE = "spotify"
SERVICES = {
    "spotify": ("Spotify", "https://open.spotify.com", "https://open.spotify.com/search/{q}"),
    "youtube_music": ("YouTube Music", "https://music.youtube.com", "https://music.youtube.com/search?q={q}"),
}


# ---------- MPRIS ----------

def _bus():
    try:
        from gi.repository import Gio
    except ImportError as e:  # venv created without --system-site-packages
        raise ToolError("PyGObject (gi) isn't available, so media control can't reach D-Bus.") from e
    return Gio, Gio.bus_get_sync(Gio.BusType.SESSION, None)


def _call(bus, Gio, name, path, iface, method, params=None):
    return bus.call_sync(name, path, iface, method, params, None, Gio.DBusCallFlags.NONE, 3000, None)


def _players() -> list[str]:
    Gio, bus = _bus()
    names = _call(bus, Gio, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                  "org.freedesktop.DBus", "ListNames").unpack()[0]
    return [n for n in names if n.startswith(MPRIS_PREFIX)]


def _prop(player: str, prop: str):
    from gi.repository import GLib
    Gio, bus = _bus()
    try:
        return _call(bus, Gio, player, MPRIS_PATH, "org.freedesktop.DBus.Properties", "Get",
                     GLib.Variant("(ss)", (PLAYER_IFACE, prop))).unpack()[0]
    except Exception:
        return None


def _active_player() -> str | None:
    players = _players()
    if not players:
        return None
    for p in players:
        if _prop(p, "PlaybackStatus") == "Playing":
            return p
    return players[0]


def _now_playing(player: str) -> str:
    meta = _prop(player, "Metadata") or {}
    title = meta.get("xesam:title") or "unknown track"
    artists = meta.get("xesam:artist") or []
    status = _prop(player, "PlaybackStatus") or "Unknown"
    app = player.removeprefix(MPRIS_PREFIX).split(".")[0]
    by = f" by {', '.join(artists)}" if artists else ""
    return f"{app}: {status} — {title}{by}"


@tool(
    "media_control",
    "Control whatever media is playing (Spotify, browser video, Rhythmbox, etc.): "
    "play, pause, toggle, next, previous, or status (what's playing).",
    {"action": {"type": "string", "enum": ["play", "pause", "toggle", "next", "previous", "status"]}},
    ["action"],
)
def media_control(action: str) -> str:
    player = _active_player()
    if not player:
        sp = _spotify()
        if sp:  # e.g. Spotify playing on a phone or speaker
            return sp.now_playing() if action == "status" else sp.control(action)
        return "No media player is running."
    if action == "status":
        return _now_playing(player)
    method = {"play": "Play", "pause": "Pause", "toggle": "PlayPause",
              "next": "Next", "previous": "Previous"}[action]
    Gio, bus = _bus()
    try:
        _call(bus, Gio, player, MPRIS_PATH, PLAYER_IFACE, method)
    except Exception as e:
        raise ToolError(f"The player refused '{action}': {e}") from e
    return f"Done ({action}). " + _now_playing(player)


# ---------- Music ----------

def _local_tracks(query: str) -> list[Path]:
    if not MUSIC_DIR.is_dir():
        return []
    q = query.lower()
    tracks = sorted(p for p in MUSIC_DIR.rglob("*") if p.suffix.lower() in AUDIO_EXTS)
    # Match the query against the path below ~/Music (covers artist/album folders and titles).
    return [p for p in tracks if q in str(p.relative_to(MUSIC_DIR)).lower()]


def _rhythmbox(*args: str) -> None:
    subprocess.Popen(["rhythmbox-client", *args], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _open_url(url: str) -> None:
    subprocess.Popen(["gio", "open", url], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _spotify():
    """The Spotify Web API module if Aurora is connected to it (Premium), else None."""
    if MUSIC_SERVICE != "spotify":
        return None
    from aurora.integrations import spotify
    return spotify if spotify.is_configured() else None


@tool(
    "play_music",
    "Play music. With no query, resumes playback. With a query, plays it on Spotify (in the "
    "user's browser web player), or from ~/Music if the song is there. 'kind' says what the "
    "query is when it matters: e.g. kind='artist' for 'play Burna Boy', 'playlist' for the "
    "user's own playlists, 'liked' for their Liked Songs.",
    {"query": {"type": "string", "description": "Optional song / artist / album / playlist."},
     "kind": {"type": "string", "enum": ["any", "track", "artist", "album", "playlist", "liked"]}},
)
def play_music(query: str = "", kind: str = "any") -> str:
    query = query.strip()
    service_name, home_url, search_url = SERVICES.get(MUSIC_SERVICE, SERVICES["spotify"])
    sp = _spotify()
    if not query and kind != "liked":
        if _active_player():
            return media_control("play")
        if sp:
            return sp.play()
        _open_url(home_url)
        return f"Opened {service_name} in the browser; the user may need to press play."

    tracks = _local_tracks(query) if query else []
    if tracks and kind in ("any", "track"):
        _rhythmbox("--play-uri", tracks[0].as_uri())
        if len(tracks) > 1:
            _rhythmbox("--enqueue", *(t.as_uri() for t in tracks[1:50]))
        return f"Playing {tracks[0].stem}" + (f" (+{len(tracks) - 1} queued)" if len(tracks) > 1 else "") + "."

    if sp:
        return sp.play(query, kind)
    _open_url(search_url.format(q=urllib.parse.quote(query)))
    return (f"Opened a {service_name} search for '{query}' in the browser. Spotify isn't connected "
            "(aurora --setup-spotify), so the user needs to click the result to start it.")


@tool("queue_music", "Add a song to the Spotify queue (plays after the current one).",
      {"query": {"type": "string", "description": "Song, optionally with the artist."}}, ["query"])
def queue_music(query: str) -> str:
    sp = _spotify()
    if not sp:
        raise ToolError("Queueing needs Spotify connected (aurora --setup-spotify).")
    return sp.queue(query)


@tool("music_shuffle", "Turn Spotify shuffle on or off.",
      {"on": {"type": "boolean"}}, ["on"])
def music_shuffle(on: bool) -> str:
    sp = _spotify()
    if not sp:
        raise ToolError("Shuffle needs Spotify connected (aurora --setup-spotify).")
    return sp.set_shuffle(on)


# ---------- Volume ----------

SINK = "@DEFAULT_AUDIO_SINK@"


def _wpctl(*args: str) -> str:
    r = subprocess.run(["wpctl", *args], capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        raise ToolError(f"wpctl failed: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def _volume_status() -> str:
    out = _wpctl("get-volume", SINK)  # e.g. "Volume: 0.45 [MUTED]"
    m = re.search(r"([\d.]+)", out)
    pct = round(float(m.group(1)) * 100) if m else "?"
    return f"Volume is {pct}%" + (" (muted)" if "MUTED" in out else "") + "."


@tool(
    "set_volume",
    "Get or change the system output volume. Use 'level' for an absolute percent, 'change' "
    "for a relative step (e.g. -10), or 'mute'. Call with no arguments to read the volume.",
    {
        "level": {"type": "integer", "description": "Absolute volume 0-100."},
        "change": {"type": "integer", "description": "Relative change in percent, e.g. 10 or -10."},
        "mute": {"type": "string", "enum": ["on", "off", "toggle"]},
    },
)
def set_volume(level: int | None = None, change: int | None = None, mute: str | None = None) -> str:
    if level is not None:
        _wpctl("set-volume", "-l", "1.0", SINK, f"{max(0, min(level, 100))}%")
    elif change is not None:
        sign = "+" if change >= 0 else "-"
        _wpctl("set-volume", "-l", "1.0", SINK, f"{abs(change)}%{sign}")
    if mute is not None:
        _wpctl("set-mute", SINK, {"on": "1", "off": "0", "toggle": "toggle"}[mute])
    return _volume_status()
