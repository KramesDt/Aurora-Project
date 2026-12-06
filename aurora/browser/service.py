"""Aurora's own browser: Playwright Chromium with a persistent profile (its own logins,
separate from the user's Firefox).

Playwright's sync API must be used from the thread that started it, but requests come
from the popup's worker thread and the voice thread, so one dedicated thread owns the
browser and everything else submits work to it.
"""

from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("aurora.browser")

PROFILE_DIR = Path.home() / ".local/share/aurora/browser-profile"

# Marks the visible, interactive elements with data-aurora-ref="N" and describes them.
SNAPSHOT_JS = r"""
() => {
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, summary, ' +
    '[role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], [role=radio], ' +
    '[role=option], [role=switch], [role=combobox], [role=searchbox], [role=textbox], [contenteditable=true]';
  document.querySelectorAll('[data-aurora-ref]').forEach(e => e.removeAttribute('data-aurora-ref'));
  const out = [];
  const seen = new Set();
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    if (r.bottom < -200 || r.top > innerHeight * 2.5) continue;  // around the viewport
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || el.getAttribute('role') || '').toLowerCase();
    let label = el.getAttribute('aria-label') || el.innerText || '';
    if (!label.trim() && (tag === 'input' || tag === 'textarea'))
      label = el.getAttribute('placeholder') || el.getAttribute('name') || '';
    if (!label.trim()) label = el.getAttribute('title') || el.getAttribute('alt') ||
      (el.querySelector('img') && el.querySelector('img').getAttribute('alt')) || '';
    label = label.trim().replace(/\s+/g, ' ').slice(0, 80);
    const href = tag === 'a' ? el.href : '';
    if (!label && href) label = href.replace(/^https?:\/\//, '').slice(0, 60);
    if (!label) continue;
    const key = tag + '|' + label + '|' + href;
    if (seen.has(key)) continue;
    seen.add(key);
    const ref = out.length + 1;
    el.setAttribute('data-aurora-ref', String(ref));
    const value = (tag === 'input' || tag === 'textarea') && type !== 'password' ? (el.value || '') : '';
    out.push({ref, tag, type, label, href, value: value.slice(0, 60),
              disabled: !!el.disabled, checked: el.checked === true});
    if (out.length >= 120) break;
  }
  return out;
}
"""

TEXT_JS = r"""
() => {
  const main = document.querySelector('main, [role=main], article') || document.body;
  return (main.innerText || document.body.innerText || '').replace(/\n{3,}/g, '\n\n').trim();
}
"""


@dataclass
class Snapshot:
    title: str
    url: str
    text: str
    elements: list[dict[str, Any]] = field(default_factory=list)


class BrowserService:
    def __init__(self, headless: bool = False, profile_dir: Path = PROFILE_DIR):
        self.headless = headless
        self.profile_dir = profile_dir
        self._jobs: queue.Queue[tuple[Callable, Future] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.elements: dict[int, dict[str, Any]] = {}  # last snapshot's elements, by ref

    # ----- public -----

    def run(self, fn: Callable[[Any], Any], timeout: float = 90) -> Any:
        """Run fn(page) on the browser thread and return its result."""
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True, name="browser")
                self._thread.start()
        fut: Future = Future()
        self._jobs.put((fn, fut))
        return fut.result(timeout=timeout)

    def close(self) -> None:
        if self._thread and self._thread.is_alive():
            self._jobs.put(None)

    # ----- browser thread -----

    def _loop(self) -> None:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        context = None
        try:
            while True:
                job = self._jobs.get()
                if job is None:
                    break
                fn, fut = job
                try:
                    if context is None or not self._alive(context):
                        context = self._launch(pw)
                    fut.set_result(fn(self._current_page(context)))
                except Exception as e:
                    log.warning("browser job failed: %s", e)
                    if context is not None and not self._alive(context):
                        context = None
                    fut.set_exception(e)
        finally:
            try:
                if context is not None:
                    context.close()
            finally:
                pw.stop()

    def _launch(self, pw):
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        log.info("starting browser (headless=%s)", self.headless)
        context = pw.chromium.launch_persistent_context(
            str(self.profile_dir), headless=self.headless, viewport=None,
            args=["--window-size=1280,900"], locale="en-US")
        context.set_default_timeout(15000)
        self._page = context.pages[0] if context.pages else context.new_page()
        context.on("page", self._on_new_page)
        return context

    def _on_new_page(self, page) -> None:
        self._page = page  # follow links that open a new tab

    def _current_page(self, context):
        page = getattr(self, "_page", None)
        if page is None or page.is_closed():
            open_pages = [p for p in context.pages if not p.is_closed()]
            page = open_pages[-1] if open_pages else context.new_page()
            self._page = page
        return page

    @staticmethod
    def _alive(context) -> bool:
        try:
            context.pages  # noqa: B018
            return context.browser is None or context.browser.is_connected()
        except Exception:
            return False

    # ----- helpers used inside jobs (browser thread) -----

    def snapshot(self, page) -> Snapshot:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
            page.wait_for_load_state("networkidle", timeout=2500)
        except Exception:
            pass  # busy pages never go idle; read what's there
        elements = page.evaluate(SNAPSHOT_JS)
        self.elements = {e["ref"]: e for e in elements}
        return Snapshot(page.title(), page.url, page.evaluate(TEXT_JS), elements)
