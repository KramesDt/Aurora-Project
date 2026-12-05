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


@tool(
    "play_music",
    "Play music. With no query, resumes the current player (or starts Rhythmbox). With a "
    "query (song, artist, album), plays matching files from ~/Music; if none match, opens a "
    "YouTube Music search for it in the browser.",
    {"query": {"type": "string", "description": "Optional song / artist / album."}},
)
def play_music(query: str = "") -> str:
    query = query.strip()
    if not query:
        player = _active_player()
        if player:
            return media_control("play")
        _rhythmbox("--play")
        return "Started Rhythmbox and pressed play."

    tracks = _local_tracks(query)
    if tracks:
        _rhythmbox("--play-uri", tracks[0].as_uri())
        if len(tracks) > 1:
            _rhythmbox("--enqueue", *(t.as_uri() for t in tracks[1:50]))
        return f"Playing {tracks[0].stem}" + (f" (+{len(tracks) - 1} queued)" if len(tracks) > 1 else "") + "."

    url = "https://music.youtube.com/search?q=" + urllib.parse.quote(query)
    subprocess.Popen(["gio", "open", url], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return (f"No local music matches '{query}', so I opened a YouTube Music search for it. "
            "The user needs to click a result to start playback.")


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
