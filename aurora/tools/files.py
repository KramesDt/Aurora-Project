"""Finding files and folders."""

from __future__ import annotations

import fnmatch
import os
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from aurora.tools.registry import ToolError, tool

# Overwritten from config at startup (see Agent.__init__).
SKIP_DIRS: set[str] = {"node_modules", ".git", ".venv", "venv", "__pycache__", ".cache", "snap",
                       "go/pkg", "site-packages", ".next"}

SEARCH_SECONDS = 8.0


def find_paths(query: str, kind: str = "any", root: str | Path = "~", limit: int = 20,
               include_hidden: bool = False) -> list[Path]:
    """Search `root` breadth-first for names matching `query` (substring, or glob if it
    has * ? or [). Shallow matches are found first, so a time limit still finds the
    likely target. Results are ranked: exact name, then prefix, then shallower paths.
    """
    root_path = Path(os.path.expanduser(str(root))).resolve()
    if not root_path.is_dir():
        raise ToolError(f"'{root}' is not a folder.")
    q = query.lower().strip()
    if not q:
        raise ToolError("Empty search query.")
    is_glob = any(c in q for c in "*?[")
    show_hidden = include_hidden or q.startswith(".")
    home = Path.home()

    hits: list[tuple[int, int, str]] = []
    exact = 0
    deadline = time.monotonic() + SEARCH_SECONDS
    queue: deque[tuple[str, int]] = deque([(str(root_path), 0)])

    while queue and time.monotonic() < deadline:
        current, depth = queue.popleft()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if not show_hidden and name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                rel = os.path.relpath(entry.path, home) if entry.path.startswith(str(home)) else ""
                if name in SKIP_DIRS or rel in SKIP_DIRS:
                    continue
                queue.append((entry.path, depth + 1))
            if (is_dir and kind == "file") or (not is_dir and kind == "folder"):
                continue
            lname = name.lower()
            if is_glob:
                if not fnmatch.fnmatch(lname, q):
                    continue
                rank = 1
            elif lname == q or os.path.splitext(lname)[0] == q:
                rank = 0
            elif lname.startswith(q):
                rank = 1
            elif q in lname:
                rank = 2
            else:
                continue
            hits.append((rank, depth, entry.path))
            exact += rank == 0
        # Enough exact matches: no need to keep digging deeper.
        if exact >= limit:
            break

    hits.sort()
    return [Path(p) for _, _, p in hits[:limit]]


def _describe(p: Path) -> str:
    try:
        st = p.stat()
    except OSError:
        return str(p)
    when = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
    if p.is_dir():
        return f"{p}/  (folder, modified {when})"
    size = st.st_size
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            break
        size /= 1024
    return f"{p}  ({size:.0f} {unit}, modified {when})"


@tool(
    "search_files",
    "Search for files or folders by name under a folder (default: the home folder). "
    "The query is a case-insensitive part of the name, or a glob like '*.pdf'. "
    "Hidden folders and junk like node_modules are skipped.",
    {
        "query": {"type": "string", "description": "Part of the name, or a glob pattern."},
        "kind": {"type": "string", "enum": ["any", "file", "folder"], "description": "Default 'any'."},
        "path": {"type": "string", "description": "Folder to search in. Default '~'."},
        "limit": {"type": "integer", "description": "Max results, default 20."},
    },
    ["query"],
)
def search_files(query: str, kind: str = "any", path: str = "~", limit: int = 20) -> str:
    start = time.monotonic()
    results = find_paths(query, kind=kind, root=path, limit=max(1, min(limit, 100)))
    timed_out = time.monotonic() - start >= SEARCH_SECONDS
    if not results:
        note = " (search stopped early: the folder is large; try a narrower path)" if timed_out else ""
        return f"Nothing named like '{query}' found under {path}.{note}"
    lines = [_describe(p) for p in results]
    if timed_out:
        lines.append("(Search stopped early; there may be more matches.)")
    return "\n".join(lines)
