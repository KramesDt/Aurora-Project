"""Web tools: quick search/read without a browser, Aurora's own browser for doing things
on websites, and opening links in the user's Firefox."""

from __future__ import annotations

import html
import re
import subprocess
import urllib.parse
from html.parser import HTMLParser

from aurora.browser.service import BrowserService, Snapshot
from aurora.tools.registry import ToolError, tool

HEADLESS = False  # set from config by the agent
_service: BrowserService | None = None

TEXT_CHUNK = 3000
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0 Safari/537.36")


def service() -> BrowserService:
    global _service
    if _service is None:
        _service = BrowserService(headless=HEADLESS)
    return _service


def shutdown() -> None:
    if _service is not None:
        _service.close()


# ---------- formatting ----------

def _element_line(e: dict) -> str:
    kind = e["type"] if e["tag"] in ("input",) else e["tag"]
    kind = {"a": "link", "textarea": "text box", "select": "dropdown"}.get(kind, kind)
    extra = []
    if e.get("value"):
        extra.append(f"value: {e['value']!r}")
    if e.get("checked"):
        extra.append("checked")
    if e.get("disabled"):
        extra.append("disabled")
    return f"[{e['ref']}] {kind} \"{e['label']}\"" + (f" ({', '.join(extra)})" if extra else "")


def _summary(snap: Snapshot, part: int = 1) -> str:
    chunks = max(1, -(-len(snap.text) // TEXT_CHUNK))
    part = max(1, min(part, chunks))
    text = snap.text[(part - 1) * TEXT_CHUNK: part * TEXT_CHUNK]
    more = f"\n(Text part {part} of {chunks}; call browser_read with part={part + 1} for more.)" if part < chunks else ""
    elements = "\n".join(_element_line(e) for e in snap.elements[:80])
    return (f"Page: {snap.title}\nURL: {snap.url}\n\n--- text ---\n{text}{more}\n\n"
            f"--- clickable / typeable (use the [number] with browser_click / browser_type) ---\n"
            f"{elements or '(none found)'}")


def _looks_like_url(s: str) -> bool:
    return bool(re.match(r"^(https?://|www\.)", s) or re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", s))


def _normalize_url(s: str) -> str:
    s = s.strip()
    if _looks_like_url(s):
        return s if s.startswith("http") else "https://" + s
    return "https://duckduckgo.com/?q=" + urllib.parse.quote(s)


# ---------- quick web (no browser) ----------

class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer", "form"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.depth = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.depth:
            self.parts.append(data)

    def text(self) -> str:
        t = re.sub(r"[ \t\r\f\v]+", " ", "".join(self.parts))
        lines = [l.strip() for l in t.splitlines() if l.strip()]
        return "\n".join(_drop_menus(lines))


def _drop_menus(lines: list[str], short: int = 30, run: int = 6) -> list[str]:
    """Drop runs of many very short lines (menus, language lists, link bars)."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        j = i
        while j < len(lines) and len(lines[j]) <= short:
            j += 1
        if j - i >= run:
            i = j
            continue
        out.extend(lines[i:max(j, i + 1)])
        i = max(j, i + 1)
    return out


class _Response:
    def __init__(self, url: str, content_type: str, text: str):
        self.url, self.content_type, self.text = url, content_type, text


def _http_get(url: str, params: dict | None = None) -> _Response:
    """GET with a browser-like User-Agent (stdlib only); raises on HTTP errors."""
    import urllib.request
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
        return _Response(r.geturl(), r.headers.get("Content-Type", ""), raw.decode(charset, "replace"))


RESULTS_JS = r"""
() => [...document.querySelectorAll('article[data-testid=result], li[data-layout=organic] article')]
  .slice(0, 8).map(a => {
    const link = a.querySelector('a[data-testid=result-title-a]') || a.querySelector('h2 a');
    const snip = a.querySelector('[data-result=snippet]') || a.querySelector('div[class*=snippet]');
    return {title: link ? link.innerText.trim() : '', url: link ? link.href : '',
            snippet: snip ? snip.innerText.trim().replace(/\s+/g, ' ') : ''};
  }).filter(r => r.url)
"""


@tool("web_search",
      "Search the web and return the top results (title, link, snippet), using Aurora's browser. "
      "Follow up with read_webpage (or browser_open) for details.",
      {"query": {"type": "string"}}, ["query"])
def web_search(query: str) -> str:
    svc = service()
    url = "https://duckduckgo.com/?q=" + urllib.parse.quote(query) + "&ia=web"

    def job(page):
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector("article[data-testid=result]", timeout=10000)
        except Exception:
            pass
        results = page.evaluate(RESULTS_JS)
        return results, (None if results else svc.snapshot(page))

    results, page_snapshot = svc.run(job)
    if not results:
        # Often a "are you a robot?" check: the user can solve it in Aurora's browser window.
        return ("No result list found. The search engine may be showing a check page, which the "
                "user can complete in Aurora's browser window. Current page:\n\n" + _summary(page_snapshot))
    return "\n".join(f"{i}. {r['title']}\n   {r['url']}\n   {r['snippet'][:300]}"
                     for i, r in enumerate(results, 1))


@tool("read_webpage",
      "Fetch a web page and return its readable text (no browser window). For pages that need "
      "logins, scripts or clicking, use browser_open instead.",
      {"url": {"type": "string"},
       "part": {"type": "integer", "description": "Which 6000-character part of the text (from 1)."}},
      ["url"])
def read_webpage(url: str, part: int = 1) -> str:
    try:
        r = _http_get(_normalize_url(url))
    except Exception as e:
        raise ToolError(f"Couldn't fetch {url}: {e}") from e
    if r.content_type and "html" not in r.content_type:
        return r.text[:6000]
    body = r.text
    for tag in ("main", "article"):  # skip menus and sidebars when the page marks its content
        m = re.search(rf"<{tag}[\s>].*</{tag}>", body, re.S | re.I)
        if m and len(m.group(0)) > 2000:
            head = re.search(r"<title[^>]*>.*?</title>", body, re.S | re.I)
            body = (head.group(0) if head else "") + m.group(0)
            break
    parser = _TextExtractor()
    parser.feed(body)
    text = parser.text()
    if len(text) < 200:
        return (f"The page returned almost no text ({len(text)} characters); it probably needs "
                f"JavaScript. Use browser_open instead.\n{text}")
    size = 6000
    chunks = max(1, -(-len(text) // size))
    part = max(1, min(part, chunks))
    tail = f"\n(Part {part} of {chunks}.)" if chunks > 1 else ""
    return f"{parser.title.strip()}\n{r.url}\n\n{text[(part - 1) * size: part * size]}{tail}"


@tool("open_url", "Open a link in the user's own browser (Firefox), for them to look at.",
      {"url": {"type": "string"}}, ["url"])
def open_url(url: str) -> str:
    url = _normalize_url(url)
    subprocess.Popen(["gio", "open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return f"Opened {url} in the user's browser."


# ---------- Aurora's browser ----------

@tool("browser_open",
      "Open a URL (or search for words) in Aurora's own browser window, to do things on websites: "
      "click, fill in forms, log in. Returns the page text and numbered clickable/typeable elements.",
      {"url": {"type": "string", "description": "A URL, or words to search for."}}, ["url"])
def browser_open(url: str) -> str:
    target = _normalize_url(url)
    svc = service()

    def job(page):
        page.goto(target, wait_until="domcontentloaded", timeout=30000)
        return svc.snapshot(page)

    return _summary(svc.run(job))


@tool("browser_read", "Read the current page in Aurora's browser again (after it changed, or more text).",
      {"part": {"type": "integer", "description": "Which part of a long page's text (from 1)."}})
def browser_read(part: int = 1) -> str:
    svc = service()
    return _summary(svc.run(lambda page: svc.snapshot(page)), part)


_RISKY_LABEL = re.compile(
    r"\b(buy|purchase|pay|checkout|check out|place order|order now|send|post|publish|tweet|reply|"
    r"submit|delete|remove|unsubscribe|confirm|transfer|withdraw|subscribe|book|reserve|donate|"
    r"sign out|log out|logout|accept)\b", re.I)


def _element(ref: int) -> dict | None:
    return service().elements.get(ref) if _service else None


def _click_risk(args: dict) -> str | None:
    e = _element(args.get("ref", -1))
    if e and _RISKY_LABEL.search(e["label"]):
        return f"“{e['label']}” may send, buy or delete something"
    return None


def _click_prompt(args: dict) -> str:
    e = _element(args.get("ref", -1))
    return f"Click “{e['label']}” in Aurora's browser" if e else f"Click element {args.get('ref')} in Aurora's browser"


@tool("browser_click", "Click an element in Aurora's browser by its [number] from the last page read.",
      {"ref": {"type": "integer"}}, ["ref"], confirm_if=_click_risk, prompt=_click_prompt)
def browser_click(ref: int) -> str:
    svc = service()

    def job(page):
        loc = page.locator(f'[data-aurora-ref="{ref}"]')
        if loc.count() == 0:
            raise ToolError(f"Element [{ref}] isn't on the page any more; call browser_read.")
        loc.first.click(timeout=10000)
        page.wait_for_timeout(600)
        return svc.snapshot(svc._current_page(page.context))

    return _summary(svc.run(job))


_SENSITIVE_FIELD = re.compile(r"card|cvv|cvc|iban|account number|routing|security code|expir", re.I)


def _type_secret(args: dict) -> bool:
    e = _element(args.get("ref", -1))
    return bool(e and (e["type"] == "password" or _SENSITIVE_FIELD.search(e["label"])))


def _type_risk(args: dict) -> str | None:
    if _type_secret(args):
        return "it's a password or payment field"
    return None


def _type_prompt(args: dict) -> str:
    e = _element(args.get("ref", -1))
    shown = "••••" if _type_secret(args) else f"“{str(args.get('text', ''))[:60]}”"
    where = f"“{e['label']}”" if e else f"field {args.get('ref')}"
    return f"Type {shown} into {where}" + (" and press Enter" if args.get("submit") else "")


@tool("browser_type",
      "Type into a text field in Aurora's browser by its [number]; replaces what's there. "
      "submit=true presses Enter afterwards (e.g. to search).",
      {"ref": {"type": "integer"}, "text": {"type": "string"}, "submit": {"type": "boolean"}},
      ["ref", "text"], confirm_if=_type_risk, prompt=_type_prompt,
      redact=lambda a: {**a, "text": "••••"} if _type_secret(a) else a)
def browser_type(ref: int, text: str, submit: bool = False) -> str:
    svc = service()

    def job(page):
        loc = page.locator(f'[data-aurora-ref="{ref}"]')
        if loc.count() == 0:
            raise ToolError(f"Element [{ref}] isn't on the page any more; call browser_read.")
        el = loc.first
        tag = el.evaluate("e => e.tagName.toLowerCase()")
        if tag == "select":
            el.select_option(label=text)
        else:
            el.fill(text, timeout=10000)
            if submit:
                el.press("Enter")
                page.wait_for_timeout(1000)
        return svc.snapshot(svc._current_page(page.context))

    return _summary(svc.run(job))


@tool("browser_back", "Go back to the previous page in Aurora's browser.")
def browser_back() -> str:
    svc = service()

    def job(page):
        page.go_back(wait_until="domcontentloaded")
        return svc.snapshot(page)

    return _summary(svc.run(job))


@tool("browser_look",
      "Ask a vision model about what Aurora's browser page looks like (images, layout, charts, "
      "captchas): for when the page text isn't enough.",
      {"question": {"type": "string"}}, ["question"])
def browser_look(question: str) -> str:
    from aurora.core import vision
    from aurora.tools import screen
    path = screen.SHOT_PATH.with_name("browser.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    service().run(lambda page: page.screenshot(path=str(path)))
    return vision.ask_about_image(screen._config(), vision.load_image(path), question)
