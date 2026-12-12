"""The fast-start backfill: rewrite stored clips, record old -> new, remap the data."""

import json

from aem import media
from aem.maintenance import faststart_slice, remap_media
from aem.storage import LocalStore
from helpers import build_mp4

import pytest
from aem.errors import AdminError


def test_slice_rewrites_only_what_needs_it_and_records_the_mapping(tmp_path):
    store = LocalStore(tmp_path)
    slow, _ = build_mp4([b"x" * 500, b"y" * 300])
    fast, _ = build_mp4([b"z" * 400], moov_first=True)
    slow_key, fast_key = media.media_key(slow, ".mp4"), media.media_key(fast, ".mp4")
    for key, data in ((slow_key, slow), (fast_key, fast)):
        store.put_bytes(key, data, "video/mp4", "x")
    store.put_bytes("media/" + "0" * 64 + ".jpg", b"jpeg", "image/jpeg", "x")  # pictures ignored
    results = [faststart_slice(store, "media/" + k[6]) for k in {slow_key, fast_key}]
    assert sum(r["rewritten"] for r in results) == 1 and not any(r["errors"] for r in results)
    record = json.loads(store.get_bytes(f"data/faststart/{slow_key[6]}.json"))
    new_key = record["mapping"][slow_key]
    assert media.is_faststart(store.get_bytes(new_key))
    assert new_key == media.media_key(store.get_bytes(new_key), ".mp4")
    assert store.get_bytes(slow_key) == slow  # the original is kept


def test_slice_prefix_is_checked(tmp_path):
    with pytest.raises(AdminError):
        faststart_slice(LocalStore(tmp_path), "data/")


def test_remap_replaces_exact_keys_only():
    data = {"wrestlers": [{"moves": [{"video": "media/a.mp4", "name": "media/a.mp4 move"}]}],
            "removed": [{"wrestler": {"moves": [{"video": "media/a.mp4"}]}}], "picture": "media/b.jpg"}
    out, n = remap_media(data, {"media/a.mp4": "media/c.mp4"})
    assert n == 2
    assert out["wrestlers"][0]["moves"][0] == {"video": "media/c.mp4", "name": "media/a.mp4 move"}
    assert out["removed"][0]["wrestler"]["moves"][0]["video"] == "media/c.mp4"
    assert out["picture"] == "media/b.jpg"
