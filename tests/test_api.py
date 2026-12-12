"""The admin API end to end: events in, JSON out, pages written to storage."""

import io
import json

import boto3
import pytest
from moto import mock_aws
from PIL import Image

from aem.api import App, parse_event
from aem.render import RenderConfig
from aem.storage import SITE_KEY, LocalStore, _site_bytes
from conftest import NOW

CFG = RenderConfig(site_url="https://example.test", admin_prefix="_adm")


def mp4_bytes(size: int = 2000) -> bytes:
    head = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
    return head + b"\x00" * (size - len(head))


def jpeg_bytes(w=400, h=300) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), "red").save(out, "JPEG")
    return out.getvalue()


def event(method, path, body=None, groups="", query=None):
    return {
        "rawPath": path,
        "queryStringParameters": query,
        "requestContext": {"http": {"method": method},
                           "authorizer": {"jwt": {"claims": {
                               "email": "carson@example.test", "cognito:username": "u-carson",
                               "cognito:groups": groups}}}},
        "body": json.dumps(body) if body is not None else None,
    }


@pytest.fixture
def app(site, tmp_path):
    store = LocalStore(tmp_path / "bucket")
    store.put_bytes(SITE_KEY, _site_bytes(site), "application/json", "no-store")
    rebuilds = []
    a = App(store=store, cfg=CFG, clock=lambda: NOW,
            start_rebuild=lambda by: rebuilds.append(by))
    a.rebuilds = rebuilds
    return a


def call(app, method, path, body=None, groups="", query=None, base=True):
    resp = app.handle(event(method, path, body, groups, query))
    return resp["statusCode"], json.loads(resp["body"])


def stage(app, data: bytes, ext=".mp4") -> str:
    key = f"staging/{'a' * 31}{len(app.store.list_keys('staging/'))}{ext}"
    app.store.put_bytes(key, data, "application/octet-stream", "no-store")
    return key


def page(app, key):
    data = app.store.get_bytes(key)
    return data.decode() if data else None


# ---- plumbing -----------------------------------------------------------------------

def test_parse_event_groups_and_base64():
    e = event("POST", "/api/x", {"a": 1}, groups="[superusers editors]")
    assert parse_event(e).groups == ["superusers", "editors"]
    import base64
    e["body"] = base64.b64encode(b'{"a": 2}').decode()
    e["isBase64Encoded"] = True
    assert parse_event(e).body == {"a": 2}


def test_unknown_endpoint_and_method(app):
    assert call(app, "GET", "/api/nope")[0] == 404
    status, body = call(app, "PUT", "/api/state")
    assert status == 405 and body["error"]["code"] == "method_not_allowed"


def test_bad_json_is_explicit(app):
    e = event("POST", "/api/teams")
    e["body"] = "{not json"
    resp = app.handle(e)
    assert resp["statusCode"] == 400
    assert "not valid JSON" in json.loads(resp["body"])["error"]["message"]


def test_unexpected_errors_are_reported_with_reference(app, monkeypatch):
    monkeypatch.setattr(app.store, "load_site", lambda: 1 / 0)
    status, body = call(app, "GET", "/api/state")
    assert status == 500 and body["error"]["code"] == "internal_error"
    assert "ZeroDivisionError" in body["error"]["message"] and "Reference" in body["error"]["message"]


def test_me_and_state(app):
    assert call(app, "GET", "/api/me", groups="superusers")[1]["superuser"] is True
    status, body = call(app, "GET", "/api/state")
    assert status == 200 and body["superuser"] is False
    assert {w["name"] for w in body["wrestlers"]} >= {"Aaron Solo", "Marq Quen"}
    assert body["teams"][0] == {"id": "t_pp", "name": "Private Party",
                                "memberIds": ["w_isiah", "w_marq"], "moves": 1}


# ---- concurrency ----------------------------------------------------------------------

def test_page_older_than_the_data_still_applies_to_latest_data(app):
    """Relaxed concurrency: a page loaded before someone else's change can
    still make its own change; it's applied to (and checked on) the latest data."""
    site, version = app.store.load_site()
    site.wrestler("w_marq").status = "alumni"  # another admin's change
    app.store.save_site(site, version)
    status, _ = call(app, "PATCH", "/api/wrestlers/w_aaron",
                     {"status": "alumni", "baseVersion": "old"})
    assert status == 200
    site, _ = app.store.load_site()
    assert site.wrestler("w_aaron").status == site.wrestler("w_marq").status == "alumni"


def test_stale_view_is_still_validated(app):
    """Someone removed Aaron since this page loaded: renaming him fails clearly."""
    call(app, "DELETE", "/api/wrestlers/w_aaron", {"confirmName": "Aaron Solo"})
    status, body = call(app, "PATCH", "/api/wrestlers/w_aaron", {"name": "New"})
    assert status == 404


def test_simultaneous_save_is_retried_and_keeps_both_changes(app, monkeypatch):
    real_save = app.store.save_site
    raced = []

    def racing_save(site, version):  # someone else saves just before us, once
        if not raced:
            raced.append(1)
            other, v = app.store.load_site()
            other.wrestler("w_marq").status = "alumni"
            real_save(other, v)
        return real_save(site, version)
    monkeypatch.setattr(app.store, "save_site", racing_save)
    status, body = call(app, "PATCH", "/api/wrestlers/w_aaron", {"status": "alumni"})
    assert status == 200
    site, _ = app.store.load_site()
    assert site.wrestler("w_aaron").status == site.wrestler("w_marq").status == "alumni"


def test_endless_collisions_give_a_clear_busy_error(app, monkeypatch):
    from aem.storage import _conflict

    def always_conflict(site, version):
        raise _conflict()
    monkeypatch.setattr(app.store, "save_site", always_conflict)
    status, body = call(app, "PATCH", "/api/wrestlers/w_aaron", {"status": "alumni"})
    assert status == 409 and body["error"]["code"] == "busy"


# ---- wrestlers ---------------------------------------------------------------------------

def test_add_wrestler_with_placeholder_writes_pages_and_audit(app):
    status, body = call(app, "POST", "/api/wrestlers", {"name": "New Guy", "gender": "men"})
    assert status == 200 and body["summary"].startswith("Added wrestler")
    assert '<div class="nameplate">New Guy</div>' in page(app, "index.html")
    assert '<div class="nameplate">New Guy</div>' in page(app, "_adm/index.html")
    assert page(app, "men/New Guy/index.html")
    assert app.store.list_keys("audit/")


def test_add_wrestler_with_upload_and_bad_upload(app):
    key = stage(app, jpeg_bytes(), ".jpg")
    status, body = call(app, "POST", "/api/wrestlers", {
        "name": "Pic Guy", "gender": "men", "picture": {"source": "upload", "uploadKey": key}})
    assert status == 200
    site, _ = app.store.load_site()
    pic = next(w for w in site.wrestlers if w.name == "Pic Guy").picture
    assert pic.startswith("media/") and app.store.get_bytes(pic)
    img = Image.open(io.BytesIO(app.store.get_bytes(pic)))
    assert img.size == (380, 380)
    assert app.store.get_bytes(key) is None  # staging file consumed

    bad = stage(app, b"not an image", ".jpg")
    status, body = call(app, "POST", "/api/wrestlers", {
        "name": "Bad Pic", "gender": "men", "picture": {"source": "upload", "uploadKey": bad}})
    assert status == 400 and body["error"]["code"] == "not_an_image"


def test_invalid_name_is_reported_before_upload_is_used(app):
    key = stage(app, jpeg_bytes(), ".jpg")
    status, body = call(app, "POST", "/api/wrestlers", {
        "name": "aaron solo", "gender": "men", "picture": {"source": "upload", "uploadKey": key}})
    assert status == 409 and body["error"]["code"] == "name_taken"
    assert app.store.get_bytes(key) is not None  # still there for a retry


def test_rename_writes_redirect_and_teammate_page(app):
    status, _ = call(app, "PATCH", "/api/wrestlers/w_isiah", {"name": "Isiah K"})
    assert status == 200
    assert "Moved" in page(app, "men/Isiah Kassidy/index.html")
    assert page(app, "men/Isiah K/index.html")
    assert "Private Party" in page(app, "men/Marq Quen/index.html")


def test_edit_wrestler_needs_fields(app):
    status, body = call(app, "PATCH", "/api/wrestlers/w_aaron", {})
    assert status == 400 and body["error"]["code"] == "nothing_to_change"


def test_remove_and_restore_via_api(app):
    status, body = call(app, "DELETE", "/api/wrestlers/w_aaron", {"confirmName": "Aaron"})
    assert status == 400 and "Type the name exactly" in body["error"]["message"]
    status, _ = call(app, "DELETE", "/api/wrestlers/w_aaron", {"confirmName": "Aaron Solo"})
    assert status == 200
    assert page(app, "men/Aaron Solo/index.html") is None
    assert page(app, "_adm/men/Aaron Solo/index.html") is None
    status, body = call(app, "GET", "/api/removed")
    assert body["removed"][0]["name"] == "Aaron Solo" and body["removed"][0]["daysLeft"] == 30
    status, _ = call(app, "POST", "/api/removed/w_aaron/restore", {})
    assert status == 200 and page(app, "men/Aaron Solo/index.html")


# ---- moves --------------------------------------------------------------------------------

def test_add_v2_move_with_upload(app, cats):
    key = stage(app, mp4_bytes())
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 2, "name": "Rope Choke", "categoryId": cats["Submissions"], "uploadKey": key})
    assert status == 200
    html = page(app, "men/Aaron Solo/index.html")
    assert '<div class="move-label" aria-hidden="true"><span class="move-main">Rope Choke</span></div>' in html


@pytest.mark.parametrize("data,code", [
    (mp4_bytes(2 * 1024 * 1024 + 1), "file_too_large"),
    (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  ", "not_mp4"),  # .mov renamed
    (b"GIF89a" + b"\x00" * 100, "not_mp4"),
    (b"", "empty_file"),
])
def test_bad_videos_are_rejected(app, cats, data, code):
    key = stage(app, data)
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 2, "name": "X", "categoryId": cats["Submissions"], "uploadKey": key})
    assert status == 400 and body["error"]["code"] == code, body


def test_exactly_2mb_video_is_accepted(app, cats):
    key = stage(app, mp4_bytes(2 * 1024 * 1024))
    status, _ = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 1, "name": "Big", "categoryId": cats["Finishers"], "uploadKey": key})
    assert status == 200


def test_expired_or_forged_upload_keys(app, cats):
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 1, "name": "X", "categoryId": cats["Finishers"],
        "uploadKey": "staging/" + "b" * 32 + ".mp4"})
    assert status == 410 and body["error"]["code"] == "upload_missing"
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 1, "name": "X", "categoryId": cats["Finishers"], "uploadKey": "data/site.json"})
    assert status == 400 and body["error"]["code"] == "bad_upload_key"


def test_team_move_appears_on_both_member_pages(app, cats):
    key = stage(app, mp4_bytes())
    status, _ = call(app, "POST", "/api/teams/t_pp/moves", {
        "version": 1, "name": "Double Dropkick", "categoryId": cats["Tag Team Moves"],
        "uploadKey": key})
    assert status == 200
    for p in ("men/Isiah Kassidy/index.html", "men/Marq Quen/index.html"):
        assert 'aria-label="Double Dropkick"' in page(app, p)


def test_rename_v1_move_explains_why_not(app):
    status, body = call(app, "PATCH", "/api/wrestlers/w_aaron/moves/m_a1", {"name": "New"})
    assert status == 400 and body["error"]["code"] == "v1_name_locked"


def test_change_category_and_cross_kind(app, cats):
    status, _ = call(app, "PATCH", "/api/wrestlers/w_isiah/moves/m_i1", {
        "categoryId": cats["Tag Team Moves"], "newOwner": {"kind": "team", "id": "t_pp"}})
    assert status == 200
    assert 'aria-label="Gin &amp; Juice"' in page(app, "men/Marq Quen/index.html")


def test_upgrade_and_remove_move(app):
    key = stage(app, mp4_bytes())
    status, _ = call(app, "POST", "/api/wrestlers/w_aaron/moves/m_a1/upgrade",
                     {"uploadKey": key, "name": "Facebuster"})
    assert status == 200
    assert '<div class="move-label" aria-hidden="true"><span class="move-main">Facebuster</span></div>' in page(app, "men/Aaron Solo/index.html")
    status, _ = call(app, "DELETE", "/api/wrestlers/w_aaron/moves/m_a1", {})
    assert status == 200 and "Facebuster" not in page(app, "men/Aaron Solo/index.html")


# ---- categories & teams ----------------------------------------------------------------------

def test_category_rename_triggers_background_rebuild(app, cats):
    status, body = call(app, "PATCH", f"/api/categories/{cats['Finishers']}", {"name": "Finishing Moves"})
    assert status == 202 and "background" in body["note"]
    assert app.rebuilds == ["change"]


def test_full_rebuild_deletes_stale_pages(app):
    app.store.put_bytes("men/Ghost/index.html", b"old", "text/html", "x")
    app.store.put_bytes("_adm/women/Ghost/index.html", b"old", "text/html", "x")
    result = app.full_rebuild()
    assert result["deleted"] == 2 and page(app, "men/Ghost/index.html") is None
    assert page(app, "men/Aaron Solo/index.html")


def test_category_in_use_error_has_details(app, cats):
    status, body = call(app, "DELETE", f"/api/categories/{cats['Finishers']}", {})
    assert status == 409 and body["error"]["details"]["usedBy"] == ["Aaron Solo", "Isiah Kassidy"]


def test_teams_api(app):
    status, body = call(app, "POST", "/api/teams", {"name": "Solo Act", "memberIds": ["w_aaron"]})
    tid = body["result"]["teamId"]
    assert status == 200
    status, _ = call(app, "PATCH", f"/api/teams/{tid}", {"memberIds": ["w_aaron", "w_marq"]})
    assert status == 200
    status, body = call(app, "POST", "/api/teams", {"name": "X", "memberIds": "w_aaron"})
    assert status == 400 and body["error"]["code"] == "bad_field"
    status, _ = call(app, "DELETE", f"/api/teams/{tid}", {})
    assert status == 200


# ---- uploads & roster -------------------------------------------------------------------------

def test_create_upload_checks_declared_file(app):
    status, body = call(app, "POST", "/api/uploads", {"kind": "video", "filename": "a.mp4",
                                                      "size": 1000}, base=False)
    assert status == 200 and body["uploadKey"].startswith("staging/")
    status, body = call(app, "POST", "/api/uploads", {"kind": "video", "filename": "a.mov",
                                                      "size": 1000}, base=False)
    assert status == 400 and body["error"]["code"] == "wrong_file_type"
    status, body = call(app, "POST", "/api/uploads", {"kind": "video", "filename": "a.mp4",
                                                      "size": 3 * 1024 * 1024}, base=False)
    assert status == 400 and "the limit is 2.00 MB" in body["error"]["message"]


def seed_roster(app, entries):
    for e in entries:
        app.store.put_bytes(e["image"], jpeg_bytes(), "image/jpeg", "x")
    app.store.put_bytes("roster/roster.json", json.dumps({"scrapedAt": "2026-12-01T00:00:00Z",
                        "entries": entries}).encode(), "application/json", "x")


def test_roster_match_and_add_with_roster_picture(app):
    seed_roster(app, [{"name": "KYLE O'REILLY", "section": "men", "image": "roster/img/k.jpg",
                       "hash": "hk"}])
    status, body = call(app, "GET", "/api/roster/match", query={"name": "kyle oreily"})
    assert status == 200 and body["suggestions"][0]["name"] == "KYLE O'REILLY"
    status, body = call(app, "POST", "/api/wrestlers", {
        "name": "Kyle O'Reilly", "gender": "men",
        "picture": {"source": "roster", "rosterName": "KYLE O'REILLY"}})
    assert status == 200
    w = next(w for w in app.store.load_site()[0].wrestlers if w.name == "Kyle O'Reilly")
    assert (w.roster_name, w.roster_image) == ("KYLE O'REILLY", "hk") and w.picture


def test_picture_review_keep_and_use(app):
    seed_roster(app, [
        {"name": "AARON SOLO", "section": "men", "image": "roster/img/a.jpg", "hash": "ha"},
        {"name": "MARQ QUEN", "section": "men", "image": "roster/img/m.jpg", "hash": "hm"},
    ])
    queue = call(app, "GET", "/api/jobs/picture-review")[1]["queue"]
    assert [q["name"] for q in queue] == ["Aaron Solo", "Marq Quen"]
    call(app, "POST", "/api/jobs/picture-review/w_aaron", {"choice": "keep", "rosterHash": "ha"})
    call(app, "POST", "/api/jobs/picture-review/w_marq", {"choice": "use", "rosterHash": "hm"})
    assert call(app, "GET", "/api/jobs/picture-review")[1]["queue"] == []
    site, _ = app.store.load_site()
    assert site.wrestler("w_aaron").picture == "media/aa.jpg"  # kept
    assert site.wrestler("w_marq").picture.startswith("media/")
    status, body = call(app, "POST", "/api/jobs/picture-review/w_marq",
                        {"choice": "use", "rosterHash": "gone"})
    assert status == 409 and body["error"]["code"] == "roster_changed"


def test_roster_errors_are_explicit(app):
    status, body = call(app, "GET", "/api/wrestlers/w_aaron/roster-picture")
    assert status == 404 and body["error"]["code"] == "no_roster"
    seed_roster(app, [])
    status, body = call(app, "GET", "/api/wrestlers/w_aaron/roster-picture")
    assert status == 404 and body["error"]["code"] == "not_on_roster"
    status, body = call(app, "POST", "/api/jobs/roster-refresh", {})
    assert status == 501 and body["error"]["code"] == "not_configured"


# ---- access management (Cognito via moto) ------------------------------------------------------

@pytest.fixture
def cognito_app(app):
    with mock_aws():
        idp = boto3.client("cognito-idp", region_name="us-east-1")
        pool = idp.create_user_pool(PoolName="aem")["UserPool"]["Id"]
        idp.create_group(UserPoolId=pool, GroupName="superusers")
        idp.admin_create_user(UserPoolId=pool, Username="carson@example.test",
                              UserAttributes=[{"Name": "email", "Value": "carson@example.test"}])
        idp.admin_add_user_to_group(UserPoolId=pool, Username="carson@example.test",
                                    GroupName="superusers")
        app.cognito, app.user_pool_id = idp, pool
        yield app


def test_only_superuser_manages_access(cognito_app):
    for method, path, body in [("GET", "/api/admins", None),
                               ("POST", "/api/admins", {"email": "x@y.z"}),
                               ("DELETE", "/api/admins/x", {}),
                               ("POST", "/api/rebuild", {})]:
        status, resp = call(cognito_app, method, path, body)
        assert status == 403 and resp["error"]["code"] == "superuser_only", path


def test_grant_list_and_revoke(cognito_app):
    su = "superusers"
    status, body = call(cognito_app, "POST", "/api/admins", {"email": " Helper@Example.test "}, groups=su)
    assert status == 200 and "Invited helper@example.test" in body["summary"]
    status, body = call(cognito_app, "POST", "/api/admins", {"email": "helper@example.test"}, groups=su)
    assert status == 409 and body["error"]["code"] == "admin_exists"
    status, body = call(cognito_app, "POST", "/api/admins", {"email": "nope"}, groups=su)
    assert status == 400 and body["error"]["code"] == "bad_email"
    admins = call(cognito_app, "GET", "/api/admins", groups=su)[1]["admins"]
    assert [(a["email"], a["superuser"]) for a in admins] == [
        ("carson@example.test", True), ("helper@example.test", False)]
    status, body = call(cognito_app, "DELETE", "/api/admins/carson@example.test", {}, groups=su)
    assert status == 400 and body["error"]["code"] == "cannot_revoke_self"
    status, _ = call(cognito_app, "DELETE", "/api/admins/helper@example.test", {}, groups=su)
    assert status == 200
    assert len(call(cognito_app, "GET", "/api/admins", groups=su)[1]["admins"]) == 1
    status, body = call(cognito_app, "DELETE", "/api/admins/ghost", {}, groups=su)
    assert status == 404


def test_superuser_cannot_be_revoked_via_api(cognito_app):
    idp, pool = cognito_app.cognito, cognito_app.user_pool_id
    idp.admin_create_user(UserPoolId=pool, Username="other@example.test")
    idp.admin_add_user_to_group(UserPoolId=pool, Username="other@example.test", GroupName="superusers")
    status, body = call(cognito_app, "DELETE", "/api/admins/other@example.test", {}, groups="superusers")
    assert status == 403 and body["error"]["code"] == "cannot_revoke_superuser"


# ---- robustness ------------------------------------------------------------------------

def test_invalid_change_keeps_the_upload_unprocessed(app, cats):
    key = stage(app, mp4_bytes())
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 2, "name": "X", "categoryId": "c_nope", "uploadKey": key})
    assert status == 404
    assert app.store.get_bytes(key) is not None
    assert not app.store.list_keys("media/")  # nothing processed either


def test_failed_save_keeps_the_upload(app, cats, monkeypatch):
    key = stage(app, mp4_bytes())

    def boom(site, version):
        raise RuntimeError("S3 down")
    monkeypatch.setattr(app.store, "save_site", boom)
    status, _ = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 2, "name": "X", "categoryId": cats["Finishers"], "uploadKey": key})
    assert status == 500 and app.store.get_bytes(key) is not None


def test_audit_failure_does_not_report_a_saved_change_as_failed(app, monkeypatch):
    def boom(entry, now):
        raise RuntimeError("audit bucket unavailable")
    monkeypatch.setattr(app.store, "append_audit", boom)
    status, body = call(app, "PATCH", "/api/wrestlers/w_aaron", {"status": "alumni"})
    assert status == 200 and app.store.load_site()[0].wrestler("w_aaron").status == "alumni"


def test_full_rebuild_survives_a_concurrent_add(app, monkeypatch):
    """An admin adds a wrestler while the rebuild is writing pages: the new
    page must not be deleted as 'stale', and the home page must list them."""
    real_put = app.store.put_pages
    raced = []

    def racing_put(pages):
        real_put(pages)
        if not raced:
            raced.append(1)
            call(app, "POST", "/api/wrestlers", {"name": "Racer", "gender": "men"})
    monkeypatch.setattr(app.store, "put_pages", racing_put)
    app.full_rebuild()
    assert page(app, "men/Racer/index.html")
    assert '<div class="nameplate">Racer</div>' in page(app, "index.html")


def test_full_rebuild_gives_up_if_data_never_settles(app, monkeypatch):
    real_load = app.store.load_site
    n = iter(range(1000))
    monkeypatch.setattr(app.store, "load_site", lambda: (real_load()[0], f"v{next(n)}"))
    with pytest.raises(Exception) as e:
        app.full_rebuild()
    assert getattr(e.value, "code", "") == "rebuild_busy"


# ---- roster download job --------------------------------------------------------------------

def test_no_roster_message_points_at_the_real_button(app):
    status, body = call(app, "GET", "/api/wrestlers/w_aaron/roster-picture")
    assert status == 404 and body["error"]["code"] == "no_roster"
    assert "More → Picture review" in body["error"]["message"]
    assert "'Download roster again'" in body["error"]["message"]
    assert "upload a picture instead" in body["error"]["message"]


def test_roster_refresh_not_configured_without_a_dispatcher(app):
    status, body = call(app, "POST", "/api/jobs/roster-refresh", {})
    assert status == 501 and body["error"]["code"] == "not_configured"


def test_roster_refresh_uses_the_dispatchers_note(app):
    app.dispatch_roster = lambda: "Downloading locally."
    status, body = call(app, "POST", "/api/jobs/roster-refresh", {})
    assert (status, body["note"]) == (202, "Downloading locally.")
    app.dispatch_roster = lambda: None  # no note of its own: the default one
    assert "in the background" in call(app, "POST", "/api/jobs/roster-refresh", {})[1]["note"]


# ---- the roster download on AWS: a background run of the same Lambda --------------

def test_lambda_roster_dispatch_starts_a_background_run(app):
    from aem.api import lambda_roster_dispatcher

    started = []
    dispatch = lambda_roster_dispatcher(app.store, lambda: started.append(1), clock=lambda: NOW)
    assert "in the background" in dispatch() and started == [1]


@pytest.mark.parametrize("started_at, starts", [
    ("2026-12-10T11:58:00Z", False),  # 2 minutes ago: still running
    ("2026-12-10T11:00:00Z", True),   # an hour ago: that run crashed, start again
    ("garbled", True),
])
def test_lambda_roster_dispatch_one_at_a_time(app, started_at, starts):
    from aem.api import lambda_roster_dispatcher

    app.store.put_bytes("roster/status.json", json.dumps(
        {"state": "running", "startedAt": started_at}).encode(), "application/json", "no-store")
    started = []
    note = lambda_roster_dispatcher(app.store, lambda: started.append(1), clock=lambda: NOW)()
    assert bool(started) == starts
    assert ("already running" in note) == (not starts)


def test_roster_task_reports_without_raising(app):
    from aem.api import run_roster_task
    from aem.errors import AdminError

    ok = run_roster_task(app.store, "schedule", scrape=lambda s: {"entries": [1, 2, 3]})
    assert ok == {"ok": True, "entries": 3}

    def broken(store):
        raise AdminError("roster_page_changed", "No people found.")
    assert run_roster_task(app.store, "schedule", scrape=broken) == {"ok": False, "code": "roster_page_changed"}


def test_picture_review_reports_the_roster_job(app):
    assert call(app, "GET", "/api/jobs/picture-review")[1]["rosterJob"] is None
    app.store.put_bytes("roster/status.json", json.dumps(
        {"state": "failed", "error": "page changed", "code": "roster_page_changed"}).encode(),
        "application/json", "no-store")
    job = call(app, "GET", "/api/jobs/picture-review")[1]["rosterJob"]
    assert job["state"] == "failed" and job["error"] == "page changed"


def test_dev_server_runs_the_roster_download_in_the_background(tmp_path):
    import threading
    from aem.devserver import roster_dispatcher
    started, release = threading.Event(), threading.Event()
    runs = []

    def slow_scrape(store):
        runs.append(store)
        started.set()
        release.wait(5)

    store = LocalStore(tmp_path)
    dispatch = roster_dispatcher(store, slow_scrape)
    assert "background" in dispatch()
    assert started.wait(5)
    assert "already running" in dispatch()  # one at a time
    release.set()
    for _ in range(100):  # the thread finishes and frees the lock
        if "background" in (note := dispatch()):
            break
        threading.Event().wait(0.02)
    assert "background" in note and len(runs) == 2
    release.set()


def test_dev_server_logs_a_failed_download(tmp_path, capsys):
    import threading
    from aem.devserver import roster_dispatcher
    from aem.errors import AdminError
    done = threading.Event()

    def failing(store):
        try:
            raise AdminError("roster_page_changed", "The page changed.")
        finally:
            done.set()

    roster_dispatcher(LocalStore(tmp_path), failing)()
    assert done.wait(5)
    for _ in range(100):
        if "Roster download failed: The page changed." in capsys.readouterr().out:
            break
        threading.Event().wait(0.02)
    else:
        pytest.fail("failure not logged")


def test_duplicate_move_question_keeps_the_upload_for_the_answer(app, cats):
    key = stage(app, mp4_bytes())
    move = {"version": 2, "name": "corkscrew kick", "categoryId": cats["Finishers"], "uploadKey": key}
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", move)
    assert status == 409 and body["error"]["code"] == "duplicate_move"
    assert body["error"]["details"]["moveId"] == "m_a2"
    assert app.store.get_bytes(key) is not None  # still staged: no second upload needed
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {**move, "ifDuplicate": "replace"})
    assert status == 200 and body["result"] == {"moveId": "m_a2", "replaced": True}
    assert app.store.get_bytes(key) is None  # used up
    html = page(app, "men/Aaron Solo/index.html")
    assert '<span class="move-main">corkscrew kick</span>' in html  # now a V2 move
    site, _ = app.store.load_site()
    assert len(site.wrestler("w_aaron").moves) == 2


def test_duplicate_move_can_be_added_anyway(app, cats):
    key = stage(app, mp4_bytes())
    status, body = call(app, "POST", "/api/wrestlers/w_aaron/moves", {
        "version": 1, "name": "Corkscrew Kick", "categoryId": cats["Signature Moves"],
        "uploadKey": key, "ifDuplicate": "add"})
    assert status == 200
    site, _ = app.store.load_site()
    assert [m.name for m in site.wrestler("w_aaron").moves].count("Corkscrew Kick") == 2


# ---- tag-team moves: who does them --------------------------------------------------

def test_add_team_move_for_some_members_and_remove_for_one(app, cats):
    call(app, "PATCH", "/api/teams/t_pp", {"memberIds": ["w_isiah", "w_marq", "w_aaron"]})
    key = stage(app, mp4_bytes())
    status, body = call(app, "POST", "/api/teams/t_pp/moves", {
        "version": 2, "name": "Assisted Senton", "categoryId": cats["Tag Team Moves"],
        "uploadKey": key, "performerIds": ["w_isiah", "w_marq"]})
    assert status == 200, body
    mid = body["result"]["moveId"]
    assert "Assisted Senton" in page(app, "men/Marq Quen/index.html")
    assert "Assisted Senton" not in page(app, "men/Aaron Solo/index.html")

    status, body = call(app, "DELETE", f"/api/teams/t_pp/moves/{mid}", {"onlyWrestlerId": "w_marq"})
    assert status == 200, body
    assert "Assisted Senton" not in page(app, "men/Marq Quen/index.html")
    assert "Assisted Senton" in page(app, "men/Isiah Kassidy/index.html")


def test_bad_performer_ids_keep_the_upload(app, cats):
    key = stage(app, mp4_bytes())
    for bad, code in (("w_isiah", "bad_field"), ([], "no_performers"), (["w_willow"], "not_a_member")):
        status, body = call(app, "POST", "/api/teams/t_pp/moves", {
            "version": 2, "name": "X", "categoryId": cats["Tag Team Moves"],
            "uploadKey": key, "performerIds": bad})
        assert body["error"]["code"] == code
    status, _ = call(app, "POST", "/api/teams/t_pp/moves", {
        "version": 2, "name": "X", "categoryId": cats["Tag Team Moves"], "uploadKey": key})
    assert status == 200


def test_remove_for_one_wrestler_is_only_for_team_moves(app):
    status, body = call(app, "DELETE", "/api/wrestlers/w_aaron/moves/m_a1", {"onlyWrestlerId": "w_aaron"})
    assert status == 400 and body["error"]["code"] == "bad_field"


def test_move_suggestions_are_saved_and_shown_on_the_moves_page(app):
    status, body = call(app, "POST", "/api/move-suggestions", {"suggestions": ["Brainbuster", "brainbuster", "Lariat"]})
    assert status == 200 and "Brainbuster, Lariat" in body["summary"]
    assert call(app, "GET", "/api/state")[1]["moveSuggestions"] == ["Brainbuster", "Lariat"]
    assert '?q=Lariat">Lariat</a>' in page(app, "moves/index.html")
    status, body = call(app, "POST", "/api/move-suggestions", {"suggestions": "Lariat"})
    assert status == 400 and body["error"]["code"] == "bad_field"


# ---- recent changes (audit log) ------------------------------------------------------

def _put_audit(app, n):
    for i in range(n):
        key = f"audit/2026/{1 + i // 40:02d}/2026{1 + i // 40:02d}01T{i:06d}-abcd{i:04d}.json"
        app.store.put_bytes(key, json.dumps({"at": f"t{i}", "by": "x@y.z", "summary": f"change {i}"}).encode(),
                            "application/json", "no-store")


def test_recent_changes_is_owner_only(app):
    status, body = call(app, "GET", "/api/audit")
    assert status == 403 and body["error"]["code"] == "superuser_only"


def test_recent_changes_newest_first_in_pages(app):
    _put_audit(app, 120)  # spread over three months
    status, body = call(app, "GET", "/api/audit", groups="superusers")
    assert status == 200 and body["total"] == 120
    assert [e["summary"] for e in body["entries"][:2]] == ["change 119", "change 118"]
    assert len(body["entries"]) == 50 and body["nextBefore"] == body["entries"][-1]["key"]
    seen = [e["summary"] for e in body["entries"]]
    while body["nextBefore"]:
        status, body = call(app, "GET", "/api/audit", groups="superusers",
                            query={"before": body["nextBefore"]})
        seen += [e["summary"] for e in body["entries"]]
    assert seen == [f"change {i}" for i in range(119, -1, -1)]  # every entry once, in order


def test_recent_changes_lists_real_edits_and_unreadable_entries(app):
    status, _ = call(app, "PATCH", "/api/wrestlers/w_aaron", {"name": "Aaron Renamed"})
    assert status == 200
    app.store.put_bytes("audit/2099/01/20990101T000000-broken00.json", b"{not json",
                        "application/json", "no-store")
    status, body = call(app, "GET", "/api/audit", groups="superusers")
    broken, edit = body["entries"][0], body["entries"][1]
    assert broken["key"].endswith("broken00.json") and "unreadable" in broken
    assert edit["by"] == "carson@example.test" and "Aaron Renamed" in edit["summary"]
    assert edit["action"] == "PATCH /api/wrestlers/w_aaron" and edit["request"] == {"name": "Aaron Renamed"}


def test_recent_changes_rejects_odd_cursors(app):
    status, body = call(app, "GET", "/api/audit", groups="superusers", query={"before": "../data/site.json"})
    assert status == 400 and body["error"]["code"] == "bad_field"
