"""One-time upload of the migrated site into the S3 bucket.

    python tools/upload_media.py --bucket NAME [--profile PROFILE]
        [--manifest migration-out/media-manifest.json] [--data migration-out/site.json]
        [--dry-run] [--replace-data]

Uploads every media file named in the migration's manifest (``media/<sha256>.<ext>``
-> local file) that the bucket doesn't already have, so it can be stopped and
re-run at any time; then uploads ``data/site.json``. The data file is only
written if the bucket has none yet, so a re-run never overwrites edits made in
the admin editor since; ``--replace-data`` overwrites it on purpose.

Runs on your own computer with your AWS login (e.g. ``aws sso login``); it
needs nothing else. After it finishes, deploy again (or use "Rebuild every
page") so all pages are rendered.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from aem.model import Site
from aem.render import MEDIA_CACHE
from aem.storage import SITE_KEY, S3Store

TYPES = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".png": "image/png", ".webp": "image/webp"}


def plan(manifest: dict[str, str], existing: set[str]) -> tuple[list[tuple[str, Path]], list[str]]:
    """(uploads still needed, problems). Problems stop the run before anything uploads."""
    todo, problems = [], []
    for key, local in sorted(manifest.items()):
        ext = Path(key).suffix.lower()
        if not key.startswith("media/") or ext not in TYPES:
            problems.append(f"unexpected key in manifest: {key}")
        elif not Path(local).is_file():
            problems.append(f"missing local file for {key}: {local}")
        elif key not in existing:
            todo.append((key, Path(local)))
    return todo, problems


def upload_all(store: S3Store, todo: list[tuple[str, Path]], workers: int = 8,
               out=sys.stdout) -> int:
    def one(item):
        key, path = item
        store.s3.upload_file(str(path), store.bucket, key, ExtraArgs={
            "ContentType": TYPES[Path(key).suffix.lower()],
            "CacheControl": MEDIA_CACHE})
        return path.stat().st_size

    done = sent = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for future in as_completed([pool.submit(one, item) for item in todo]):
            sent += future.result()
            done += 1
            if done % 250 == 0 or done == len(todo):
                print(f"  {done}/{len(todo)} files, {sent / 1e9:.2f} GB", file=out, flush=True)
    return done


def upload_data(store: S3Store, data_path: Path, replace: bool) -> str:
    site = Site.from_dict(json.loads(data_path.read_text("utf-8")))
    current = store.get_bytes(SITE_KEY) is not None
    if current and not replace:
        return "kept the bucket's data/site.json (it already exists; --replace-data overwrites it)"
    version = store.load_site()[1] if current else None
    store.save_site(site, version)
    return "replaced data/site.json" if current else "uploaded data/site.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--profile", help="AWS CLI profile (e.g. from aws configure sso)")
    ap.add_argument("--manifest", type=Path, default=Path("migration-out/media-manifest.json"))
    ap.add_argument("--data", type=Path, default=Path("migration-out/site.json"))
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true", help="only report what would upload")
    ap.add_argument("--replace-data", action="store_true")
    args = ap.parse_args(argv)

    import boto3

    session = boto3.Session(profile_name=args.profile) if args.profile else boto3.Session()
    store = S3Store(args.bucket, client=session.client("s3"))
    manifest = json.loads(args.manifest.read_text("utf-8"))
    existing = set(store.list_keys("media/"))
    todo, problems = plan(manifest, existing)
    if problems:
        print("Nothing uploaded. Fix these first:", *problems[:20], sep="\n  ", file=sys.stderr)
        if len(problems) > 20:
            print(f"  ...and {len(problems) - 20} more", file=sys.stderr)
        return 1
    size = sum(p.stat().st_size for _, p in todo)
    print(f"{len(manifest)} media files in the manifest; {len(existing)} already in the bucket; "
          f"{len(todo)} to upload ({size / 1e9:.2f} GB).")
    if args.dry_run:
        return 0
    upload_all(store, todo, args.workers)
    print(upload_data(store, args.data, args.replace_data))
    print("Done. Now deploy again (or run 'Rebuild every page') to render every page.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
