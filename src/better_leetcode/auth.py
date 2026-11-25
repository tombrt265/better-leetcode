"""Your leetcode.com login, read from a browser's cookie store on disk.

There is no OAuth or API key for LeetCode, so we reuse the session of a browser where you're
logged in. The browser doesn't have to be running: browser_cookie3 reads its cookie database
directly (Chromium-based browsers encrypt it with a key from your desktop keyring).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import browser_cookie3

DOMAIN = "leetcode.com"
# browser_cookie3 loader name -> display name, roughly in order of popularity on Linux
BROWSERS = {
    "chromium": "Chromium",
    "chrome": "Chrome",
    "brave": "Brave",
    "vivaldi": "Vivaldi",
    "edge": "Edge",
    "opera": "Opera",
    "firefox": "Firefox",
    "librewolf": "LibreWolf",
    "zen": "Zen",
}


@dataclass(frozen=True)
class Session:
    session: str  # LEETCODE_SESSION cookie
    csrftoken: str
    browser: str  # display name of the browser it came from
    expires: float | None

    @property
    def cookie_header(self) -> str:
        return f"LEETCODE_SESSION={self.session}; csrftoken={self.csrftoken}"


_lock = threading.Lock()
_cached: Session | None = None
_loaded = False
last_error: str | None = None  # why no session was found, for the UI


def _from_browser(loader: str, name: str) -> Session | None:
    jar = getattr(browser_cookie3, loader)(domain_name=DOMAIN)
    now = time.time()
    found: dict[str, tuple[str, float | None]] = {}
    for c in jar:
        if c.name in ("LEETCODE_SESSION", "csrftoken") and not (c.expires and c.expires < now):
            found[c.name] = (c.value, c.expires)
    if "LEETCODE_SESSION" in found and "csrftoken" in found:
        value, expires = found["LEETCODE_SESSION"]
        return Session(value, found["csrftoken"][0], name, expires)
    return None


def _find() -> Session | None:
    global last_error
    sessions: list[Session] = []
    errors: list[str] = []
    for loader, name in BROWSERS.items():
        if not hasattr(browser_cookie3, loader):
            continue
        try:
            s = _from_browser(loader, name)
        except browser_cookie3.BrowserCookieError:
            continue  # browser not installed / no profile
        except Exception as exc:  # noqa: BLE001 - e.g. locked keyring, locked database
            errors.append(f"{name}: {exc}")
            continue
        if s:
            sessions.append(s)
    if not sessions:
        last_error = "; ".join(errors) or "no browser is logged in to leetcode.com"
        return None
    last_error = None
    # several browsers logged in: take the session that lives longest (most recently refreshed)
    return max(sessions, key=lambda s: s.expires or 0)


def get_session(reload: bool = False) -> Session | None:
    """The browser session (cached after the first lookup), or None if you aren't logged in anywhere."""
    global _cached, _loaded
    with _lock:
        if reload or not _loaded:
            _cached = _find()
            _loaded = True
        return _cached


def peek() -> Session | None:
    """The session if it has already been looked up, without touching the browser (never blocks)."""
    return _cached if _loaded else None


def forget() -> None:
    """Drop the cached session (e.g. LeetCode rejected it); the next get_session() re-reads the browser."""
    global _loaded
    with _lock:
        _loaded = False
