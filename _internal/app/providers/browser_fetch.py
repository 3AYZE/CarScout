from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import requests


CHALLENGE_MARKERS = (
    "verify you are human",
    "access denied",
    "unusual traffic",
    "enable javascript and cookies to continue",
    "px-captcha",
    "press and hold to confirm",
    "bots use duckduckgo too",
    "select all squares containing a duck",
)


@dataclass
class FetchResult:
    html: str
    mode: str  # requests | browser | memory-cache
    final_url: str


class HybridFetcher:
    """Fast public-page fetcher with an *opt-in* browser fallback.

    Normal inventory searches never spawn Edge/Chrome automatically. Browser-assisted
    access is reserved for explicit one-off operations such as importing a listing URL.
    This keeps searches responsive and prevents several 30+ second headless-browser
    processes from running at once when a marketplace blocks automated access.
    """

    def __init__(self, headers: dict[str, str], timeout: int = 7, profile_name: str = "default"):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(headers)
        self._browser = self._find_browser()
        self._cache: dict[str, tuple[float, FetchResult]] = {}
        if os.name == "nt":
            root = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CarScoutFree" / "browser_profiles"
        else:
            root = Path.home() / ".carscoutfree" / "browser_profiles"
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in profile_name) or "default"
        self._profile = root / safe
        self._profile.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _find_browser() -> str | None:
        candidates: list[str] = []
        if os.name == "nt":
            roots = [
                os.environ.get("PROGRAMFILES(X86)"),
                os.environ.get("PROGRAMFILES"),
                os.environ.get("LOCALAPPDATA"),
            ]
            for root in [x for x in roots if x]:
                candidates.extend([
                    str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                    str(Path(root) / "Chromium" / "Application" / "chrome.exe"),
                ])
        else:
            for name in (
                "microsoft-edge", "microsoft-edge-stable", "google-chrome",
                "google-chrome-stable", "chromium", "chromium-browser",
            ):
                p = shutil.which(name)
                if p:
                    candidates.append(p)

        for p in candidates:
            if p and Path(p).exists():
                return p
        return None

    @staticmethod
    def _looks_blocked(html: str) -> bool:
        low = (html or "").lower()
        return not low.strip() or any(marker in low for marker in CHALLENGE_MARKERS)

    def requests_fetch(self, url: str) -> FetchResult:
        r = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        if r.status_code in {401, 403, 429, 503}:
            raise RuntimeError(f"HTTP {r.status_code}")
        r.raise_for_status()
        html = r.text
        if self._looks_blocked(html):
            raise RuntimeError("challenge/access page returned")
        return FetchResult(html=html, mode="requests", final_url=r.url)

    def browser_fetch(self, url: str, *, wait_ms: int = 2500) -> FetchResult:
        if not self._browser:
            raise RuntimeError("Microsoft Edge or Google Chrome was not found for browser-assisted access")

        cmd = [
            self._browser,
            "--headless=new",
            "--disable-gpu",
            "--disable-software-rasterizer",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-features=Translate,OptimizationHints,MediaRouter",
            "--disable-blink-features=AutomationControlled",
            "--window-size=1600,1000",
            f"--virtual-time-budget={max(1000, int(wait_ms))}",
            f"--user-data-dir={self._profile}",
            "--dump-dom",
            url,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        cp = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(self.timeout + 10, 20),
            creationflags=creationflags,
            check=False,
        )
        html = cp.stdout or ""
        if cp.returncode != 0 and not html.strip():
            detail = (cp.stderr or "").strip().splitlines()
            tail = detail[-1] if detail else f"browser exited with code {cp.returncode}"
            raise RuntimeError(tail[:240])
        if self._looks_blocked(html):
            raise RuntimeError("browser-assisted request still received an access/challenge page")
        return FetchResult(html=html, mode="browser", final_url=url)

    @staticmethod
    def _validate_markers(result: FetchResult, expected_markers: Iterable[str]) -> FetchResult:
        markers = tuple(expected_markers)
        if markers:
            low = result.html.lower()
            if not any(m.lower() in low for m in markers):
                raise RuntimeError("page loaded but expected inventory markers were missing")
        return result

    def fetch(
        self,
        url: str,
        *,
        expected_markers: Iterable[str] = (),
        allow_browser: bool = False,
        force_browser: bool = False,
        memory_cache_seconds: int = 90,
    ) -> FetchResult:
        now = time.monotonic()
        if not force_browser and memory_cache_seconds > 0:
            cached = self._cache.get(url)
            if cached and now - cached[0] <= memory_cache_seconds:
                c = cached[1]
                return self._validate_markers(
                    FetchResult(html=c.html, mode="memory-cache", final_url=c.final_url),
                    expected_markers,
                )

        direct_error: Exception | None = None
        if not force_browser:
            try:
                result = self._validate_markers(self.requests_fetch(url), expected_markers)
                if memory_cache_seconds > 0:
                    self._cache[url] = (now, result)
                return result
            except Exception as exc:
                direct_error = exc
                if not allow_browser:
                    raise

        if not allow_browser and force_browser:
            # force_browser is an explicit opt-in, so allow it even if allow_browser was omitted.
            allow_browser = True
        if not allow_browser:
            if direct_error is not None:
                raise direct_error
            raise RuntimeError("browser-assisted access is disabled for fast search")

        try:
            result = self._validate_markers(self.browser_fetch(url), expected_markers)
            if memory_cache_seconds > 0:
                self._cache[url] = (now, result)
            return result
        except Exception as browser_exc:
            if direct_error is not None:
                raise RuntimeError(f"direct fetch failed ({direct_error}); browser fallback failed ({browser_exc})") from browser_exc
            raise
