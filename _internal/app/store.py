from __future__ import annotations

import json
import os
import sqlite3
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path


def _data_root() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CarScoutFree"
    return Path.home() / ".carscoutfree"


DB = _data_root() / "carscout.db"

# Bounded, session-scoped cache for vehicle reference rows.
#
# A single search render looks up several catalog fallbacks per listing. Without this
# cache every fallback opened a fresh SQLite connection and re-parsed the same JSON,
# which is the largest avoidable cost in re-scoring a result window. Callers treat the
# returned dict as read-only (the catalog layer copies before mutating) and every write
# path clears the cache, so stale data cannot outlive a research result.
_REF_CACHE: "OrderedDict[tuple[str, int], tuple[float, dict | None]]" = OrderedDict()
_REF_CACHE_LIMIT = 2048
_REF_CACHE_TTL = 300.0


def clear_reference_cache():
    _REF_CACHE.clear()
    _RETRY_ALLOWED.clear()


# Scheduling reads the retry cooldown far more often than research writes it: every
# result window asks about each component before queueing one job. A short-lived
# memo turns that into one query per component per half minute. The research path
# itself re-reads the real row before running, so a stale entry can only postpone
# a duplicate job, never skip real work or repeat it early.
_RETRY_ALLOWED: "OrderedDict[tuple[str, str], tuple[float, bool]]" = OrderedDict()
_RETRY_ALLOWED_LIMIT = 4096
_RETRY_ALLOWED_TTL = 30.0


@contextmanager
def conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    clear_reference_cache()
    with conn() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS saved_cars(id TEXT PRIMARY KEY, payload TEXT NOT NULL, saved_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inventory_cache(id TEXT PRIMARY KEY, payload TEXT NOT NULL, checked_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_inventory_cache_checked_at ON inventory_cache(checked_at);
        CREATE TABLE IF NOT EXISTS price_reference_cache(cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_price_reference_updated_at ON price_reference_cache(updated_at);
        CREATE TABLE IF NOT EXISTS vehicle_reference_catalog(catalog_key TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_vehicle_reference_updated_at ON vehicle_reference_catalog(updated_at);
        CREATE TABLE IF NOT EXISTS research_attempts(
            catalog_key TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS research_logs(
            catalog_key TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS research_components(
            catalog_key TEXT NOT NULL,
            component TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            next_retry_at TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(catalog_key, component)
        );
        CREATE INDEX IF NOT EXISTS idx_research_components_retry ON research_components(next_retry_at);
        CREATE TABLE IF NOT EXISTS research_page_cache(
            url TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_research_page_updated_at ON research_page_cache(updated_at);
        CREATE TABLE IF NOT EXISTS schema_meta(version INTEGER NOT NULL);
        INSERT INTO schema_meta(version) SELECT 11 WHERE NOT EXISTS(SELECT 1 FROM schema_meta);
        ''')
        row = c.execute("SELECT version FROM schema_meta LIMIT 1").fetchone()
        version = int(row[0]) if row else 7
        if version < 4:
            c.execute("DELETE FROM inventory_cache")
            c.execute("UPDATE schema_meta SET version=4")
            version = 4
        if version < 5:
            c.execute("UPDATE schema_meta SET version=5")
            version = 5
        if version < 6:
            c.execute("UPDATE schema_meta SET version=6")
            version = 6
        if version < 7:
            # v0.17 changes vehicle identity normalization and the public research
            # parser. Old cached inventory/catalog rows may contain bad splits such as
            # Corolla + trim=Hatchback or failed lookup results from blocked providers.
            # Preserve user settings and saved cars, but rebuild transient/research data.
            c.execute("DELETE FROM inventory_cache")
            c.execute("DELETE FROM price_reference_cache")
            c.execute("DELETE FROM vehicle_reference_catalog")
            c.execute("DELETE FROM research_attempts")
            c.execute("DELETE FROM research_logs")
            c.execute("DELETE FROM settings WHERE key='vehicle_catalog_seed_version'")
            c.execute("UPDATE schema_meta SET version=7")
            version = 7
        if version < 8:
            # v0.18 separates original/latest retry state and follows trusted search
            # result pages. Old run counters/logs are discarded because they do not
            # represent the new component retry semantics. Verified catalog values,
            # saved cars, and user settings are preserved.
            c.execute("DELETE FROM research_attempts")
            c.execute("DELETE FROM research_logs")
            c.execute("DELETE FROM research_components")
            c.execute("DELETE FROM research_page_cache")
            c.execute("UPDATE schema_meta SET version=8")
            version = 8
        if version < 9:
            # v0.19 changes research identity to a configuration-level key and expands
            # trusted-page extraction. Retry/log state from older keys would otherwise
            # create duplicate jobs. Preserve verified catalog values, saved cars, and
            # every user filter/setting; only transient research state is reset.
            c.execute("DELETE FROM research_attempts")
            c.execute("DELETE FROM research_logs")
            c.execute("DELETE FROM research_components")
            c.execute("DELETE FROM research_page_cache")
            c.execute("DELETE FROM settings WHERE key='vehicle_catalog_seed_version'")
            c.execute("UPDATE schema_meta SET version=9")
            version = 9
        if version < 10:
            # v0.20 fixes search-result discovery. v0.19 could receive valid Bing RSS
            # items yet reject all candidates before opening their pages, leaving every
            # component in a 24-hour not-found cooldown. Preserve verified catalog data,
            # saved cars and user filters, but clear only transient failed research state
            # so the corrected discovery pipeline retries immediately.
            c.execute("DELETE FROM research_attempts")
            c.execute("DELETE FROM research_logs")
            c.execute("DELETE FROM research_components")
            c.execute("DELETE FROM research_page_cache")
            c.execute("UPDATE schema_meta SET version=10")

        if version < 11:
            # Old inventory was parsed with ambiguous prices and false freshness.
            # Saved vehicles, settings and catalog are retained.
            c.execute("DELETE FROM inventory_cache")
            c.execute("UPDATE schema_meta SET version=11")

    # Migrations delete research state, so drop any memo built before they ran.
    clear_reference_cache()


def save_car(payload: dict):
    with conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO saved_cars(id,payload,saved_at) VALUES(?,?,CURRENT_TIMESTAMP)",
            (payload["id"], json.dumps(payload)),
        )


def unsave_car(car_id: str):
    with conn() as c:
        c.execute("DELETE FROM saved_cars WHERE id=?", (car_id,))


def list_saved():
    with conn() as c:
        rows = list(c.execute("SELECT payload FROM saved_cars ORDER BY saved_at DESC"))
    out = []
    for r in rows:
        try:
            out.append(json.loads(r["payload"]))
        except (TypeError, ValueError):
            # One unreadable row (an older schema or a hand-edited database) must not
            # hide the rest of the user's saved library.
            continue
    return out


def cache_inventory(payloads: list[dict]):
    if not payloads:
        return
    from datetime import datetime, timedelta, timezone
    from .evidence import timestamp
    cutoff = datetime.now(timezone.utc) - timedelta(days=21)
    with conn() as c:
        for p in payloads:
            checked = timestamp(p.get("last_checked"))
            if checked < cutoff:
                continue
            c.execute(
                "INSERT INTO inventory_cache(id,payload,checked_at) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,checked_at=excluded.checked_at WHERE excluded.checked_at >= inventory_cache.checked_at",
                (p["id"], json.dumps(p), checked.strftime("%Y-%m-%d %H:%M:%S")),
            )
        c.execute("DELETE FROM inventory_cache WHERE checked_at < datetime('now','-21 days')")
        c.execute(
            "DELETE FROM inventory_cache WHERE id NOT IN "
            "(SELECT id FROM inventory_cache ORDER BY checked_at DESC LIMIT 2500)"
        )


def list_cached_inventory(limit: int = 2500):
    with conn() as c:
        return [json.loads(r["payload"]) for r in c.execute(
            "SELECT payload FROM inventory_cache ORDER BY checked_at DESC LIMIT ?", (int(limit),)
        )]


def set_setting(key: str, value):
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, json.dumps(value)))


def get_setting(key: str, default=None):
    with conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except (TypeError, ValueError):
        # Values written by an older build or edited by hand are still usable text.
        # Returning the raw value keeps a theme/search/update footer from failing at
        # startup just because one setting is not JSON.
        return r["value"]


def set_price_reference(cache_key: str, payload: dict):
    with conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO price_reference_cache(cache_key,payload,updated_at) VALUES(?,?,CURRENT_TIMESTAMP)",
            (cache_key, json.dumps(payload)),
        )
        c.execute("DELETE FROM price_reference_cache WHERE updated_at < datetime('now','-365 days')")


def get_price_reference(cache_key: str, max_age_days: int = 45):
    with conn() as c:
        r = c.execute(
            "SELECT payload FROM price_reference_cache WHERE cache_key=? AND updated_at >= datetime('now', ?)",
            (cache_key, f'-{int(max_age_days)} days'),
        ).fetchone()
    return json.loads(r["payload"]) if r else None


def set_vehicle_reference(catalog_key: str, payload: dict):
    clear_reference_cache()
    with conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO vehicle_reference_catalog(catalog_key,payload,updated_at) VALUES(?,?,CURRENT_TIMESTAMP)",
            (catalog_key, json.dumps(payload)),
        )


def get_vehicle_reference(catalog_key: str, max_age_days: int = 3650):
    cache_key = (catalog_key, int(max_age_days))
    now = time.monotonic()
    hit = _REF_CACHE.get(cache_key)
    if hit is not None and now - hit[0] < _REF_CACHE_TTL:
        _REF_CACHE.move_to_end(cache_key)
        return hit[1]
    with conn() as c:
        r = c.execute(
            "SELECT payload FROM vehicle_reference_catalog WHERE catalog_key=? AND updated_at >= datetime('now', ?)",
            (catalog_key, f'-{int(max_age_days)} days'),
        ).fetchone()
    value = json.loads(r["payload"]) if r else None
    _REF_CACHE[cache_key] = (now, value)
    _REF_CACHE.move_to_end(cache_key)
    while len(_REF_CACHE) > _REF_CACHE_LIMIT:
        _REF_CACHE.popitem(last=False)
    return value


def list_vehicle_references(limit: int = 10000):
    with conn() as c:
        return [json.loads(r["payload"]) for r in c.execute(
            "SELECT payload FROM vehicle_reference_catalog ORDER BY updated_at DESC LIMIT ?", (int(limit),)
        )]


def set_research_attempt(catalog_key: str, status: str, error: str = ""):
    """Track research *runs* without double-counting start + completion updates."""
    increment = 1 if status == "researching" else 0
    with conn() as c:
        c.execute(
            """
            INSERT INTO research_attempts(catalog_key,status,attempts,last_error,updated_at)
            VALUES(?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(catalog_key) DO UPDATE SET
                status=excluded.status,
                attempts=research_attempts.attempts + ?,
                last_error=excluded.last_error,
                updated_at=CURRENT_TIMESTAMP
            """,
            (catalog_key, status, increment, error[:1000], increment),
        )


def get_research_attempt(catalog_key: str):
    with conn() as c:
        r = c.execute(
            "SELECT status,attempts,last_error,updated_at FROM research_attempts WHERE catalog_key=?",
            (catalog_key,),
        ).fetchone()
    return dict(r) if r else None



def set_research_log(catalog_key: str, payload: dict):
    with conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO research_logs(catalog_key,payload,updated_at) VALUES(?,?,CURRENT_TIMESTAMP)",
            (catalog_key, json.dumps(payload)),
        )


def get_research_log(catalog_key: str):
    with conn() as c:
        r = c.execute(
            "SELECT payload,updated_at FROM research_logs WHERE catalog_key=?",
            (catalog_key,),
        ).fetchone()
    if not r:
        return None
    payload = json.loads(r["payload"])
    payload.setdefault("stored_at", r["updated_at"])
    return payload


def clear_research_log(catalog_key: str):
    with conn() as c:
        c.execute("DELETE FROM research_logs WHERE catalog_key=?", (catalog_key,))


def set_research_component(catalog_key: str, component: str, status: str, error: str = "", *,
                           increment: bool = False, retry_hours: int | None = None):
    """Persist retry state independently for original MSRP and latest-model research."""
    next_expr = None if retry_hours is None else f"+{max(0, int(retry_hours))} hours"
    with conn() as c:
        row = c.execute(
            "SELECT attempts FROM research_components WHERE catalog_key=? AND component=?",
            (catalog_key, component),
        ).fetchone()
        attempts = int(row["attempts"]) if row else 0
        if increment:
            attempts += 1
        if next_expr is None:
            next_retry = None
        else:
            next_retry = c.execute("SELECT datetime('now', ?)", (next_expr,)).fetchone()[0]
        c.execute(
            """
            INSERT INTO research_components(catalog_key,component,status,attempts,last_error,next_retry_at,updated_at)
            VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(catalog_key,component) DO UPDATE SET
                status=excluded.status, attempts=excluded.attempts, last_error=excluded.last_error,
                next_retry_at=excluded.next_retry_at, updated_at=CURRENT_TIMESTAMP
            """,
            (catalog_key, component, status, attempts, error[:1000], next_retry),
        )
    _RETRY_ALLOWED.pop((catalog_key, component), None)


def get_research_component(catalog_key: str, component: str):
    with conn() as c:
        r = c.execute(
            "SELECT status,attempts,last_error,next_retry_at,updated_at FROM research_components "
            "WHERE catalog_key=? AND component=?", (catalog_key, component),
        ).fetchone()
    return dict(r) if r else None


def list_research_components(catalog_key: str):
    with conn() as c:
        rows = c.execute(
            "SELECT component,status,attempts,last_error,next_retry_at,updated_at FROM research_components "
            "WHERE catalog_key=? ORDER BY component", (catalog_key,),
        ).fetchall()
    return [dict(r) for r in rows]


def research_component_retry_allowed(catalog_key: str, component: str) -> bool:
    memo_key = (catalog_key, component)
    now = time.monotonic()
    hit = _RETRY_ALLOWED.get(memo_key)
    if hit is not None and now - hit[0] < _RETRY_ALLOWED_TTL:
        _RETRY_ALLOWED.move_to_end(memo_key)
        return hit[1]
    with conn() as c:
        r = c.execute(
            "SELECT status,next_retry_at FROM research_components WHERE catalog_key=? AND component=?",
            (catalog_key, component),
        ).fetchone()
        if not r:
            due = True
        elif r["status"] in {"resolved", "discontinued"}:
            due = False
        elif not r["next_retry_at"]:
            due = True
        else:
            due = bool(c.execute("SELECT datetime('now') >= ?", (r["next_retry_at"],)).fetchone()[0])
    _RETRY_ALLOWED[memo_key] = (now, due)
    _RETRY_ALLOWED.move_to_end(memo_key)
    while len(_RETRY_ALLOWED) > _RETRY_ALLOWED_LIMIT:
        _RETRY_ALLOWED.popitem(last=False)
    return due


def clear_research_components(catalog_key: str):
    with conn() as c:
        c.execute("DELETE FROM research_components WHERE catalog_key=?", (catalog_key,))
    for memo_key in [k for k in _RETRY_ALLOWED if k[0] == catalog_key]:
        _RETRY_ALLOWED.pop(memo_key, None)


def set_research_page_cache(url: str, payload: dict):
    with conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO research_page_cache(url,payload,updated_at) VALUES(?,?,CURRENT_TIMESTAMP)",
            (url, json.dumps(payload)),
        )
        c.execute("DELETE FROM research_page_cache WHERE updated_at < datetime('now','-60 days')")
        c.execute(
            "DELETE FROM research_page_cache WHERE url NOT IN "
            "(SELECT url FROM research_page_cache ORDER BY updated_at DESC LIMIT 2000)"
        )


def get_research_page_cache(url: str, max_age_days: int = 30):
    with conn() as c:
        r = c.execute(
            "SELECT payload FROM research_page_cache WHERE url=? AND updated_at >= datetime('now', ?)",
            (url, f'-{int(max_age_days)} days'),
        ).fetchone()
    return json.loads(r["payload"]) if r else None


def vehicle_reference_count() -> int:
    with conn() as c:
        r = c.execute("SELECT COUNT(*) AS n FROM vehicle_reference_catalog").fetchone()
    return int(r["n"]) if r else 0
