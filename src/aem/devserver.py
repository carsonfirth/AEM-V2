"""A local copy of the whole system, for trying the admin editor without AWS.

    python -m aem serve --data migration-out/site.json [--media DIR] [--port 8000]

Then open http://localhost:8000/ (public site) or
http://localhost:8000/admin-local/ (admin site). There is no sign-in: every
request acts as a superuser called "local@dev".

What it stands in for:

- **S3**: a folder (``--dir``, default ``local-site/``) holding the data
  file, rendered pages, uploads and media. It is seeded from ``--data`` on
  first run (or with ``--reset``) and every page is rendered.
- **API Gateway + Lambda**: ``/api/*`` goes to the same :class:`aem.api.App`
  that runs in Lambda.
- **Presigned uploads**: the browser PUTs the file to ``/local-upload/<key>``.
  The size caps S3 enforces in production are enforced here too.
- **The roster job** (a background Lambda run in production): "Download roster again"
  runs :func:`aem.roster_scrape.scrape` in a background thread, writing
  ``roster/`` in the folder. Needs internet access to the AEW site.
- **CloudFront**: static files come from the folder, then ``static/``, then
  ``--media`` (e.g. the folder ``tools/migrate_v1.py --link-media`` filled),
  then ``--manifest`` (the migration's media-manifest.json, which maps each
  media key to the original V1 file, so V1 videos play without copying).

It serves requests in parallel (a browser fetches many videos at once), but
runs API calls one at a time, under a lock. It's for local use only: it
binds to 127.0.0.1.
"""

from __future__ import annotations

import json
import mimetypes
import re
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .api import STAGING_KEY, App
from .media import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES
from .render import RenderConfig
from .roster_scrape import scrape as scrape_roster
from .storage import SITE_KEY, LocalStore

REPO = Path(__file__).resolve().parents[2]
ADMIN_PREFIX = "admin-local"
LOCAL_CLAIMS = {"email": "local@dev", "cognito:username": "local", "cognito:groups": "[superusers]"}


class Server(ThreadingHTTPServer):
    daemon_threads = True  # don't wait for in-flight video downloads on Ctrl+C


def roster_dispatcher(store, scrape=scrape_roster):
    """Run the roster download in a background thread (one at a time).
    Failures are recorded in roster/status.json, which Picture review shows."""
    running = threading.Lock()

    def run() -> None:
        try:
            scrape(store)
        except Exception as e:  # already recorded in status.json; also log it here
            print(f"Roster download failed: {getattr(e, 'message', e)}")
        finally:
            running.release()

    def dispatch() -> str:
        if not running.acquire(blocking=False):
            return "A roster download is already running. Reopen Picture review in a minute."
        threading.Thread(target=run, name="roster-download", daemon=True).start()
        return ("Downloading the AEW roster in the background (a minute or two). "
                "Then reopen Picture review.")

    return dispatch


def build_app(folder: Path, data: Path | None, reset: bool = False,
              scrape=scrape_roster) -> App:
    """A LocalStore-backed App with every page rendered."""
    store = LocalStore(folder)
    if reset and folder.exists():
        shutil.rmtree(folder)
    if store.get_bytes(SITE_KEY) is None:
        if data is None:
            raise SystemExit(f"{folder} has no data yet: pass --data path/to/site.json")
        store.put_bytes(SITE_KEY, data.read_bytes(), "application/json", "no-store")
    cfg = RenderConfig(site_url="http://localhost", ga_id=None, admin_prefix=ADMIN_PREFIX,
                       admin_settings={"apiBase": "/api"})  # no cognitoDomain: no sign-in
    app = App(store=store, cfg=cfg, dispatch_roster=roster_dispatcher(store, scrape))
    app.full_rebuild()
    return app


def make_handler(app: App, media_dirs: list[Path], manifest: dict[str, str] | None = None):
    static = REPO / "static"
    manifest = manifest or {}
    api_lock = threading.Lock()  # LocalStore isn't safe for parallel writes

    class Handler(BaseHTTPRequestHandler):
        server_version = "aem-dev"

        def log_message(self, fmt, *args):  # quieter: only API calls and errors
            if self.path.startswith("/api") or (args and str(args[1])[0] in "45"):
                super().log_message(fmt, *args)

        # ---- API ----
        def _api(self, method: str) -> None:
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8") if length else None
            query = dict(re.findall(r"([^&=]+)=([^&]*)", url.query))
            event = {
                "rawPath": url.path,
                "queryStringParameters": {k: unquote(v.replace("+", " ")) for k, v in query.items()},
                "requestContext": {"http": {"method": method},
                                   "authorizer": {"jwt": {"claims": LOCAL_CLAIMS}}},
                "body": body,
            }
            with api_lock:
                resp = app.handle(event)
            self._send(resp["statusCode"], resp["body"].encode("utf-8"), "application/json")

        def do_POST(self):
            self._api("POST") if self.path.startswith("/api/") else self._send(405, b"", "text/plain")

        def do_PATCH(self):
            self._api("PATCH")

        def do_DELETE(self):
            self._api("DELETE")

        # ---- uploads (stand-in for the presigned S3 form) ----
        def do_PUT(self):
            key = unquote(urlsplit(self.path).path).removeprefix("/local-upload/")
            if not STAGING_KEY.fullmatch(key):
                return self._s3_error(403, "AccessDenied", "Invalid upload key.")
            length = int(self.headers.get("Content-Length") or 0)
            limit = MAX_VIDEO_BYTES if key.endswith(".mp4") else MAX_IMAGE_BYTES
            if length > limit:
                self.rfile.read(length)
                return self._s3_error(400, "EntityTooLarge",
                                      "Your proposed upload exceeds the maximum allowed size")
            body = self.rfile.read(length)
            with api_lock:
                app.store.put_bytes(key, body, "application/octet-stream", "no-store")
            self._send(204, b"", "text/plain")

        def _s3_error(self, status: int, code: str, message: str) -> None:
            xml = f"<Error><Code>{code}</Code><Message>{message}</Message></Error>"
            self._send(status, xml.encode(), "application/xml")

        # ---- files ----
        def do_GET(self):
            if self.path.startswith("/api/"):
                return self._api("GET")
            path = unquote(urlsplit(self.path).path)
            if path.endswith("/"):
                path += "index.html"
            rel = path.lstrip("/")
            candidates = [app.store.root / rel, static / rel]
            if rel.startswith(ADMIN_PREFIX + "/admin/"):
                candidates.append(static / rel[len(ADMIN_PREFIX) + 1:])
            candidates += [d / Path(rel).name for d in media_dirs if rel.startswith("media/")]
            for c in candidates:
                c = c.resolve()
                if c.is_file() and any(base.resolve() in c.parents
                                       for base in [app.store.root, static, *media_dirs]):
                    ctype = mimetypes.guess_type(c.name)[0] or "application/octet-stream"
                    return self._send(200, c.read_bytes(), ctype)
            if rel in manifest and Path(manifest[rel]).is_file():  # trusted: our own migration output
                ctype = mimetypes.guess_type(manifest[rel])[0] or "application/octet-stream"
                return self._send(200, Path(manifest[rel]).read_bytes(), ctype)
            if (app.store.root / rel / "index.html").is_file():  # /men/X -> /men/X/
                self.send_response(301)
                self.send_header("Location", path + "/")
                self.end_headers()
                return
            self._send(404, b"Not found", "text/plain")

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def serve(data: Path | None, folder: Path, port: int, media_dirs: list[Path], reset: bool,
          manifest: Path | None = None) -> None:
    app = build_app(folder, data, reset)
    mapping = json.loads(manifest.read_text("utf-8")) if manifest else {}
    httpd = Server(("127.0.0.1", port), make_handler(app, media_dirs, mapping))
    print(f"Public site: http://localhost:{port}/")
    print(f"Admin site:  http://localhost:{port}/{ADMIN_PREFIX}/   (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


__all__ = ["ADMIN_PREFIX", "Server", "build_app", "make_handler", "serve"]
