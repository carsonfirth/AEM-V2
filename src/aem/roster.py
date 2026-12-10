"""Matching wrestler names against the scraped AEW roster.

``aem.roster_scrape`` (run by the site's Lambda weekly and from "Download roster
again", or by hand via ``jobs/scrape_roster.py``) saves the roster as
``roster/roster.json`` plus one image per wrestler in ``roster/img/``::

    {"scrapedAt": "2026-12-10T12:00:00Z",
     "source": "https://www.allelitewrestling.com/roster",
     "entries": [{"name": "Kyle O'Reilly", "section": "men", "aewId": 123,
                  "imageUrl": "https://www.allelitewrestling.com/imgproxy/...",
                  "image": "roster/img/<sha256>.jpg", "hash": "<sha256>"}]}

Names keep AEW's own capitals (MJF, Kyle O'Reilly); they may still differ from
ours in punctuation, accents or a "Mr." prefix, so all
comparisons use :func:`aem.names.match_key`.
"""

from __future__ import annotations

import difflib
import json
from typing import Any

from .model import Site, Wrestler
from .names import match_key

ROSTER_KEY = "roster/roster.json"


def load_roster(store) -> dict[str, Any] | None:
    data = store.get_bytes(ROSTER_KEY)
    return json.loads(data) if data else None


def _entries(roster: dict | None) -> list[dict]:
    return list((roster or {}).get("entries", []))


def suggest(name: str, roster: dict | None, site: Site, limit: int = 5) -> dict[str, Any]:
    """Spelling help for "Add wrestler".

    Returns the roster entry that matches exactly (if any), close roster
    spellings ("Did you mean ...?"), and existing wrestlers with a similar name
    (to stop duplicates such as "Kyle OReilly" next to "Kyle O'Reilly").
    """
    key = match_key(name)
    entries = _entries(roster)
    by_key = {match_key(e["name"]): e for e in entries}
    exact = by_key.get(key)
    close = difflib.get_close_matches(key, list(by_key), n=limit, cutoff=0.6)
    existing = []
    for w in [*site.wrestlers, *(r.wrestler for r in site.removed)]:
        keys = [match_key(w.name), *(match_key(a) for a in w.aliases)]
        if any(k == key or difflib.SequenceMatcher(None, k, key).ratio() >= 0.85 for k in keys):
            existing.append({"id": w.id, "name": w.name, "status": w.status,
                             "removed": w not in site.wrestlers})
    return {
        "exact": exact,
        "suggestions": [by_key[k] for k in close if by_key[k] is not exact],
        "existing": existing,
        "rosterScrapedAt": (roster or {}).get("scrapedAt"),
    }


def entry_for(w: Wrestler, roster: dict | None) -> dict | None:
    """The roster entry for a wrestler: their confirmed roster name first, then
    their name or aliases."""
    by_key = {match_key(e["name"]): e for e in _entries(roster)}
    for candidate in [w.roster_name, w.name, *w.aliases]:
        if candidate and match_key(candidate) in by_key:
            return by_key[match_key(candidate)]
    return None


def review_queue(site: Site, roster: dict | None) -> list[dict[str, Any]]:
    """Wrestlers whose roster photo is new to us (never accepted or declined).

    Replaces the V1 script that downloaded "new or changed" roster pictures:
    each item shows the current picture next to the roster one, and the admin
    keeps one or the other (see ops.set_picture / ops.keep_picture).
    """
    queue = []
    for w in sorted(site.wrestlers, key=lambda w: match_key(w.name)):
        entry = entry_for(w, roster)
        if entry and entry.get("hash") and entry["hash"] != w.roster_image:
            queue.append({
                "wrestlerId": w.id,
                "name": w.name,
                "path": w.path,
                "currentPicture": w.picture,
                "rosterName": entry["name"],
                "rosterImage": entry["image"],
                "rosterHash": entry["hash"],
            })
    return queue
