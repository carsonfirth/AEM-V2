"""Download the AEW roster: names and headshots, for "Did you mean…" and
Picture review (see roster.py for how they are used).

The roster page (https://www.allelitewrestling.com/roster) is a Nuxt app. The
server-rendered HTML embeds all its data in ``<script id="__NUXT_DATA__">`` as
a flat JSON list in which objects and lists refer to other values by their
position (Nuxt's "devalue" format). So no browser is needed: decode that list,
take every person who isn't hidden, and download each headshot.

Everyone is kept, not only the Men and Women categories: people the site has
pages for are also filed under Broadcast Team (Nigel McGuinness, Bryan
Danielson, Paul Wight, Taz), Referees (Aubrey Edwards), Coaches (Christopher
Daniels, Madison Rayne), or no category at all (Adam Copeland). Only people
who match a wrestler on the site are ever offered for Picture review.

Names are kept exactly as AEW writes them (MJF, Kyle O'Reilly): the editor
offers them as spelling suggestions.

Output in the store (a LocalStore folder or the S3 bucket):

    roster/roster.json      {"scrapedAt", "source", "entries": [{"name", "section",
                              "aewId", "imageUrl", "image", "hash"}]}
    roster/img/<sha256>.jpg one per headshot (content-addressed, so unchanged
                            photos are written once and reused next time)
    roster/status.json      the last run: started/finished/error, shown in the
                            editor so a failed download is never silent

roster.json is written only after every photo is stored, and a page that
yields suspiciously few people is rejected, so a broken scrape never replaces
a good roster.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import time
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

from .errors import AdminError
from .roster import ROSTER_KEY

log = logging.getLogger(__name__)

ROSTER_URL = "https://www.allelitewrestling.com/roster"
STATUS_KEY = "roster/status.json"
SECTIONS = {"Men": "men", "Women": "women"}  # AEW category name -> our gender
OTHER_SECTION = "other"  # broadcast team, referees, coaches, uncategorised
MIN_ENTRIES = 50  # fewer than this means the page changed: don't trust it
MAX_IMAGE_BYTES = 15 * 1024 * 1024
PREFERRED_WIDTH = 768  # plenty for a 380x380 profile picture
USER_AGENT = "Mozilla/5.0 (compatible; roster-sync/1.0)"
TIMEOUT = 30  # seconds per request
PAGE_ATTEMPTS = 3  # the page is fetched again if a response is unusable
RETRY_DELAY = 5  # seconds between attempts (the site's cache refreshes every 15 s)
FAILED_PAGE_KEY = "roster/debug/last-failed-page.html"

Fetch = Callable[[str], bytes]

# devalue wraps some values as ["Reactive", index] and similar.
_WRAPPERS = {"Reactive", "ShallowReactive", "Ref", "ShallowRef", "EmptyRef", "EmptyShallowRef"}


def fetch_url(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept-Encoding": "gzip, deflate"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 (fixed https URLs)
        body = resp.read(MAX_IMAGE_BYTES + 1)
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
    if encoding == "deflate":
        body = zlib.decompress(body, -zlib.MAX_WBITS)
    return _gunzip(body)  # "gzip", or gzip sent without saying so


def _gunzip(body: bytes) -> bytes:
    """Decompress gzip data; leave anything else alone. The AEW site has been
    seen sending gzip whether or not it was asked for."""
    if body[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(body)
        except (OSError, EOFError):
            return body  # truncated: the caller reports what it got
    return body


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _nuxt_data(html: str) -> list:
    m = re.search(r'<script[^>]*\bid="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise AdminError("roster_page_changed", "The AEW roster page has no __NUXT_DATA__ "
                         "block any more, so it can't be read. The page has probably been "
                         "redesigned: the scraper (src/aem/roster_scrape.py) needs updating.",
                         status=502)
    try:
        data = json.loads(m.group(1))
    except ValueError as e:
        raise AdminError("roster_page_changed", f"The AEW roster data isn't valid JSON ({e}).",
                         status=502) from e
    if not isinstance(data, list):
        raise AdminError("roster_page_changed", "The AEW roster data isn't in the expected "
                         "format (a list).", status=502)
    return data


def _resolver(data: list):
    """resolve(i): the value at position i with all references followed."""
    cache: dict[int, Any] = {}

    def resolve(i: Any) -> Any:
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(data):
            return None  # negative = devalue's undefined/NaN etc.
        if i in cache:
            return cache[i]
        v = data[i]
        if isinstance(v, dict):
            out: dict = {}
            cache[i] = out
            out.update({k: resolve(x) for k, x in v.items()})
            return out
        if isinstance(v, list):
            if len(v) == 2 and v[0] in _WRAPPERS:
                return resolve(v[1])
            out_list: list = []
            cache[i] = out_list
            out_list.extend(resolve(x) for x in v)
            return out_list
        cache[i] = v
        return v

    return resolve


def _best_image(headshot: dict) -> str | None:
    """The srcset image closest to PREFERRED_WIDTH (at least it, if possible)."""
    candidates = []
    for part in (headshot.get("srcset") or "").split(","):
        bits = part.strip().split()
        if len(bits) == 2 and bits[1].endswith("w") and bits[1][:-1].isdigit():
            candidates.append((int(bits[1][:-1]), bits[0]))
    if candidates:
        big_enough = [c for c in candidates if c[0] >= PREFERRED_WIDTH]
        return (min(big_enough) if big_enough else max(candidates))[1]
    src = headshot.get("src")
    return src if isinstance(src, str) and src.startswith("https://") else None


def parse_roster(html: str) -> list[dict[str, Any]]:
    """Everyone on the roster page: [{"name", "section", "aewId", "imageUrl"}].

    ``section`` is "men" or "women" from AEW's categories, else "other".
    Hidden people (e.g. placeholder "VACANT" cards) are left out. Sorted by
    name for stable output. The Men and Women categories must still exist:
    without them the page has changed in a way this can't be trusted to read.
    """
    data = _nuxt_data(html)
    resolve = _resolver(data)
    raw = [v for v in data if isinstance(v, dict)]

    # Category objects are exactly {"id", "name"}.
    category_ids: dict[Any, str] = {}
    for v in raw:
        if set(v) == {"id", "name"}:
            name = resolve(v["name"])
            if name in SECTIONS:
                category_ids[resolve(v["id"])] = SECTIONS[name]
    if set(category_ids.values()) != set(SECTIONS.values()):
        raise AdminError("roster_page_changed", "The AEW roster page no longer has 'Men' and "
                         "'Women' categories, so it can't be read.", status=502)

    entries: dict[Any, dict] = {}
    for v in raw:
        if not {"name", "headshot", "categoryIds"} <= set(v):
            continue
        person = {k: resolve(x) for k, x in v.items()}
        if person.get("isHidden"):
            continue
        name = person.get("name")
        sections = {category_ids[c] for c in (person.get("categoryIds") or []) if c in category_ids}
        if not isinstance(name, str) or not name.strip():
            continue
        section = sections.pop() if len(sections) == 1 else OTHER_SECTION
        headshot = person.get("headshot") if isinstance(person.get("headshot"), dict) else {}
        key = person.get("id", name)
        entries[key] = {"name": " ".join(name.split()), "section": section,
                        "aewId": person.get("id"), "imageUrl": _best_image(headshot)}
    return sorted(entries.values(), key=lambda e: (e["name"].casefold(), e["section"]))


# ---------------------------------------------------------------------------
# The whole job
# ---------------------------------------------------------------------------

def _image_ext(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_status(store, **fields) -> None:
    store.put_bytes(STATUS_KEY, json.dumps(fields).encode(), "application/json", "no-store")


def read_status(store) -> dict | None:
    data = store.get_bytes(STATUS_KEY)
    return json.loads(data) if data else None


def scrape(store, fetch: Fetch | None = None, url: str = ROSTER_URL,
           now: Callable[[], str] = _now, workers: int = 4) -> dict[str, Any]:
    """Download the roster and its photos into ``store``. Returns roster.json's
    contents. Raises AdminError (and records it in status.json) on failure."""
    fetch = fetch or fetch_url
    started = now()
    _write_status(store, state="running", startedAt=started)
    try:
        roster = _scrape(store, fetch, url, now, workers)
    except Exception as e:  # recorded for the editor, then re-raised
        msg = e.message if isinstance(e, AdminError) else f"{type(e).__name__}: {e}"
        code = e.code if isinstance(e, AdminError) else "roster_download_failed"
        _write_status(store, state="failed", startedAt=started, finishedAt=now(),
                      error=msg, code=code)
        raise
    _write_status(store, state="done", startedAt=started, finishedAt=roster["scrapedAt"],
                  entries=len(roster["entries"]))
    return roster


def _describe(body: bytes) -> str:
    """What a response actually was, for the error message."""
    kind = "gzip data" if body[:2] == b"\x1f\x8b" else "HTML" if b"<html" in body[:2000].lower() \
        else "not HTML"
    text = body.decode("utf-8", errors="replace")
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    title_note = f", titled '{' '.join(title.group(1).split())[:80]}'" if title else ""
    return f"{len(body):,} bytes of {kind}{title_note}"


def fetch_page(store, fetch: Fetch, url: str, sleep=time.sleep) -> list[dict[str, Any]]:
    """Fetch and parse the roster page, trying again if a response can't be
    read (a bad response from the site's cache, a cut-off download). If every
    attempt fails, the error says what each attempt got, and the last
    unreadable response is saved to FAILED_PAGE_KEY for a look."""
    problems: list[str] = []
    unreadable: tuple[AdminError, bytes] | None = None
    for attempt in range(1, PAGE_ATTEMPTS + 1):
        if attempt > 1:
            sleep(RETRY_DELAY)
        try:
            body = _gunzip(fetch(url))
        except Exception as e:
            problems.append(f"attempt {attempt}: couldn't download it ({e})")
            continue
        try:
            return parse_roster(body.decode("utf-8", errors="replace"))
        except AdminError as e:
            problems.append(f"attempt {attempt}: got {_describe(body)}")
            unreadable = (e, body)
    detail = "; ".join(problems)
    if unreadable is None:
        raise AdminError("roster_download_failed",
                         f"Couldn't download the AEW roster page ({url}): {detail}.", status=502)
    error, body = unreadable
    store.put_bytes(FAILED_PAGE_KEY, body, "text/html", "no-store")
    raise AdminError(error.code, f"{error.message} Tried {PAGE_ATTEMPTS} times ({detail}). "
                     f"The last response was saved as {FAILED_PAGE_KEY}.", status=502)


def _scrape(store, fetch: Fetch, url: str, now, workers: int) -> dict[str, Any]:
    entries = fetch_page(store, fetch, url)
    if len(entries) < MIN_ENTRIES:
        raise AdminError("roster_page_changed",
                         f"The AEW roster page lists only {len(entries)} wrestlers (expected "
                         f"at least {MIN_ENTRIES}), so the page has probably changed. The "
                         "previous roster was kept.", status=502)

    # Photos whose URL hasn't changed since last time are reused, not re-downloaded.
    old = {}
    if (prev := store.get_bytes(ROSTER_KEY)):
        old = {e.get("imageUrl"): e for e in json.loads(prev).get("entries", []) if e.get("image")}

    def photo(entry: dict) -> dict:
        src = entry["imageUrl"]
        if not src:
            return {**entry, "image": None, "hash": None}
        if src in old and store.get_bytes(old[src]["image"]) is not None:
            return {**entry, "image": old[src]["image"], "hash": old[src]["hash"]}
        try:
            data = fetch(src)
        except Exception as e:
            raise AdminError("roster_download_failed",
                             f"Couldn't download the photo of {entry['name']} ({src}): {e}",
                             status=502) from e
        ext = _image_ext(data)
        if ext is None or len(data) > MAX_IMAGE_BYTES:
            raise AdminError("roster_download_failed",
                             f"The photo of {entry['name']} isn't a usable image "
                             f"({len(data)} bytes).", status=502)
        digest = hashlib.sha256(data).hexdigest()
        key = f"roster/img/{digest}{ext}"
        if store.get_bytes(key) is None:
            store.put_bytes(key, data, _TYPES[ext], "public, max-age=31536000, immutable")
        return {**entry, "image": key, "hash": digest}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        done = list(pool.map(photo, entries))

    roster = {"scrapedAt": now(), "source": url, "entries": done}
    store.put_bytes(ROSTER_KEY, json.dumps(roster, ensure_ascii=False, indent=1).encode("utf-8"),
                    "application/json", "no-store")
    log.info("roster: %d entries", len(done))
    return roster
