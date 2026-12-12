"""One-off maintenance jobs on the stored media.

Fast-start backfill (December 2026): most clips from before uploads were made
fast-start (see media.faststart) have their index at the end. The job runs in
the API Lambda, inside AWS, one slice of the media folder per invocation
(``{"aemTask": "faststart-media", "prefix": "media/3"}``), so the ~7 GB of clips
never leave AWS. For every clip it rewrites, it stores the new file under its
new content-hash name and records old -> new in ``data/faststart/<slice>.json``
(data/ is never served publicly). Nothing is deleted, and the site data isn't
touched: tools/faststart_media.py applies the recorded mapping afterwards with
:func:`remap_media`, so the switch to the new files is one ordinary saved
change (and an audit entry) that can be undone by restoring the data file.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import media
from .errors import AdminError
from .storage import put_media

FASTSTART_MAP_PREFIX = "data/faststart/"
_SLICE = re.compile(r"media/[0-9a-f]{1,2}")


def faststart_slice(store, prefix: str, workers: int = 16) -> dict[str, Any]:
    """Make every clip under ``prefix`` fast-start; record and return the mapping."""
    if not _SLICE.fullmatch(prefix or ""):
        raise AdminError("bad_field", "prefix must look like 'media/3' or 'media/3f'.")
    keys = [k for k in store.list_keys(prefix) if k.endswith(".mp4")]

    def one(key: str) -> tuple[str, str | None, str | None]:
        try:
            data = store.get_bytes(key)
            if data is None:
                return key, None, "missing"
            out, changed = media.faststart(data)
            if not changed:
                return key, None, None
            new_key = media.media_key(out, ".mp4")
            put_media(store, new_key, out, "video/mp4")
            return key, new_key, None
        except Exception as exc:  # noqa: BLE001 - reported per file, the rest carry on
            return key, None, f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, keys))
    mapping = {k: n for k, n, _ in results if n}
    errors = {k: e for k, _, e in results if e}
    record = {"prefix": prefix, "checked": len(keys), "rewritten": len(mapping),
              "mapping": mapping, "errors": errors}
    store.put_bytes(f"{FASTSTART_MAP_PREFIX}{prefix.split('/')[1]}.json",
                    json.dumps(record).encode("utf-8"), "application/json", "no-store")
    return {k: v for k, v in record.items() if k != "mapping"}


def remap_media(data: Any, mapping: dict[str, str]) -> tuple[Any, int]:
    """Replace every string in a JSON structure that is exactly an old media key.
    Returns (new structure, number of references replaced)."""
    count = 0

    def walk(x):
        nonlocal count
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str) and x in mapping:
            count += 1
            return mapping[x]
        return x

    return walk(data), count
