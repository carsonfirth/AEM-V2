"""The admin API: one AWS Lambda function behind API Gateway (HTTP API).

Request flow for every change ("mutation"):

1. API Gateway has already checked the Cognito login token (JWT authorizer);
   the token's claims arrive in the event.
2. Load the latest ``site.json`` and its version (ETag).
3. Apply one operation from :mod:`aem.ops` to a copy of the data; it
   re-validates everything against the latest data.
4. Save with a conditional write; if someone saved meanwhile, go back to 2.
5. Re-render the affected pages and upload them; delete pages that vanished.
   Category renames/reorders re-render everything in a background run.
6. Write an audit record, and answer with the new version.

Every failure becomes a JSON ``{"error": {"code", "message", "details"}}``
response with a matching HTTP status, which the admin UI shows verbatim.

Environment variables (set by the deployment template, kept in a private repo):
    BUCKET, ADMIN_PREFIX, SITE_URL, GA_ID, USER_POOL_ID, SUPERUSER_GROUP,
    COGNITO_DOMAIN, COGNITO_CLIENT_ID

Besides API requests, the same function runs two background tasks, each
started by an asynchronous invoke of itself (or a schedule):
``{"aemTask": "rebuild"}`` re-renders every page, and ``{"aemTask": "roster"}``
downloads the AEW roster (weekly, and from "Download roster again").
"""

from __future__ import annotations

import base64
import copy
import json
import logging
import os
import re
import traceback
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from . import media, ops, roster
from .roster_scrape import read_status
from .errors import AdminError
from .model import Site
from .ops import Owner
from .render import RenderConfig, page_keys_for_paths, render_pages
from .storage import put_media, utcnow

log = logging.getLogger("aem.api")
log.setLevel(logging.INFO)

STAGING_KEY = re.compile(r"^staging/[0-9a-f]{32}\.(mp4|jpg|jpeg|png|webp)$")


# --------------------------------------------------------------------------
# Request / response plumbing
# --------------------------------------------------------------------------

@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    body: dict[str, Any]
    user: str  # e-mail of the signed-in admin
    username: str  # Cognito username (sub)
    groups: list[str]


def _json_response(status: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def _parse_groups(raw: Any) -> list[str]:
    """Cognito groups arrive as a list or as a string like "[a b]" / "a,b"."""
    if isinstance(raw, list):
        return [str(g) for g in raw]
    return [g for g in re.split(r"[\s,\[\]]+", str(raw or "")) if g]


def parse_event(event: dict[str, Any]) -> Request:
    http = event.get("requestContext", {}).get("http", {})
    claims = (event.get("requestContext", {}).get("authorizer", {})
              .get("jwt", {}).get("claims", {}))
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        body = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise AdminError("bad_json", f"The request body is not valid JSON ({exc.msg}).") from exc
    if not isinstance(body, dict):
        raise AdminError("bad_json", "The request body must be a JSON object.")
    return Request(
        method=http.get("method", "GET").upper(),
        path=event.get("rawPath", "/"),
        query=event.get("queryStringParameters") or {},
        body=body,
        user=claims.get("email") or claims.get("cognito:username") or "unknown",
        username=claims.get("cognito:username") or claims.get("sub") or "",
        groups=_parse_groups(claims.get("cognito:groups")),
    )


def _str(body: dict, name: str, required: bool = True) -> str | None:
    value = body.get(name)
    if value is None or value == "":
        if required:
            raise AdminError("missing_field", f"The request is missing '{name}'.",
                             details={"field": name})
        return None
    if not isinstance(value, str):
        raise AdminError("bad_field", f"'{name}' must be text.", details={"field": name})
    return value


# --------------------------------------------------------------------------
# The application
# --------------------------------------------------------------------------

@dataclass
class App:
    """Everything a request needs. Tests build one with fakes."""

    store: Any
    cfg: RenderConfig
    superuser_group: str = "superusers"
    cognito: Any = None  # boto3 cognito-idp client
    user_pool_id: str = ""
    start_rebuild: Callable[[str], None] | None = None  # async full rebuild
    dispatch_roster: Callable[[], str | None] | None = None  # start a roster download; may return a note
    clock: Callable[[], datetime] = utcnow
    routes: list = field(default_factory=list)

    def __post_init__(self) -> None:
        r = self.routes.append
        W, T, OWN = r"(?P<wid>w_[\w-]+)", r"(?P<tid>t_[\w-]+)", r"(?P<okind>wrestlers|teams)/(?P<oid>[wt]_[\w-]+)"
        r(("GET", r"/api/me", self.me))
        r(("GET", r"/api/state", self.state))
        r(("POST", r"/api/uploads", self.create_upload))
        r(("GET", r"/api/roster/match", self.roster_match))
        r(("POST", r"/api/wrestlers", self.add_wrestler))
        r(("PATCH", rf"/api/wrestlers/{W}", self.edit_wrestler))
        r(("DELETE", rf"/api/wrestlers/{W}", self.remove_wrestler))
        r(("GET", rf"/api/wrestlers/{W}/roster-picture", self.roster_picture))
        r(("POST", rf"/api/wrestlers/{W}/picture", self.change_picture))
        r(("GET", r"/api/removed", self.list_removed))
        r(("POST", rf"/api/removed/{W}/restore", self.restore))
        r(("POST", rf"/api/{OWN}/moves", self.add_move))
        r(("PATCH", rf"/api/{OWN}/moves/(?P<mid>m_[\w-]+)", self.edit_move))
        r(("POST", rf"/api/{OWN}/moves/(?P<mid>m_[\w-]+)/upgrade", self.upgrade_move))
        r(("DELETE", rf"/api/{OWN}/moves/(?P<mid>m_[\w-]+)", self.remove_move))
        r(("POST", r"/api/categories", self.add_category))
        r(("POST", r"/api/categories/reorder", self.reorder_categories))
        r(("PATCH", r"/api/categories/(?P<cid>c_[\w-]+)", self.rename_category))
        r(("DELETE", r"/api/categories/(?P<cid>c_[\w-]+)", self.remove_category))
        r(("POST", r"/api/move-suggestions", self.set_move_suggestions))
        r(("POST", r"/api/teams", self.add_team))
        r(("PATCH", rf"/api/teams/{T}", self.edit_team))
        r(("DELETE", rf"/api/teams/{T}", self.remove_team))
        r(("POST", r"/api/jobs/roster-refresh", self.roster_refresh))
        r(("GET", r"/api/jobs/picture-review", self.picture_review))
        r(("POST", rf"/api/jobs/picture-review/{W}", self.picture_decision))
        r(("GET", r"/api/admins", self.list_admins))
        r(("POST", r"/api/admins", self.add_admin))
        r(("DELETE", r"/api/admins/(?P<username>[^/]+)", self.revoke_admin))
        r(("POST", r"/api/rebuild", self.rebuild))
        r(("GET", r"/api/audit", self.recent_changes))

    # ---- dispatch --------------------------------------------------------
    def handle(self, event: dict[str, Any]) -> dict[str, Any]:
        request_id = uuid.uuid4().hex[:12]
        try:
            req = parse_event(event)
            for method, pattern, fn in self.routes:
                m = re.fullmatch(pattern, req.path)
                if m and method == req.method:
                    status, body = fn(req, **m.groupdict())
                    return _json_response(status, body)
            if any(re.fullmatch(p, req.path) for _, p, _ in self.routes):
                raise AdminError("method_not_allowed",
                                 f"{req.method} is not supported on {req.path}.", status=405)
            raise AdminError("no_such_endpoint", f"There is no API endpoint {req.path}.",
                             status=404)
        except AdminError as err:
            log.info("admin error %s: %s", err.code, err.message)
            return _json_response(err.status, err.to_dict())
        except Exception as exc:  # noqa: BLE001 - last-resort, still explicit
            log.error("unexpected error %s\n%s", request_id, traceback.format_exc())
            return _json_response(500, {"error": {
                "code": "internal_error",
                "message": f"The server hit an unexpected error ({type(exc).__name__}: "
                           f"{exc}). Nothing may have been saved. Reference: {request_id} "
                           "(search the Lambda logs for it).",
                "details": {"reference": request_id},
            }})

    # ---- helpers ---------------------------------------------------------
    def _require_super(self, req: Request) -> None:
        if self.superuser_group not in req.groups:
            raise AdminError("superuser_only",
                             "Only the site owner (superuser) can do this.", status=403)

    def _require_cognito(self) -> None:
        if self.cognito is None or not self.user_pool_id:
            raise AdminError("not_configured", "Admin access can't be managed here: no "
                             "Cognito user pool is configured (local server?).", status=501)

    SAVE_ATTEMPTS = 4

    def mutate(self, req: Request, change: Callable[[Site], ops.Effect],
               uploads: tuple[str, ...] = ()) -> tuple[int, dict]:
        """Load, apply one operation, save (conditionally), publish, audit.

        Concurrency ("relaxed"): an edit is always applied to the *latest*
        data, never to what the admin's page showed, and every operation
        re-validates against that data (the wrestler still exists, the name
        is free, ...). The save is conditional (S3 If-Match): if someone else
        saved in the split second between our load and save, we reload and
        apply the change again, so no one's change is ever overwritten.

        ``uploads`` are staging keys the change used; they're deleted only once
        the change is saved, so a failed attempt can be retried without
        uploading the file again.
        """
        for attempt in range(self.SAVE_ATTEMPTS):
            site, version = self.store.load_site()
            now = self.clock()
            work = copy.deepcopy(site)
            purged = ops.purge_removed(work, now)
            effect = change(work)
            try:
                new_version = self.store.save_site(work, version)
                break
            except AdminError as err:
                if err.code != "stale_version" or attempt == self.SAVE_ATTEMPTS - 1:
                    if err.code == "stale_version":
                        raise AdminError("busy", "The site was busy with other changes and "
                                         "yours couldn't be saved. Try again; nothing was "
                                         "changed.", status=409) from err
                    raise
        status, publish_note = 200, None
        try:
            publish_note = self.publish(work, effect)
        except Exception as exc:  # noqa: BLE001 - reported explicitly to the admin
            log.error("publish failed\n%s", traceback.format_exc())
            raise AdminError(
                "publish_failed",
                f"Your change was SAVED, but updating the web pages failed ({type(exc).__name__}: "
                f"{exc}). The site may show the old version until the pages are rebuilt: "
                "ask the site owner to run 'Rebuild every page'.", status=500,
                details={"version": new_version, "change": effect.summary}) from exc
        try:
            self.store.append_audit({
                "at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "by": req.user,
                "action": f"{req.method} {req.path}", "summary": effect.summary,
                "request": req.body,
                "result": effect.result, "purgedRemoved": purged,
            }, now)
        except Exception:  # noqa: BLE001 - the change is saved; don't report it as failed
            log.error("audit write failed (change was saved)\n%s", traceback.format_exc())
        if uploads:
            try:
                self.store.delete_keys(list(uploads))
            except Exception:  # noqa: BLE001 - the 1-day staging lifecycle cleans up anyway
                log.warning("could not delete staging files %s", uploads)
        body = {"version": new_version, "summary": effect.summary, "result": effect.result}
        if publish_note:
            body["note"] = publish_note
            status = 202
        return status, body

    def publish(self, site: Site, effect: ops.Effect) -> str | None:
        """Upload the pages an operation changed. Returns a note for the UI."""
        if effect.full_rebuild:
            # Shared pages now (fast); every wrestler page in the background.
            self.store.put_pages(render_pages(site, self.cfg, set()))
            if self.start_rebuild is None:
                self.full_rebuild()
                return None
            self.start_rebuild("change")
            return ("Saved. Every page is being regenerated in the background; "
                    "it takes about a minute to show everywhere.")
        if effect.deleted_paths:
            live = {w.path for w in site.wrestlers}
            stale = [p for p in effect.deleted_paths if p not in live]
            self.store.delete_keys(page_keys_for_paths(stale, self.cfg))
        self.store.put_pages(render_pages(site, self.cfg, effect.wrestler_ids))
        return None

    def full_rebuild(self, attempts: int = 4) -> dict[str, int]:
        """Re-render every page and delete pages that should no longer exist.

        An admin may save a change while this runs (it takes several seconds).
        Then the pages just written may be older than that change, and the
        stale-page list could include a page the change just created. So: if
        the data changed during the run, render again, and only delete stale
        pages after a run during which nothing changed.
        """
        for _ in range(attempts):
            site, version = self.store.load_site()
            pages = render_pages(site, self.cfg)
            self.store.put_pages(pages)
            if self.store.load_site()[1] != version:
                continue  # changed meanwhile: go again with the new data
            wanted = {p.key for p in pages}
            prefixes = ["men/", "women/"]
            if self.cfg.admin_prefix:
                prefixes += [f"{self.cfg.admin_prefix}/men/", f"{self.cfg.admin_prefix}/women/"]
            stale = [k for pre in prefixes for k in self.store.list_keys(pre)
                     if k.endswith("index.html") and k not in wanted]
            self.store.delete_keys(stale)
            return {"pages": len(pages), "deleted": len(stale)}
        raise AdminError("rebuild_busy", "The site kept changing during the rebuild, so it "
                         "stopped. Run 'Rebuild every page' again when edits are quieter.",
                         status=503)

    def dry_run(self, req: Request, change: Callable[[Site], Any]) -> None:
        """Run the operation on a throwaway copy of the latest data, so mistakes
        (a duplicate name, a wrong category, a removed wrestler) are reported
        *before* any time is spent processing the uploaded file."""
        site, _ = self.store.load_site()
        change(copy.deepcopy(site))

    def take_upload(self, key: str | None, kind: str) -> tuple[str, bytes]:
        """Validate a staged upload, store it as media, return (media key, bytes)."""
        if not key or not STAGING_KEY.fullmatch(key):
            raise AdminError("bad_upload_key", "The upload reference is missing or invalid. "
                             "Upload the file again.")
        data = self.store.get_bytes(key)
        if kind == "video":
            media.validate_video(data, "The uploaded video")
            # Index first, whatever tool made the file: fewer requests, faster start.
            data, _ = media.faststart(data)
            mkey = media.media_key(data, ".mp4")
            put_media(self.store, mkey, data, "video/mp4")
        else:
            data = media.make_profile_picture(data, "The uploaded picture")
            mkey = media.media_key(data, ".jpg")
            put_media(self.store, mkey, data, "image/jpeg")
        return mkey, data

    def _roster_picture(self, roster_data: dict | None, entry: dict) -> str:
        """Turn a roster photo (already in the bucket) into a profile picture."""
        data = self.store.get_bytes(entry["image"])
        if data is None:
            raise AdminError("roster_image_missing",
                             f"The roster photo for '{entry['name']}' is missing from storage. "
                             "In the toolbar, open More → Picture review, click 'Download "
                             "roster again', and try again.", status=404)
        pic = media.make_profile_picture(data, f"The roster photo of {entry['name']}")
        key = media.media_key(pic, ".jpg")
        put_media(self.store, key, pic, "image/jpeg")
        return key

    @staticmethod
    def _owner(okind: str, oid: str) -> Owner:
        return Owner("wrestler" if okind == "wrestlers" else "team", oid)

    # ---- read-only endpoints -------------------------------------------------
    def me(self, req: Request):
        return 200, {"email": req.user, "superuser": self.superuser_group in req.groups}

    def state(self, req: Request):
        """Lists the admin UI needs for its menus (no move lists: those are in
        the page itself)."""
        site, version = self.store.load_site()
        return 200, {
            "version": version,
            "superuser": self.superuser_group in req.groups,
            "categories": [c.to_dict() for c in site.sorted_categories()],
            "moveSuggestions": list(site.move_suggestions),
            "teams": [{"id": t.id, "name": t.name, "memberIds": t.member_ids,
                       "moves": len(t.moves)} for t in site.teams],
            "wrestlers": [{"id": w.id, "name": w.name, "gender": w.gender, "status": w.status,
                           "path": w.path, "aliases": w.aliases, "picture": w.picture}
                          for w in site.wrestlers],
        }

    def roster_match(self, req: Request):
        name = req.query.get("name", "")
        if not name.strip():
            raise AdminError("missing_field", "Type a name to check.")
        site, _ = self.store.load_site()
        return 200, roster.suggest(name, roster.load_roster(self.store), site)

    def roster_picture(self, req: Request, wid: str):
        """"Check site for new picture": the wrestler's current AEW roster photo."""
        site, _ = self.store.load_site()
        w = site.wrestler(wid)
        data = roster.load_roster(self.store)
        if data is None:
            raise AdminError("no_roster", "The AEW roster hasn't been downloaded yet. In the "
                             "toolbar, open More → Picture review and click 'Download roster "
                             "again' (it takes a minute or two), or upload a picture instead.",
                             status=404)
        entry = roster.entry_for(w, data)
        if entry is None:
            raise AdminError("not_on_roster",
                             f"No one called '{w.name}' (or {', '.join(w.aliases) or 'any alias'}) "
                             f"is on the AEW roster scraped {data.get('scrapedAt', '?')}. Upload "
                             "a picture instead.", status=404)
        return 200, {"entry": entry, "isNew": entry.get("hash") != w.roster_image}

    def list_removed(self, req: Request):
        site, version = self.store.load_site()
        now = self.clock()
        return 200, {"version": version, "removed": [{
            "id": r.wrestler.id, "name": r.wrestler.name, "gender": r.wrestler.gender,
            "removedAt": r.removed_at, "removedBy": r.removed_by,
            "daysLeft": ops.days_left(r, now), "moves": len(r.wrestler.moves),
        } for r in site.removed]}

    def picture_review(self, req: Request):
        site, version = self.store.load_site()
        data = roster.load_roster(self.store)
        return 200, {"version": version, "rosterScrapedAt": (data or {}).get("scrapedAt"),
                     "rosterJob": read_status(self.store),
                     "queue": roster.review_queue(site, data)}

    # ---- uploads ---------------------------------------------------------------
    def create_upload(self, req: Request):
        kind = _str(req.body, "kind")
        filename = _str(req.body, "filename")
        size = req.body.get("size")
        media.check_declared_upload(kind, filename, size)
        ext = os.path.splitext(filename.lower())[1]
        content_type = "video/mp4" if kind == "video" else {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".webp": "image/webp"}[ext]
        key = f"staging/{uuid.uuid4().hex}{ext}"
        _, max_bytes, _ = media.UPLOAD_KINDS[kind]
        return 200, {"uploadKey": key,
                     "form": self.store.presign_upload(key, content_type, max_bytes)}

    # ---- wrestlers -------------------------------------------------------------
    def add_wrestler(self, req: Request):
        b = req.body
        self.dry_run(req, lambda s: ops.add_wrestler(s, _str(b, "name"), _str(b, "gender"),
                                                     b.get("status") or "active"))
        pic = b.get("picture") or {}
        source = pic.get("source", "none")
        picture_key, roster_name, roster_image = None, None, None
        uploads: tuple[str, ...] = ()
        if source == "upload":
            picture_key, _ = self.take_upload(pic.get("uploadKey"), "image")
            uploads = (pic["uploadKey"],)
        elif source == "roster":
            data = roster.load_roster(self.store)
            entry = next((e for e in (data or {}).get("entries", [])
                          if e["name"] == pic.get("rosterName")), None)
            if entry is None:
                raise AdminError("not_on_roster", f"'{pic.get('rosterName')}' is not on the "
                                 "latest roster download. Pick another picture option.")
            picture_key = self._roster_picture(data, entry)
            roster_name, roster_image = entry["name"], entry.get("hash")
        elif source != "none":
            raise AdminError("bad_field", f"Unknown picture source '{source}'.")

        def change(site: Site) -> ops.Effect:
            eff = ops.add_wrestler(site, _str(b, "name"), _str(b, "gender"),
                                   b.get("status") or "active", picture=picture_key,
                                   roster_name=roster_name)
            w = site.wrestler(eff.result["wrestlerId"])
            w.roster_image = roster_image
            if b.get("aliases"):
                ops.set_aliases(site, w.id, b["aliases"])
            return eff
        return self.mutate(req, change, uploads)

    def edit_wrestler(self, req: Request, wid: str):
        b = req.body
        fields = [f for f in ("name", "gender", "status", "aliases") if f in b]
        if not fields:
            raise AdminError("nothing_to_change", "Send at least one of: name, gender, "
                             "status, aliases.")

        def change(site: Site) -> ops.Effect:
            total = ops.Effect()
            for f in fields:
                if f == "name":
                    eff = ops.rename_wrestler(site, wid, _str(b, "name"))
                elif f == "gender":
                    eff = ops.set_gender(site, wid, _str(b, "gender"))
                elif f == "status":
                    eff = ops.set_status(site, wid, _str(b, "status"))
                else:
                    if not isinstance(b["aliases"], list):
                        raise AdminError("bad_field", "'aliases' must be a list of names.")
                    eff = ops.set_aliases(site, wid, b["aliases"])
                total.wrestler_ids |= eff.wrestler_ids
                total.summary = "; ".join(filter(None, [total.summary, eff.summary]))
                total.result.update(eff.result)
            return total
        return self.mutate(req, change)

    def remove_wrestler(self, req: Request, wid: str):
        confirm = req.body.get("confirmName")
        return self.mutate(req, lambda s: ops.remove_wrestler(s, wid, confirm, req.user,
                                                              self.clock()))

    def restore(self, req: Request, wid: str):
        return self.mutate(req, lambda s: ops.restore_wrestler(s, wid))

    def change_picture(self, req: Request, wid: str):
        source = _str(req.body, "source")
        if source == "upload":
            self.dry_run(req, lambda s: s.wrestler(wid))
            key, _ = self.take_upload(_str(req.body, "uploadKey"), "image")
            return self.mutate(req, lambda s: ops.set_picture(s, wid, key),
                               (req.body["uploadKey"],))
        if source == "roster":
            site, _ = self.store.load_site()
            data = roster.load_roster(self.store)
            entry = roster.entry_for(site.wrestler(wid), data)
            if entry is None:
                raise AdminError("not_on_roster", "This wrestler isn't on the latest roster "
                                 "download. Upload a picture instead.", status=404)
            key = self._roster_picture(data, entry)
            return self.mutate(req, lambda s: ops.set_picture(
                s, wid, key, roster_name=entry["name"], roster_image=entry.get("hash")))
        if source == "placeholder":
            return self.mutate(req, lambda s: ops.set_picture(s, wid, None))
        raise AdminError("bad_field", f"Unknown picture source '{source}'.")

    # ---- moves -----------------------------------------------------------------
    def add_move(self, req: Request, okind: str, oid: str):
        b = req.body
        version = b.get("version")
        if version not in (1, 2):
            raise AdminError("invalid_version", "Choose V1 (name in the video) or V2 (name "
                             "shown as text over the video).")
        category_id = _str(b, "categoryId")
        name = _str(b, "name", required=False) or ""
        if not name.strip():
            raise AdminError("name_required", "Type the move's name (for V1 moves it is "
                             "used for search and the text move list).")
        owner = self._owner(okind, oid)
        if_duplicate = b.get("ifDuplicate")  # set once the editor has asked (see ops.add_move)
        # Checked before the upload is used, so a duplicate question (409) leaves
        # it staged: the editor re-sends with ifDuplicate and the same uploadKey.
        performers = b.get("performerIds")  # team moves: who does it (default: everyone)
        if performers is not None and (not isinstance(performers, list)
                                       or not all(isinstance(x, str) for x in performers)):
            raise AdminError("bad_field", "'performerIds' must be a list of wrestler ids.")
        self.dry_run(req, lambda s: ops.add_move(s, owner, category_id, version, "media/check",
                                                 name, if_duplicate=if_duplicate,
                                                 performer_ids=performers))
        key, _ = self.take_upload(_str(b, "uploadKey"), "video")
        return self.mutate(req, lambda s: ops.add_move(
            s, self._owner(okind, oid), category_id, version, key, name,
            if_duplicate=if_duplicate, performer_ids=performers), (b["uploadKey"],))

    def edit_move(self, req: Request, okind: str, oid: str, mid: str):
        b = req.body
        owner = self._owner(okind, oid)
        if "name" in b:
            return self.mutate(req, lambda s: ops.rename_move(s, owner, mid, _str(b, "name")))
        if "categoryId" in b:
            new_owner = None
            if b.get("newOwner"):
                no = b["newOwner"]
                if no.get("kind") not in ("wrestler", "team") or not no.get("id"):
                    raise AdminError("bad_field", "newOwner needs a kind (wrestler or team) and an id.")
                new_owner = Owner(no["kind"], no["id"])
            return self.mutate(req, lambda s: ops.change_move_category(
                s, owner, mid, _str(b, "categoryId"), new_owner))
        raise AdminError("nothing_to_change", "Send a new 'name' or 'categoryId'.")

    def upgrade_move(self, req: Request, okind: str, oid: str, mid: str):
        name = _str(req.body, "name")
        owner = self._owner(okind, oid)
        self.dry_run(req, lambda s: ops.upgrade_move(s, owner, mid, "media/check", name))
        key, _ = self.take_upload(_str(req.body, "uploadKey"), "video")
        return self.mutate(req, lambda s: ops.upgrade_move(s, self._owner(okind, oid), mid,
                                                           key, name), (req.body["uploadKey"],))

    def remove_move(self, req: Request, okind: str, oid: str, mid: str):
        only = (req.body or {}).get("onlyWrestlerId")  # team moves: just this member
        if only:
            if okind != "teams":
                raise AdminError("bad_field", "'onlyWrestlerId' is only for tag-team moves.")
            return self.mutate(req, lambda s: ops.remove_move_for_wrestler(s, oid, mid, only))
        return self.mutate(req, lambda s: ops.remove_move(s, self._owner(okind, oid), mid))

    # ---- categories --------------------------------------------------------------
    def add_category(self, req: Request):
        return self.mutate(req, lambda s: ops.add_category(s, _str(req.body, "name"),
                                                           req.body.get("kind") or "solo"))

    def rename_category(self, req: Request, cid: str):
        return self.mutate(req, lambda s: ops.rename_category(s, cid, _str(req.body, "name")))

    def reorder_categories(self, req: Request):
        order = req.body.get("order")
        if not isinstance(order, list):
            raise AdminError("bad_field", "'order' must be the list of category ids.")
        return self.mutate(req, lambda s: ops.reorder_categories(s, order))

    def remove_category(self, req: Request, cid: str):
        return self.mutate(req, lambda s: ops.remove_category(s, cid))

    # ---- Moves page ----------------------------------------------------------------

    def set_move_suggestions(self, req: Request):
        """The suggested searches on the Moves page, in order."""
        items = req.body.get("suggestions")
        return self.mutate(req, lambda s: ops.set_move_suggestions(s, items))

    # ---- teams ---------------------------------------------------------------------
    def add_team(self, req: Request):
        members = req.body.get("memberIds")
        if not isinstance(members, list):
            raise AdminError("bad_field", "'memberIds' must be a list of wrestler ids.")
        return self.mutate(req, lambda s: ops.add_team(s, _str(req.body, "name"), members))

    def edit_team(self, req: Request, tid: str):
        b = req.body

        def change(site: Site) -> ops.Effect:
            total = ops.Effect()
            if "name" in b:
                total = ops.rename_team(site, tid, _str(b, "name"))
            if "memberIds" in b:
                if not isinstance(b["memberIds"], list):
                    raise AdminError("bad_field", "'memberIds' must be a list of wrestler ids.")
                eff = ops.set_team_members(site, tid, b["memberIds"])
                total.wrestler_ids |= eff.wrestler_ids
                total.summary = "; ".join(filter(None, [total.summary, eff.summary]))
            if not total.summary:
                raise AdminError("nothing_to_change", "Send a new 'name' or 'memberIds'.")
            return total
        return self.mutate(req, change)

    def remove_team(self, req: Request, tid: str):
        return self.mutate(req, lambda s: ops.remove_team(s, tid))

    # ---- jobs ------------------------------------------------------------------------
    def roster_refresh(self, req: Request):
        if self.dispatch_roster is None:
            raise AdminError("not_configured", "Roster download isn't set up on this server.",
                             status=501)
        note = self.dispatch_roster()
        return 202, {"note": note or ROSTER_STARTED}

    def picture_decision(self, req: Request, wid: str):
        choice = _str(req.body, "choice")
        roster_hash = _str(req.body, "rosterHash")
        data = roster.load_roster(self.store)
        entry = next((e for e in (data or {}).get("entries", [])
                      if e.get("hash") == roster_hash), None)
        if entry is None:
            raise AdminError("roster_changed", "That roster photo is no longer in the latest "
                             "roster download. Reload Picture review.", status=409)
        if choice == "keep":
            return self.mutate(req, lambda s: ops.keep_picture(s, wid, entry["name"], roster_hash))
        if choice == "use":
            key = self._roster_picture(data, entry)
            return self.mutate(req, lambda s: ops.set_picture(
                s, wid, key, roster_name=entry["name"], roster_image=roster_hash))
        raise AdminError("bad_field", "'choice' must be 'keep' or 'use'.")

    # ---- access management (superuser only) --------------------------------------------
    def list_admins(self, req: Request):
        self._require_super(req)
        self._require_cognito()
        users = []
        paginator = self.cognito.get_paginator("list_users")
        supers = {u["Username"] for page in self.cognito.get_paginator("list_users_in_group")
                  .paginate(UserPoolId=self.user_pool_id, GroupName=self.superuser_group)
                  for u in page["Users"]}
        for page in paginator.paginate(UserPoolId=self.user_pool_id):
            for u in page["Users"]:
                attrs = {a["Name"]: a["Value"] for a in u.get("Attributes", [])}
                users.append({"username": u["Username"], "email": attrs.get("email"),
                              "status": u.get("UserStatus"), "enabled": u.get("Enabled", True),
                              "superuser": u["Username"] in supers})
        return 200, {"admins": sorted(users, key=lambda u: (u["email"] or "").lower())}

    def add_admin(self, req: Request):
        self._require_super(req)
        self._require_cognito()
        email = (_str(req.body, "email") or "").strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise AdminError("bad_email", f"'{email}' doesn't look like an e-mail address.")
        try:
            self.cognito.admin_create_user(
                UserPoolId=self.user_pool_id, Username=email,
                UserAttributes=[{"Name": "email", "Value": email},
                                {"Name": "email_verified", "Value": "true"}],
                DesiredDeliveryMediums=["EMAIL"])
        except self.cognito.exceptions.UsernameExistsException as exc:
            raise AdminError("admin_exists", f"{email} already has admin access.",
                             status=409) from exc
        self.store.append_audit({"at": self.clock().isoformat(), "by": req.user,
                                 "summary": f"Granted admin access to {email}"}, self.clock())
        return 200, {"summary": f"Invited {email}. They'll get an e-mail with a temporary "
                                "password and the sign-in link."}

    def revoke_admin(self, req: Request, username: str):
        self._require_super(req)
        self._require_cognito()
        username = urllib.parse.unquote(username)  # e-mail usernames arrive as %40
        if username in (req.username, req.user):
            raise AdminError("cannot_revoke_self", "You can't revoke your own access.")
        try:
            groups = self.cognito.admin_list_groups_for_user(
                UserPoolId=self.user_pool_id, Username=username)["Groups"]
        except self.cognito.exceptions.UserNotFoundException as exc:
            raise AdminError("admin_not_found", f"No admin '{username}' exists.",
                             status=404) from exc
        if any(g["GroupName"] == self.superuser_group for g in groups):
            raise AdminError("cannot_revoke_superuser",
                             "That account is a superuser; remove it from the superusers "
                             "group in the AWS console first.", status=403)
        self.cognito.admin_user_global_sign_out(UserPoolId=self.user_pool_id, Username=username)
        self.cognito.admin_delete_user(UserPoolId=self.user_pool_id, Username=username)
        self.store.append_audit({"at": self.clock().isoformat(), "by": req.user,
                                 "summary": f"Revoked admin access of {username}"}, self.clock())
        return 200, {"summary": "Access revoked. They were signed out everywhere."}

    AUDIT_PAGE = 50  # entries per "Recent changes" page

    def recent_changes(self, req: Request):
        """The audit log, newest first, a page at a time (owner only).

        Entries are one small file each, named by time (audit/YYYY/MM/<time>-<id>.json),
        so key order is time order. ``before`` is the key of the oldest entry already
        shown; the reply's ``nextBefore`` is the one to send for the next page (null at
        the start of the log). An entry that can't be read is listed, not skipped.
        """
        self._require_super(req)
        before = req.query.get("before") or ""
        if before and not re.fullmatch(r"audit/\d{4}/\d{2}/[\w.-]+\.json", before):
            raise AdminError("bad_field", "'before' must be an audit entry key from a previous page.")
        keys = sorted(k for k in self.store.list_keys("audit/") if k.endswith(".json"))
        if before:
            keys = [k for k in keys if k < before]
        page = keys[-self.AUDIT_PAGE:][::-1]

        def read(key: str) -> dict:
            try:
                entry = json.loads(self.store.get_bytes(key) or b"")
                if not isinstance(entry, dict):
                    raise ValueError("not an object")
            except Exception as exc:  # noqa: BLE001 - shown in the list instead
                return {"key": key, "unreadable": f"{type(exc).__name__}: {exc}"}
            return {"key": key, **entry}

        with ThreadPoolExecutor(max_workers=16) as pool:
            entries = list(pool.map(read, page))
        more = len(keys) > len(page)
        return 200, {"entries": entries, "nextBefore": page[-1] if more else None,
                     "total": len(keys) if not before else None}

    def rebuild(self, req: Request):
        self._require_super(req)
        if self.start_rebuild is None:
            return 200, self.full_rebuild()
        self.start_rebuild(req.user)
        return 202, {"note": "Rebuilding every page in the background (about a minute)."}


# --------------------------------------------------------------------------
# Lambda entry point
# --------------------------------------------------------------------------

_APP: App | None = None


ROSTER_STARTED = ("Downloading the AEW roster in the background (about a minute). "
                  "Picture review updates by itself when it's done.")
ROSTER_STALE_AFTER = 600  # seconds: a "running" status older than this was a crashed run


def lambda_roster_dispatcher(store, start: Callable[[], None],
                             clock: Callable[[], datetime] = utcnow) -> Callable[[], str]:
    """'Download roster again' on AWS: start the download as a background run
    of this Lambda, unless one is already running (roster/status.json)."""
    def dispatch() -> str:
        status = read_status(store) or {}
        if status.get("state") == "running":
            try:
                started = datetime.strptime(status["startedAt"], "%Y-%m-%dT%H:%M:%SZ")
                age = (clock().replace(tzinfo=None) - started).total_seconds()
            except (KeyError, ValueError):
                age = ROSTER_STALE_AFTER
            if age < ROSTER_STALE_AFTER:
                return ("A roster download is already running. Picture review updates by "
                        "itself when it's done.")
        start()
        return ROSTER_STARTED
    return dispatch


def build_app_from_env() -> App:
    import boto3

    from .storage import S3Store

    env = os.environ
    function = env.get("AWS_LAMBDA_FUNCTION_NAME")
    lam = boto3.client("lambda")

    def start_rebuild(by: str) -> None:
        lam.invoke(FunctionName=function, InvocationType="Event",
                   Payload=json.dumps({"aemTask": "rebuild", "by": by}).encode())

    def start_roster() -> None:
        lam.invoke(FunctionName=function, InvocationType="Event",
                   Payload=json.dumps({"aemTask": "roster", "by": "editor"}).encode())

    # Written by the deploy next to this code: the content versions of style.css,
    # site.js and ga.js, whose versioned copies it uploads (see RenderConfig).
    versions_file = os.path.join(os.path.dirname(__file__), "asset_versions.json")
    asset_versions = {}
    if os.path.exists(versions_file):
        with open(versions_file, encoding="utf-8") as f:
            asset_versions = json.load(f)
    cfg = RenderConfig(
        asset_versions=asset_versions,
        site_url=env.get("SITE_URL", "https://allelitemoves.com"),
        ga_id=env.get("GA_ID") or None,
        admin_prefix=env["ADMIN_PREFIX"],
        admin_settings={"apiBase": "/api", "cognitoDomain": env.get("COGNITO_DOMAIN", ""),
                        "clientId": env.get("COGNITO_CLIENT_ID", "")},
    )
    store = S3Store(env["BUCKET"])
    dispatch = lambda_roster_dispatcher(store, start_roster) if function else None
    return App(store=store, cfg=cfg,
               superuser_group=env.get("SUPERUSER_GROUP", "superusers"),
               cognito=boto3.client("cognito-idp"), user_pool_id=env.get("USER_POOL_ID", ""),
               start_rebuild=start_rebuild if function else None, dispatch_roster=dispatch)


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entry point (API requests and background tasks)."""
    global _APP
    if _APP is None:
        _APP = build_app_from_env()
    task = event.get("aemTask")
    if task == "rebuild":
        result = _APP.full_rebuild()
        log.info("full rebuild requested by %s: %s", event.get("by"), result)
        return result
    if task == "roster":
        return run_roster_task(_APP.store, event.get("by"))
    if task == "faststart-media":  # one-off backfill, see maintenance.py
        from .maintenance import faststart_slice
        return faststart_slice(_APP.store, event.get("prefix", ""))
    return _APP.handle(event)


def run_roster_task(store, by: str | None, scrape: Callable | None = None) -> dict[str, Any]:
    """The background roster download. A failure is already recorded in
    roster/status.json (shown in Picture review); it's logged, not re-raised,
    so the run isn't retried."""
    from .roster_scrape import scrape as default_scrape

    try:
        roster_data = (scrape or default_scrape)(store)
    except AdminError as err:
        log.error("roster download (%s) failed [%s]: %s", by, err.code, err.message)
        return {"ok": False, "code": err.code}
    log.info("roster download (%s): %d entries", by, len(roster_data["entries"]))
    return {"ok": True, "entries": len(roster_data["entries"])}
