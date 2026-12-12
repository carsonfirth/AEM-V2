"""Where the site lives: the data file, rendered pages, media and audit log.

Two interchangeable implementations:

- :class:`S3Store` (production): one private S3 bucket behind CloudFront.
- :class:`LocalStore` (tests and local preview): a folder on disk.

Concurrency: two admins may edit at the same time. ``load_site`` returns the
data plus a *version* (the S3 ETag). ``save_site`` only succeeds if the file
is still at that version (an S3 conditional write with ``If-Match``);
otherwise it raises a 409 ``stale_version`` :class:`AdminError`, and the API
re-applies the change to the new data. Nothing is ever silently overwritten.

Bucket layout::

    data/site.json            the source of truth
    media/<sha256>.<ext>      videos and pictures (immutable)
    staging/<uuid>.<ext>      fresh uploads, deleted after use (1-day lifecycle)
    roster/roster.json        latest AEW roster scrape (jobs/scrape_roster.py)
    roster/img/<sha256>.<ext> roster photos
    audit/YYYY/MM/<time>-<id>.json   one file per admin change (key order = time order)
    index.html, men/..., <admin-prefix>/...   rendered pages
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .errors import AdminError
from .model import Site
from .render import MEDIA_CACHE, Page

SITE_KEY = "data/site.json"
# Raised when the data changed between load and save; api.App.mutate retries.
CONFLICT_MESSAGE = ("Someone else saved a change at the same moment. "
                    "Try again; your change was not saved.")


def _conflict() -> AdminError:
    return AdminError("stale_version", CONFLICT_MESSAGE, status=409)


def _site_bytes(site: Site) -> bytes:
    return json.dumps(site.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _parse_site(data: bytes) -> Site:
    try:
        return Site.from_dict(json.loads(data))
    except (ValueError, KeyError, TypeError) as exc:
        raise AdminError("data_corrupt",
                         f"The site data file could not be read ({exc}). Nothing was "
                         "changed. Restore a previous version (owner guide).",
                         status=500) from exc


def audit_key(now: datetime) -> str:
    """Key order is time order (Recent changes relies on it). Microseconds keep
    changes made in the same second in order; keys from before they were added
    (no microseconds) still sort correctly, since "-" sorts before digits."""
    return f"audit/{now:%Y/%m}/{now:%Y%m%dT%H%M%S%f}-{uuid.uuid4().hex[:8]}.json"


class LocalStore:
    """A folder that behaves like the bucket. Versions are content hashes."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.meta: dict[str, dict[str, str]] = {}  # key -> content type / cache

    def _path(self, key: str) -> Path:
        # Pure path arithmetic (no filesystem access): Path.resolve() can give
        # wrong answers on Windows while other threads create the folders.
        root = Path(os.path.abspath(self.root))
        path = Path(os.path.normpath(os.path.join(root, key)))
        if root not in path.parents:
            raise AdminError("bad_key", f"Refusing to use storage key '{key}'.", status=400)
        return path

    # ---- data ----
    def load_site(self) -> tuple[Site, str]:
        data = self.get_bytes(SITE_KEY)
        if data is None:
            raise AdminError("data_missing", "The site data file does not exist yet. "
                             "Run the migration upload first (owner guide).", status=500)
        return _parse_site(data), hashlib.sha256(data).hexdigest()

    def save_site(self, site: Site, version: str | None) -> str:
        current = self.get_bytes(SITE_KEY)
        current_version = hashlib.sha256(current).hexdigest() if current is not None else None
        if current_version != version:
            raise _conflict()
        body = _site_bytes(site)
        self.put_bytes(SITE_KEY, body, "application/json", "no-store")
        return hashlib.sha256(body).hexdigest()

    # ---- objects ----
    def get_bytes(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def put_bytes(self, key: str, body: bytes, content_type: str, cache_control: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        self.meta[key] = {"ContentType": content_type, "CacheControl": cache_control}

    def size(self, key: str) -> int | None:
        path = self._path(key)
        return path.stat().st_size if path.is_file() else None

    def delete_keys(self, keys: Iterable[str]) -> None:
        for key in keys:
            path = self._path(key)
            if path.is_file():
                path.unlink()

    def list_keys(self, prefix: str) -> list[str]:
        base = self.root
        return sorted(p.relative_to(base).as_posix() for p in base.rglob("*")
                      if p.is_file() and p.relative_to(base).as_posix().startswith(prefix))

    def put_pages(self, pages: list[Page]) -> None:
        for p in pages:
            self.put_bytes(p.key, p.body, p.content_type, p.cache_control)

    def presign_upload(self, key: str, content_type: str, max_bytes: int) -> dict[str, Any]:
        # Local mode has no S3: the admin UI PUTs the file to this fake URL.
        return {"url": f"/local-upload/{key}", "fields": {"key": key,
                                                         "Content-Type": content_type}}

    def append_audit(self, entry: dict[str, Any], now: datetime) -> None:
        self.put_bytes(audit_key(now), json.dumps(entry, ensure_ascii=False).encode("utf-8"),
                       "application/json", "no-store")


def regional_s3_client():
    """An S3 client that addresses the bucket at its own Region's endpoint
    (bucket.s3.<region>.amazonaws.com). Browser uploads go to the presigned
    POST URL this produces: the global s3.amazonaws.com address answers a new
    bucket outside us-east-1 with a redirect that has no CORS headers, which
    the browser reports as a network error."""
    import boto3
    from botocore.config import Config

    region = (os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
              or boto3.session.Session().region_name or "us-east-1")
    return boto3.client("s3", region_name=region,
                        endpoint_url=f"https://s3.{region}.amazonaws.com",
                        config=Config(signature_version="s3v4",
                                      s3={"addressing_style": "virtual"}))


class S3Store:
    """The production bucket. All calls go through one boto3 client."""

    def __init__(self, bucket: str, client=None):
        import boto3  # imported here so LocalStore works without AWS libraries
        from botocore.exceptions import ClientError

        self.ClientError = ClientError
        self.bucket = bucket
        self.s3 = client or regional_s3_client()

    def _error_code(self, exc) -> str:
        return getattr(exc, "response", {}).get("Error", {}).get("Code", "")

    # ---- data ----
    def load_site(self) -> tuple[Site, str]:
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=SITE_KEY)
        except self.s3.exceptions.NoSuchKey as exc:
            raise AdminError("data_missing", "The site data file does not exist in the "
                             "bucket yet. Run the migration upload (owner guide).",
                             status=500) from exc
        return _parse_site(obj["Body"].read()), obj["ETag"]

    def save_site(self, site: Site, version: str | None) -> str:
        args = {"Bucket": self.bucket, "Key": SITE_KEY, "Body": _site_bytes(site),
                "ContentType": "application/json", "CacheControl": "no-store"}
        if version:
            args["IfMatch"] = version  # only write if nobody saved in between
        else:
            args["IfNoneMatch"] = "*"  # first save: only if no file exists yet
        try:
            return self.s3.put_object(**args)["ETag"]
        except self.ClientError as exc:
            if self._error_code(exc) in ("PreconditionFailed", "ConditionalRequestConflict", "412"):
                raise _conflict() from exc
            raise

    # ---- objects ----
    def get_bytes(self, key: str) -> bytes | None:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.s3.exceptions.NoSuchKey:
            return None

    def put_bytes(self, key: str, body: bytes, content_type: str, cache_control: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body,
                           ContentType=content_type, CacheControl=cache_control)

    def size(self, key: str) -> int | None:
        try:
            return self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"]
        except self.ClientError as exc:
            if self._error_code(exc) in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def delete_keys(self, keys: Iterable[str]) -> None:
        keys = list(keys)
        for i in range(0, len(keys), 1000):  # S3 deletes at most 1000 per call
            batch = [{"Key": k} for k in keys[i:i + 1000]]
            if batch:
                self.s3.delete_objects(Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True})

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            keys += [o["Key"] for o in page.get("Contents", [])]
        return keys

    def put_pages(self, pages: list[Page]) -> None:
        """Upload pages in parallel (a full rebuild is ~750 small files)."""
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(lambda p: self.put_bytes(p.key, p.body, p.content_type,
                                                   p.cache_control), pages))

    def presign_upload(self, key: str, content_type: str, max_bytes: int) -> dict[str, Any]:
        """A browser upload form S3 itself enforces: exact key, type and size cap."""
        return self.s3.generate_presigned_post(
            Bucket=self.bucket, Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type},
                        ["content-length-range", 1, max_bytes]],
            ExpiresIn=900,  # 15 minutes
        )

    def append_audit(self, entry: dict[str, Any], now: datetime) -> None:
        self.put_bytes(audit_key(now), json.dumps(entry, ensure_ascii=False).encode("utf-8"),
                       "application/json", "no-store")


def put_media(store, key: str, body: bytes, content_type: str) -> None:
    """Store a media file under its content-hash key (skipped if already there)."""
    if store.size(key) is None:
        store.put_bytes(key, body, content_type, MEDIA_CACHE)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
