"""End-to-end tests of the admin editor in a real (headless) browser.

The dev server (src/aem/devserver.py) runs the real API against a temporary
folder, so these exercise admin.js, the API, rendering and storage together.

Needs Playwright:  pip install -r requirements-dev.txt && playwright install chromium
Skipped automatically when Playwright isn't installed.
"""

import json
import re
import threading

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

from aem import ops  # noqa: E402
from aem.devserver import ADMIN_PREFIX, Server, build_app, make_handler  # noqa: E402
from aem.storage import _site_bytes  # noqa: E402

MB = 1024 * 1024


def mp4(size=4000, brand=b"isom"):
    head = b"\x00\x00\x00\x18ftyp" + brand + b"\x00\x00\x02\x00isomiso2"
    return head + b"\x00" * (size - len(head))


@pytest.fixture
def server(site, tmp_path):
    data = tmp_path / "site.json"
    data.write_bytes(_site_bytes(site))
    app = build_app(tmp_path / "bucket", data)
    httpd = Server(("127.0.0.1", 0), make_handler(app, []))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    yield base, app
    httpd.shutdown()


@pytest.fixture
def admin(server, page):
    base, app = server
    page.goto(f"{base}/{ADMIN_PREFIX}/")
    expect(page.locator(".aem-toolbar")).to_contain_text("local@dev")
    return page, base, app


def dialog(page):
    return page.locator(".aem-dialog")


def test_public_page_has_no_admin_tools(server, page):
    base, _ = server
    page.goto(base + "/")
    expect(page.locator(".pfp")).to_have_count(3)  # Willow is alumni
    assert page.locator(".aem-toolbar").count() == 0
    assert "admin.js" not in page.content() and ADMIN_PREFIX not in page.content()


def test_edit_toggle_shows_hover_menus(admin):
    page, _, _ = admin
    tile = page.locator(".pfp", has_text="AARON SOLO")
    expect(tile.locator(".aem-menu-btn")).to_be_hidden()
    page.click("#aem-edit-toggle")
    tile.hover()
    tile.locator(".aem-menu-btn").click()
    menu = tile.locator(".aem-menu")
    for label in ["Rename", "Change picture", "Move to Women", "Move to Alumni", "Remove…"]:
        expect(menu.get_by_role("button", name=label, exact=True)).to_be_visible()


def test_add_wrestler_with_placeholder(admin):
    page, base, _ = admin
    page.click("text=Add wrestler")
    d = dialog(page)
    d.locator("input[type=text]").fill("Zed Newman")
    d.get_by_label("Placeholder for now").check()
    d.get_by_role("button", name="Add wrestler").click()
    page.wait_for_url(f"**/{ADMIN_PREFIX}/men/Zed%20Newman/")
    page.goto(base + "/")
    expect(page.locator(".pfp", has_text="ZED NEWMAN")).to_be_visible()


def test_duplicate_name_error_is_shown_in_full(admin):
    page, _, _ = admin
    page.click("text=Add wrestler")
    d = dialog(page)
    d.locator("input[type=text]").fill("aaron solo")
    expect(d.locator(".aem-warn")).to_contain_text("Already on the site: Aaron Solo")
    d.get_by_label("Placeholder for now").check()
    d.get_by_role("button", name="Add wrestler").click()
    expect(d.locator(".aem-error")).to_contain_text("Error code: name_taken (HTTP 409)")


def test_remove_needs_typed_name_then_restore(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("text=Aaron Solo ▾")
    page.click(".aem-menu >> text=Remove…")
    d = dialog(page)
    go = d.get_by_role("button", name="Remove wrestler")
    expect(go).to_be_disabled()
    d.locator("input").fill("aaron solo")
    expect(go).to_be_disabled()
    d.locator("input").fill("Aaron Solo")
    go.click()
    page.wait_for_url(f"**/{ADMIN_PREFIX}/")
    expect(page.locator(".pfp", has_text="AARON SOLO")).to_have_count(0)

    page.click("text=More ▾")
    page.click(".aem-menu >> text=Restore wrestler")
    d = dialog(page)
    expect(d).to_contain_text("30 days left")
    d.get_by_role("button", name="Restore").click()
    page.wait_for_url(f"**/{ADMIN_PREFIX}/men/Aaron%20Solo/")


def test_add_v2_move_with_upload_shows_overlay(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("text=Add move")
    d = dialog(page)
    d.locator("input[type=file]").set_input_files(
        files=[{"name": "Aaron Solo - Rope Choke.mp4", "mimeType": "video/mp4", "buffer": mp4()}])
    expect(d.get_by_label("Move name")).to_have_value("Rope Choke")  # prefilled from file name
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-added")).to_contain_text("Added 'Rope Choke'")  # opened again
    d.get_by_role("button", name="Close").click()  # closing reloads to show it
    expect(page.locator(".move-label", has_text="Rope Choke")).to_be_visible(timeout=10000)


def test_add_move_reopens_with_same_type_for_the_next_one(admin):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.get_by_role("button", name="Add move", exact=True).click()
    d = dialog(page)
    d.get_by_label("V1: name is already in the video").check()
    for i, move in enumerate(["Spear", "Lariat", "Suplex"], start=1):
        d.locator("input[type=file]").set_input_files(
            files=[{"name": f"Aaron Solo - {move}.mp4", "mimeType": "video/mp4", "buffer": mp4()}])
        d.get_by_role("button", name="Add move").click()
        expect(d.locator(".aem-added")).to_contain_text(f"Added '{move}'")
        if i > 1:
            expect(d.locator(".aem-added")).to_contain_text(f"({i} moves so far)")
        # a fresh window: same Type and category, empty file and name
        expect(d.get_by_label("V1: name is already in the video")).to_be_checked()
        expect(d.get_by_label("Move name")).to_have_value("")
        expect(d.locator("input[type=file]")).to_have_value("")
        expect(d.locator("input[type=file]")).to_be_focused()
    assert page.locator(".video").count() == 2  # no reload yet: the page still shows the old list
    site, _ = app.store.load_site()
    added = [m for m in site.wrestler("w_aaron").moves if m.name in ("Spear", "Lariat", "Suplex")]
    assert [m.version for m in added] == [1, 1, 1]  # each saved straight away
    d.get_by_role("button", name="Cancel").click()
    expect(page.locator(".video")).to_have_count(5)  # reloaded once, showing all three


def test_closing_add_move_without_adding_does_not_reload(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.evaluate("window.notReloaded = true")
    page.get_by_role("button", name="Add move", exact=True).click()
    dialog(page).get_by_role("button", name="Close").click()
    page.wait_for_timeout(500)
    assert page.evaluate("window.notReloaded === true")


@pytest.mark.parametrize("name,data,expected", [
    ("big.mp4", mp4(3 * MB), "the limit is 2.00 MB"),
    ("renamed.mp4", mp4(brand=b"qt  "), "Error code: not_mp4"),
])
def test_bad_video_errors_are_explicit(admin, name, data, expected):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("text=Add move")
    d = dialog(page)
    d.locator("input[type=file]").set_input_files(
        files=[{"name": name, "mimeType": "video/mp4", "buffer": data}])
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-error")).to_contain_text(expected)


def test_team_category_offers_teams_and_new_team(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    page.click("text=Add move")
    d = dialog(page)
    d.get_by_label("Category").select_option(label="Tag Team Moves (tag team)")
    team = d.get_by_label("Team", exact=True)
    expect(team.locator("option")).to_have_text(["Private Party", "New team…"])
    team.select_option(label="New team…")
    expect(d.get_by_label("Team name")).to_be_visible()


def test_v1_move_rename_is_explained(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("#aem-edit-toggle")
    video = page.locator(".video").first
    video.hover()
    video.locator(".aem-menu-btn").click()
    video.locator(".aem-menu >> text=Rename").click()
    expect(dialog(page)).to_contain_text("V1 video")


def test_v2_move_rename_with_a_chosen_line_break(admin):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/women/Willow%20Nightingale/")
    page.click("#aem-edit-toggle")
    video = page.locator(".video.v2").first
    video.hover()
    video.locator(".aem-menu-btn").click()
    video.locator(".aem-menu >> text=Rename").click()
    d = dialog(page)
    box = d.get_by_label("Name")
    box.fill("Doctor Bomb")
    box.press("End")
    box.press("Enter")  # Enter starts a new line, it doesn't save
    box.type("#2 Topé")
    expect(d).to_be_visible()
    d.get_by_role("button", name="Rename", exact=True).click()
    expect(page.locator(".move-main.manual")).to_have_text("Doctor Bomb\n#2 Topé", timeout=10000)
    move = app.store.load_site()[0].wrestler("w_willow").moves[0]
    assert (move.name, move.line_breaks) == ("Doctor Bomb #2 Topé", [11])
    # Opening Rename again shows the break where it was put.
    video = page.locator(".video.v2").first
    video.hover()
    video.locator(".aem-menu-btn").click()
    video.locator(".aem-menu >> text=Rename").click()
    expect(dialog(page).get_by_label("Name")).to_have_value("Doctor Bomb\n#2 Topé")


def test_a_line_too_long_for_the_video_is_explained(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/women/Willow%20Nightingale/")
    page.click("#aem-edit-toggle")
    video = page.locator(".video.v2").first
    video.hover()
    video.locator(".aem-menu-btn").click()
    video.locator(".aem-menu >> text=Rename").click()
    d = dialog(page)
    d.get_by_label("Name").fill("Doctor\n" + "W" * 30)
    d.get_by_role("button", name="Rename", exact=True).click()
    expect(d.locator(".aem-error")).to_contain_text("too long to fit across the video")


def test_change_from_an_older_page_keeps_both_changes(admin):
    page, _, app = admin
    site, version = app.store.load_site()  # someone else saves after the page loaded
    site.wrestler("w_marq").status = "alumni"
    app.store.save_site(site, version)
    page.click("#aem-edit-toggle")
    tile = page.locator(".pfp", has_text="AARON SOLO")
    tile.hover()
    tile.locator(".aem-menu-btn").click()
    tile.locator(".aem-menu >> text=Move to Alumni").click()
    dialog(page).get_by_role("button", name="Yes").click()
    expect(page.locator(".pfp", has_text="AARON SOLO")).to_have_count(0)  # reloaded
    site, _ = app.store.load_site()
    assert site.wrestler("w_aaron").status == site.wrestler("w_marq").status == "alumni"


def test_manage_categories_add_and_refused_remove(admin):
    page, _, _ = admin
    page.click("text=More ▾")
    page.click(".aem-menu >> text=Manage categories")
    d = dialog(page)
    page.once("dialog", lambda dlg: dlg.accept())  # the browser confirm()
    d.locator("li", has_text=re.compile(r"^Finishers")).get_by_role("button", name="Remove").click()
    expect(d.locator(".aem-error")).to_contain_text("category_in_use")
    expect(d.locator(".aem-error")).to_contain_text("usedBy: Aaron Solo, Isiah Kassidy")


def test_access_dialog_explains_missing_cognito(admin):
    page, _, _ = admin
    page.click("text=More ▾")
    page.click(".aem-menu >> text=Admin access")
    expect(dialog(page).locator(".aem-error")).to_contain_text("not_configured")


def test_recent_changes_lists_edits_newest_first_with_filter(admin):
    page, _, app = admin
    for name in ("Aaron Renamed", "Aaron Again"):
        resp = app.handle({"rawPath": "/api/wrestlers/w_aaron", "body": json.dumps({"name": name}),
                           "requestContext": {"http": {"method": "PATCH"}, "authorizer": {"jwt": {"claims": {
                               "email": "helper@example.test", "cognito:groups": "superusers"}}}}})
        assert resp["statusCode"] == 200
    page.click("text=More ▾")
    page.click(".aem-menu >> text=Recent changes")
    d = dialog(page)
    rows = d.locator(".aem-change")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("to 'Aaron Again'")
    expect(rows.first).to_contain_text("helper@example.test")
    expect(d).to_contain_text("Showing the newest 2 of 2 changes. That's everything.")
    rows.first.locator("summary").click()
    expect(rows.first.locator("pre")).to_contain_text("PATCH /api/wrestlers/w_aaron")
    d.get_by_label("Filter").fill("renamed wrestler 'aaron solo'")
    expect(rows.nth(0)).to_be_hidden()
    expect(rows.nth(1)).to_be_visible()
    expect(d).to_contain_text("1 of the 2 loaded changes match.")


def test_admin_settings_include_root(admin):
    page, _, _ = admin
    settings = json.loads(page.locator("#aem-admin-settings").text_content())
    assert settings["root"] == f"/{ADMIN_PREFIX}/"


def test_search_hides_empty_sections_and_says_no_match(server, page):
    base, _ = server
    page.goto(base + "/men/Aaron%20Solo/")
    page.fill("#searchInput", "corkscrew")
    expect(page.locator(".moveset", has_text="Signature Moves")).to_be_visible()
    expect(page.locator(".moveset", has_text="Finishers")).to_be_hidden()
    page.fill("#searchInput", "zzz")
    expect(page.locator(".nomatch")).to_be_visible()
    page.fill("#searchInput", "")
    expect(page.locator(".moveset")).to_have_count(2)
    expect(page.locator(".nomatch")).to_be_hidden()


def test_wrestler_page_search_is_shareable_and_quotes_match_one_move(server, page):
    base, _ = server
    page.goto(base + "/men/Aaron%20Solo/")
    page.fill("#searchInput", "corkscrew kick")
    expect(page).to_have_url(re.compile(r"/men/Aaron%20Solo/\?q=corkscrew%20kick$"))  # copy and send
    page.fill("#searchInput", "")
    expect(page).to_have_url(re.compile(r"/men/Aaron%20Solo/$"))

    videos = page.locator(".video")
    page.goto(base + "/men/Aaron%20Solo/?q=%22corkscrew%20kick%22")  # a shared link, quoted
    expect(page.locator("#searchInput")).to_have_value('"corkscrew kick"')
    expect(videos.filter(has=page.locator('video[aria-label="Corkscrew Kick"]'))).to_be_visible()
    expect(videos.filter(has=page.locator('video[aria-label="Double Underhook Facebuster"]'))).to_be_hidden()
    page.goto(base + "/men/Aaron%20Solo/?q=%22corkscrew%22")  # quoted = the whole name only
    expect(page.locator(".nomatch")).to_be_visible()
    page.goto(base + "/men/Aaron%20Solo/?q=corkscrew")  # unquoted = contains
    expect(page.locator(".nomatch")).to_be_hidden()


def test_home_page_search_leaves_the_address_alone(server, page):
    base, _ = server
    page.goto(base + "/")
    page.fill("#searchInput", "aaron")
    expect(page.locator(".pfp:visible")).to_have_count(1)
    assert "?q=" not in page.url


def test_dialog_keeps_keyboard_focus_and_returns_it(admin):
    page, _, _ = admin
    opener = page.get_by_role("button", name="Add wrestler", exact=True)
    opener.focus()
    page.keyboard.press("Enter")
    for _ in range(30):
        page.keyboard.press("Tab")
        assert page.evaluate("() => !!document.activeElement.closest('.aem-dialog')")
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()


def test_toolbar_never_covers_the_page_on_phones(server, browser):
    base, _ = server
    ctx = browser.new_context(viewport={"width": 390, "height": 700})
    p = ctx.new_page()
    p.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    expect(p.locator(".aem-toolbar")).to_be_visible()
    bar_h = p.evaluate("() => document.querySelector('.aem-toolbar').offsetHeight")
    pad = p.evaluate("() => parseInt(getComputedStyle(document.body).paddingBottom)")
    assert pad >= bar_h
    ctx.close()


def test_sticky_nav_stays_above_videos(server, page):
    base, _ = server
    page.goto(base + "/men/Aaron%20Solo/")
    page.mouse.wheel(0, 2000)
    page.wait_for_timeout(300)
    nav = page.locator("#navbar")
    expect(nav).to_have_class(re.compile("sticky"))
    box = nav.bounding_box()
    top = page.evaluate("([x, y]) => document.elementFromPoint(x, y).closest('#navbar') !== null",
                        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
    assert top


def test_reduced_motion_means_no_autoplay_and_tap_to_play(server, browser):
    base, _ = server
    ctx = browser.new_context(reduced_motion="reduce")
    p = ctx.new_page()
    p.goto(base + "/men/Aaron%20Solo/")
    box = p.locator(".video").first
    expect(box).to_have_class(re.compile("tap-to-play"))
    expect(box).to_have_attribute("role", "button")
    assert p.evaluate("() => [...document.querySelectorAll('video')].every(v => !v.autoplay)")
    expect(box).to_have_attribute("aria-label", re.compile("^Play "))
    ctx.close()


def test_videos_autoplay_normally(server, page):
    base, _ = server
    page.goto(base + "/men/Aaron%20Solo/")
    expect(page.locator(".video").first).not_to_have_class(re.compile("tap-to-play"))
    assert page.evaluate("() => document.querySelector('video').autoplay")


def test_roster_suggestion_keeps_capitals(admin):
    page, _, app = admin
    app.store.put_bytes("roster/roster.json", json.dumps({"entries": [
        {"name": "MJF", "section": "men", "image": "roster/img/m.jpg", "hash": "hm"}]}).encode(),
        "application/json", "no-store")
    page.get_by_role("button", name="Add wrestler", exact=True).click()
    d = dialog(page)
    d.locator("input[type=text]").fill("MFJ")
    d.locator(".aem-chip", has_text="MJF").click()
    expect(d.locator("input[type=text]")).to_have_value("MJF")
    expect(d.locator(".aem-ok")).to_contain_text("On the AEW roster as MJF")


# ---- roster download and Picture review -----------------------------------------------

def fake_roster_scrape(fail=False):
    """Stands in for the AEW download: a short "running" phase, then either a
    roster with a new photo of Aaron Solo, or a recorded failure."""
    import io
    import time
    from PIL import Image
    from aem.roster_scrape import _write_status

    def scrape(store):
        _write_status(store, state="running", startedAt="2026-12-10T12:00:00Z")
        time.sleep(1)
        if fail:
            _write_status(store, state="failed", startedAt="2026-12-10T12:00:00Z",
                          finishedAt="2026-12-10T12:00:01Z", code="roster_page_changed",
                          error="The AEW roster page has no __NUXT_DATA__ block any more.")
            raise RuntimeError("failed")
        buf = io.BytesIO()
        Image.new("RGB", (400, 400), (200, 30, 30)).save(buf, "JPEG")
        store.put_bytes("roster/img/new.jpg", buf.getvalue(), "image/jpeg", "no-store")
        store.put_bytes("roster/roster.json", json.dumps({
            "scrapedAt": "2026-12-10T12:00:01Z", "source": "test", "entries": [
                {"name": "Aaron Solo", "section": "men", "image": "roster/img/new.jpg",
                 "hash": "h-new", "imageUrl": "x"}]}).encode(), "application/json", "no-store")
        _write_status(store, state="done", startedAt="2026-12-10T12:00:00Z",
                      finishedAt="2026-12-10T12:00:01Z", entries=1)
    return scrape


@pytest.fixture(params=[False, True], ids=["works", "fails"])
def roster_admin(request, site, tmp_path, page):
    data = tmp_path / "site.json"
    data.write_bytes(_site_bytes(site))
    app = build_app(tmp_path / "bucket", data, scrape=fake_roster_scrape(fail=request.param))
    httpd = Server(("127.0.0.1", 0), make_handler(app, []))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page.goto(f"http://127.0.0.1:{httpd.server_port}/{ADMIN_PREFIX}/")
    expect(page.locator(".aem-toolbar")).to_contain_text("local@dev")
    yield page, request.param
    httpd.shutdown()


def test_download_roster_then_review_pictures(roster_admin):
    page, fails = roster_admin
    page.get_by_role("button", name="More").click()
    page.get_by_role("button", name="Picture review").click()
    d = dialog(page)
    expect(d).to_contain_text("hasn't been downloaded yet")
    d.get_by_role("button", name="Download roster again").click()
    expect(d).to_contain_text("Downloading the AEW roster")  # the note, then the running state
    if fails:  # the failure is shown in full once the background run ends
        expect(d.locator(".aem-error-msg")).to_contain_text(
            "The last roster download (2026-12-10 12:00 UTC) failed: The AEW roster page has no "
            "__NUXT_DATA__", timeout=15000)
        expect(d).to_contain_text("roster_page_changed")
    else:  # refreshes by itself when done and offers the new photo
        expect(d).to_contain_text("AEW roster downloaded 2026-12-10 12:00 UTC.", timeout=15000)
        expect(d).to_contain_text("Aaron Solo (1 of 1)")
        d.get_by_role("button", name="Use new").click()
        expect(d).to_contain_text("All done")


def test_change_picture_before_the_roster_is_downloaded_says_where_to_go(admin):
    page, _, _ = admin
    page.click("#aem-edit-toggle")
    tile = page.locator(".pfp", has_text="Aaron Solo")
    tile.hover()
    tile.locator(".aem-menu-btn").click()
    tile.get_by_role("button", name="Change picture").click()
    d = dialog(page)
    d.get_by_role("button", name="Check AEW site for a new picture").click()
    expect(d.locator(".aem-error-msg")).to_contain_text("open More → Picture review")


@pytest.mark.parametrize("choice", ["Replace the existing move", "Add as a duplicate"])
def test_adding_a_move_with_an_existing_name_asks_first(admin, choice):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    uploads = []
    page.on("request", lambda r: uploads.append(r.url) if "/local-upload/" in r.url else None)
    page.get_by_role("button", name="Add move", exact=True).click()
    d = dialog(page)
    d.locator("input[type=file]").set_input_files(
        files=[{"name": "Aaron Solo - Corkscrew Kick.mp4", "mimeType": "video/mp4", "buffer": mp4()}])
    d.get_by_role("button", name="Add move").click()
    question = d.locator(".aem-duplicate")
    expect(question).to_contain_text(
        "'Aaron Solo' already has a move called 'Corkscrew Kick' (V1, Signature Moves)")
    expect(question.get_by_role("button", name="Replace the existing move")).to_be_focused()
    question.get_by_role("button", name=choice).click()
    verb = "Replaced" if choice.startswith("Replace") else "Added"
    expect(d.locator(".aem-added")).to_contain_text(f"{verb} 'Corkscrew Kick'")
    assert len(uploads) == 1  # the answer reused the upload
    site, _ = app.store.load_site()
    names = [m.name for m in site.wrestler("w_aaron").moves]
    assert names.count("Corkscrew Kick") == (1 if verb == "Replaced" else 2)


def test_changing_the_name_clears_the_duplicate_question(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.get_by_role("button", name="Add move", exact=True).click()
    d = dialog(page)
    d.locator("input[type=file]").set_input_files(
        files=[{"name": "Aaron Solo - Corkscrew Kick.mp4", "mimeType": "video/mp4", "buffer": mp4()}])
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-duplicate")).to_be_visible()
    d.get_by_label("Move name").fill("Corkscrew Kick 2")
    expect(d.locator(".aem-duplicate")).to_have_count(0)
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-added")).to_contain_text("Added 'Corkscrew Kick 2'")



# ---- toolbar and edit buttons ---------------------------------------------------------

def test_mode_button_says_which_mode_it_switches_to(admin):
    page, _, _ = admin
    toggle = page.locator("#aem-edit-toggle")
    expect(toggle).to_have_accessible_name("Edit Mode")
    expect(toggle).to_have_attribute("aria-pressed", "false")
    toggle.click()
    expect(toggle).to_have_accessible_name("View Mode")
    expect(toggle).to_have_attribute("aria-pressed", "true")
    toggle.click()
    expect(toggle).to_have_accessible_name("Edit Mode")


def test_add_wrestler_only_on_home_and_alumni(admin):
    page, base, _ = admin
    for path in ["", "alumni.html"]:
        page.goto(f"{base}/{ADMIN_PREFIX}/{path}")
        expect(page.get_by_role("button", name="Add wrestler", exact=True)).to_be_visible()
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    expect(page.get_by_role("button", name="Add move", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Add wrestler", exact=True)).to_have_count(0)


@pytest.mark.parametrize("path, width", [("", 1280), ("men/Isiah%20Kassidy/", 1280),
                                         ("men/Isiah%20Kassidy/", 390)])
def test_toolbar_buttons_are_all_the_same_height(admin, path, width):
    page, base, _ = admin
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{base}/{ADMIN_PREFIX}/{path}")
    expect(page.locator(".aem-toolbar")).to_contain_text("local@dev")
    heights = page.evaluate("""[...document.querySelectorAll(
        '.aem-toolbar > button, .aem-toolbar > .aem-hover > button')]
        .map(b => b.getBoundingClientRect().height)""")
    assert len(heights) >= 4 and len(set(heights)) == 1, heights


def test_buttons_have_emoji_but_plain_names(admin):
    page, base, _ = admin
    page.click("#aem-edit-toggle")
    tile = page.locator(".pfp", has_text="Aaron Solo")
    tile.locator(".aem-menu-btn").click()
    picture = tile.get_by_role("button", name="Change picture", exact=True)
    expect(picture.locator(".aem-ico")).to_have_text("🖼️")
    expect(picture.locator(".aem-ico")).to_have_attribute("aria-hidden", "true")
    expect(tile.get_by_role("button", name="Aliases", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Add wrestler", exact=True).locator(".aem-ico")).to_have_text("🤼")


def test_edit_mode_shows_every_edit_button_without_hovering(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    buttons = page.locator(".aem-menu-btn")
    # admin.js adds the buttons once sign-in and the site state have loaded:
    # wait for them before counting (a slow machine counted 0 here).
    expect(buttons.first).to_be_attached()
    assert buttons.count() >= 4  # headings, team heading, videos
    for i in range(buttons.count()):
        expect(buttons.nth(i)).to_be_hidden()  # View Mode: none
    page.click("#aem-edit-toggle")
    page.mouse.move(0, 0)  # hovering nothing
    for i in range(buttons.count()):
        expect(buttons.nth(i)).to_be_visible()
        assert buttons.nth(i).evaluate("b => getComputedStyle(b.parentNode).opacity") == "1"


def test_heading_edit_button_sits_next_to_the_heading_text(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    page.click("#aem-edit-toggle")
    for sel in ["h2.textheading", "h3.teamheading"]:
        heading = page.locator(sel).first
        text_right = heading.evaluate("""h => { const r = document.createRange();
            r.selectNodeContents(h.firstChild); return r.getBoundingClientRect().right; }""")
        box = heading.locator(".aem-menu-btn").bounding_box()
        assert 0 < box["x"] - text_right < 30, (sel, box["x"], text_right)  # just after the text
        hbox = heading.bounding_box()
        mid_text = heading.evaluate("""h => { const r = document.createRange();
            r.selectNodeContents(h.firstChild); const b = r.getBoundingClientRect();
            return (b.left + b.right) / 2; }""")
        assert abs(mid_text - (hbox["x"] + hbox["width"] / 2)) < 2  # text still centred


def test_an_open_heading_menu_is_above_the_video_buttons(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    page.click("#aem-edit-toggle")
    heading = page.locator("h2.textheading").first
    heading.locator(".aem-menu-btn").click()
    item = heading.get_by_role("button", name="Manage categories")
    box = item.bounding_box()
    top = page.evaluate("([x, y]) => document.elementFromPoint(x, y).closest('button').textContent",
                        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
    assert top.endswith("Manage categories")


# ---- tag-team moves: who does them; rename-category confirmation; team search ----

def _make_trio(app):
    """Aaron joins Private Party, so the team has three members."""
    site, version = app.store.load_site()
    site.team("t_pp").member_ids.append("w_aaron")
    app.store.save_site(site, version)


def test_team_move_upload_lets_you_untick_members(admin):
    page, base, app = admin
    _make_trio(app)
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    page.click("text=Add move")
    d = dialog(page)
    d.get_by_label("Category").select_option(label="Tag Team Moves (tag team)")
    boxes = d.locator(".aem-performers input[type=checkbox]")
    expect(boxes).to_have_count(3)
    for i in range(3):
        expect(boxes.nth(i)).to_be_checked()  # everyone by default
    d.locator(".aem-performers label", has_text="Aaron Solo").locator("input").uncheck()
    d.locator("input[type=file]").set_input_files(
        files=[{"name": "Assisted Senton.mp4", "mimeType": "video/mp4", "buffer": mp4()}])
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-added")).to_contain_text("Added 'Assisted Senton'")
    site, _ = app.store.load_site()
    move = next(m for m in site.team("t_pp").moves if m.name == "Assisted Senton")
    assert sorted(move.performer_ids) == ["w_isiah", "w_marq"]


def _add_file(d, name):
    d.locator("input[type=file]").set_input_files(
        files=[{"name": name, "mimeType": "video/mp4", "buffer": mp4()}])
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-added")).to_contain_text("Added")


def test_next_add_move_window_keeps_type_category_and_team(admin):
    page, base, app = admin
    from aem import ops
    site, version = app.store.load_site()  # Isiah in a 2nd team, so the choice matters
    ops.add_team(site, "Zeta Squad", ["w_isiah", "w_aaron"], team_id="t_zeta")
    app.store.save_site(site, version)
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    page.click("text=Add move")
    d = dialog(page)
    d.get_by_label("V1: name is already in the video").check()
    d.get_by_label("Category").select_option(label="Tag Team Moves (tag team)")
    team = d.get_by_label("Team", exact=True)
    trio = "Zeta Squad"
    team.select_option(label=trio)
    _add_file(d, "Triple Dropkick.mp4")
    expect(d.get_by_label("V1: name is already in the video")).to_be_checked()
    expect(d.get_by_label("Category").locator("option:checked")).to_have_text("Tag Team Moves (tag team)")
    expect(team.locator("option:checked")).to_have_text(trio)

    # back to a solo category: the next window offers that, with no team box
    d.get_by_label("Category").select_option(index=0)
    solo = d.get_by_label("Category").locator("option:checked").inner_text()
    _add_file(d, "Spear.mp4")
    expect(d.get_by_label("Category").locator("option:checked")).to_have_text(solo)
    expect(d.get_by_label("Team", exact=True)).to_have_count(0)


def test_a_team_made_while_adding_is_chosen_for_the_next_move(admin):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("text=Add move")
    d = dialog(page)
    d.get_by_label("Category").select_option(label="Tag Team Moves (tag team)")
    d.get_by_label("Team", exact=True).select_option(label="New team…")
    d.locator(".aem-picker label", has_text="Willow Nightingale").locator("input").check()
    expect(d.get_by_label("Team name")).to_have_value("Aaron Solo & Willow Nightingale")
    _add_file(d, "Double Suplex.mp4")
    expect(d.get_by_label("Team", exact=True).locator("option:checked")).to_have_text(
        "Aaron Solo & Willow Nightingale")
    site, _ = app.store.load_site()
    assert [t.name for t in site.teams if "w_aaron" in t.member_ids] == ["Aaron Solo & Willow Nightingale"]


def test_new_team_name_follows_the_ticked_members_until_typed_in(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("text=Add move")
    d = dialog(page)
    d.get_by_label("Category").select_option(label="Tag Team Moves (tag team)")
    d.get_by_label("Team", exact=True).select_option(label="New team…")
    name = d.get_by_label("Team name")
    tick = lambda who: d.locator(".aem-picker label", has_text=who).locator("input")
    expect(name).to_have_value("")  # just Aaron: no name yet
    tick("Isiah Kassidy").check()
    expect(name).to_have_value("Aaron Solo & Isiah Kassidy")
    tick("Marq Quen").check()
    expect(name).to_have_value("Aaron Solo & Isiah Kassidy & Marq Quen")
    tick("Isiah Kassidy").uncheck()
    expect(name).to_have_value("Aaron Solo & Marq Quen")
    name.fill("The Outcasts")  # typed in: no longer follows the ticks
    tick("Isiah Kassidy").check()
    expect(name).to_have_value("The Outcasts")
    name.fill("")  # cleared on purpose: stays empty
    tick("Isiah Kassidy").uncheck()
    expect(name).to_have_value("")


def test_new_team_window_prefills_the_name_but_editing_a_team_does_not(admin):
    page, base, _ = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("text=More ▾")
    page.click(".aem-menu >> text=Tag teams")
    dialog(page).get_by_role("button", name="New team").click()
    d = dialog(page)
    d.locator(".aem-picker label", has_text="Marq Quen").locator("input").check()
    expect(d.get_by_label("Team name")).to_have_value("Aaron Solo & Marq Quen")
    d.get_by_role("button", name="Cancel").click()

    page.click("text=More ▾")
    page.click(".aem-menu >> text=Tag teams")
    d = dialog(page)
    d.locator("li", has_text="Private Party").get_by_role("button", name="Edit").click()
    d = dialog(page)
    d.locator(".aem-picker label", has_text="Aaron Solo").locator("input").check()
    expect(d.get_by_label("Team name")).to_have_value("Private Party")


def test_unticking_everyone_is_explained(admin):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    page.click("text=Add move")
    d = dialog(page)
    d.get_by_label("Category").select_option(label="Tag Team Moves (tag team)")
    for box in d.locator(".aem-performers input").all():
        box.uncheck()
    d.locator("input[type=file]").set_input_files(
        files=[{"name": "X.mp4", "mimeType": "video/mp4", "buffer": mp4()}])
    d.get_by_role("button", name="Add move").click()
    expect(d.locator(".aem-error")).to_contain_text("at least one member")


def _open_move_menu(page, name):
    page.click("#aem-edit-toggle")
    video = page.locator(".video", has=page.locator(f'video[aria-label="{name}"]'))
    video.locator(".aem-menu-btn").click()
    video.locator(".aem-menu >> text=Remove…").click()


@pytest.mark.parametrize("choice", ["only", "all"])
def test_removing_a_team_move_offers_this_wrestler_or_everyone(admin, choice):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Isiah%20Kassidy/")
    _open_move_menu(page, "Silly String")
    d = dialog(page)
    expect(d).to_contain_text("also on Marq Quen's pages")
    name = ("Remove for only Isiah Kassidy" if choice == "only"
            else "Remove for all members of the tag team")
    d.get_by_role("button", name=name).click()
    expect(page.locator('video[aria-label="Silly String"]')).to_have_count(0, timeout=10000)
    site, _ = app.store.load_site()
    moves = site.team("t_pp").moves
    if choice == "only":
        assert moves[0].performer_ids == ["w_marq"]
    else:
        assert moves == []


def test_rename_category_asks_are_you_sure_first(admin):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/men/Aaron%20Solo/")
    page.click("#aem-edit-toggle")
    heading = page.locator("h2.textheading", has_text="Finishers")
    heading.locator(".aem-menu-btn").click()
    heading.get_by_role("button", name="Rename category").click()
    d = dialog(page)
    d.get_by_label("Name").fill("Finishing Moves")
    d.get_by_role("button", name="Rename", exact=True).click()
    expect(d.locator(".aem-confirm")).to_contain_text("for ALL wrestlers")
    site, _ = app.store.load_site()
    assert any(c.name == "Finishers" for c in site.categories)  # nothing renamed yet
    d.get_by_role("button", name="No, go back").click()
    expect(d.locator(".aem-confirm")).to_have_count(0)
    d.get_by_role("button", name="Rename", exact=True).click()
    d.get_by_role("button", name="Yes, rename for all wrestlers").click()
    expect(d).to_be_hidden(timeout=10000)
    site, _ = app.store.load_site()
    assert any(c.name == "Finishing Moves" for c in site.categories)


def test_home_search_matches_tag_team(server, page):
    base, _ = server
    page.goto(base + "/")
    page.fill("#searchInput", "private")
    expect(page.locator(".pfp:visible .nameplate")).to_have_text(["Isiah Kassidy", "Marq Quen"])


def test_wrestler_page_search_matches_tag_team(server, page):
    base, _ = server
    page.goto(base + "/men/Isiah%20Kassidy/")
    page.fill("#searchInput", "private party")
    expect(page.locator(".video:visible video")).to_have_attribute("aria-label", "Silly String")
    expect(page.locator(".moveset", has_text="Finishers")).to_be_hidden()


@pytest.mark.parametrize("width", [390, 1280])
def test_an_open_wrestler_menu_is_above_the_next_tile(server, browser, width):
    """On phones the menu of a wrestler opens over the tile below it; a
    focused tile is its own layer, so that tile used to cover the menu."""
    base, _ = server
    ctx = browser.new_context(viewport={"width": width, "height": 900})
    page = ctx.new_page()
    page.goto(f"{base}/{ADMIN_PREFIX}/")
    expect(page.locator(".aem-toolbar")).to_contain_text("local@dev")
    page.click("#aem-edit-toggle")
    tile = page.locator(".pfp", has_text="AARON SOLO")
    tile.locator(".aem-menu-btn").click()
    items = tile.locator(".aem-menu button")
    expect(items.first).to_be_visible()
    for i in range(items.count()):
        item = items.nth(i)
        box = item.bounding_box()
        top = page.evaluate("""([x, y]) => { const el = document.elementFromPoint(x, y);
            const b = el && el.closest('button'); return b ? b.textContent : (el ? el.tagName : null); }""",
                            [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
        assert top == item.text_content(), (width, item.text_content(), top)
    ctx.close()


# ---- Moves page (public search over every wrestler's moves) -------------------

def _moves(page, base, query=""):
    page.goto(f"{base}/moves/" + (f"?q={query}" if query else ""))
    return page.locator("#moveSearch")


def _cards(page):
    return page.locator(".movesearch-results .video")


def _add_moves(app, moves):
    """moves: (wrestler id, category id, name) ... added to the site, pages rebuilt."""
    site, version = app.store.load_site()
    for n, (wid, cat, name) in enumerate(moves):
        ops.add_move(site, ops.Owner("wrestler", wid), cat, 1, f"media/{5000 + n:064x}.mp4", name)
    app.store.save_site(site, version)
    app.full_rebuild()


def test_home_and_alumni_link_to_the_moves_page(server, page):
    base, _ = server
    for path in ["/", "/alumni.html"]:
        page.goto(base + path)
        page.get_by_role("link", name="Moves", exact=True).click()
        page.wait_for_url("**/moves/")
    expect(page.locator("#searchInput")).to_have_count(0)  # its own search box instead


def test_moves_search_needs_three_letters_then_shows_videos_with_credits(server, page):
    base, _ = server
    box = _moves(page, base)
    status = page.locator(".movesearch-status")
    box.fill("co")
    expect(status).to_have_text("Type at least 3 letters of a move's name.")
    expect(_cards(page)).to_have_count(0)
    box.fill("cork")
    expect(status).to_have_text("1 move from 1 wrestler match “cork”.")
    card = _cards(page)
    expect(card).to_have_count(1)
    expect(card.locator("video")).to_have_attribute("aria-label", "Corkscrew Kick")
    expect(page.locator(".movesearch-results")).not_to_contain_text("Corkscrew")  # name is in the video
    expect(page).to_have_url(re.compile(r"/moves/\?q=cork$"))  # shareable
    page.locator(".movesearch-who").get_by_role("link", name="Aaron Solo").click()
    page.wait_for_url("**/men/Aaron%20Solo/")


def test_moves_search_matches_the_start_of_words_ignoring_spaces(server, page):
    base, _ = server
    box = _moves(page, base)
    status = page.locator(".movesearch-status")
    for typed in ["doctor bomb", "BOMB", "Tope", "sillystring", "silly str"]:
        box.fill(typed)
        expect(status).to_contain_text("1 move from 1 ")  # wrestler, or team
    for typed in ["omb", "tring", "corkscrew bomb"]:
        box.fill(typed)
        expect(status).to_have_text(f"No moves match “{typed}”.")


def test_moves_search_headings_for_teams_and_alumni(server, page):
    base, _ = server
    box = _moves(page, base)
    box.fill("silly")
    head = page.locator(".movesearch-who")
    expect(head.locator(".movesearch-team")).to_have_text("Private Party")
    expect(head.locator(".movesearch-members")).to_have_text("Isiah Kassidy & Marq Quen")
    expect(head.get_by_role("link")).to_have_text(["Isiah Kassidy", "Marq Quen"])
    expect(_cards(page).locator(".move-label")).to_have_count(0)  # V1: the name is in the video
    box.fill("doctor")
    expect(head).to_have_text("Willow Nightingale")  # no "(alumni)": not needed here
    expect(_cards(page).locator(".move-label")).to_have_text("Doctor Bomb #2 'Topé'")  # V2 overlay


def test_a_team_named_after_its_members_shows_just_the_names(server, page):
    base, app = server
    site, version = app.store.load_site()
    tid = ops.add_team(site, "Aaron Solo & Marq Quen", ["w_aaron", "w_marq"]).result["teamId"]
    tag = next(c.id for c in site.categories if c.kind == "team")
    ops.add_move(site, ops.Owner("team", tid), tag, 1, f"media/{7777:064x}.mp4", "Double Stomp")
    app.store.save_site(site, version)
    app.full_rebuild()
    _moves(page, base).fill("double stomp")
    head = page.locator(".movesearch-who")
    expect(head.locator(".credit-name")).to_have_text(["Aaron Solo", "Marq Quen"])
    expect(head.locator(".movesearch-team")).to_have_count(0)  # not "Aaron Solo & Marq Quen" twice
    expect(page.locator(".movesearch-status")).to_have_text("1 move from 2 wrestlers and 1 tag team match \u201cdouble stomp\u201d.")


def test_moves_search_groups_by_wrestler_a_to_z(server, page):
    base, app = server
    site, _ = app.store.load_site()
    cat = site.categories[0].id
    _add_moves(app, [("w_marq", cat, "Brainbuster"), ("w_aaron", cat, "Avalanche Brainbuster"),
                     ("w_marq", cat, "Sitout Brainbuster"), ("w_isiah", cat, "Brain Buster")])
    box = _moves(page, base)
    box.fill("brainbust")
    expect(page.locator(".movesearch-status")).to_have_text("4 moves from 3 wrestlers match “brainbust”.")
    groups = page.locator(".movesearch-group")
    expect(groups.locator(".movesearch-who .credit-name")).to_have_text(["Aaron Solo", "Isiah Kassidy", "Marq Quen"])
    expect(groups.nth(2).locator("video").nth(0)).to_have_attribute("aria-label", "Brainbuster")  # exact first
    expect(groups.nth(2).locator("video").nth(1)).to_have_attribute("aria-label", "Sitout Brainbuster")


def test_moves_search_shows_variants_and_super_finishers_only_when_a_wrestler_has_nothing_else(server, page):
    base, app = server
    site, _ = app.store.load_site()
    ids = {c.name: c.id for c in site.categories}
    _add_moves(app, [("w_aaron", ids["Finishers"], "One Winged Angel"),
                     ("w_aaron", ids["Variants"], "Avalanche One Winged Angel"),
                     ("w_aaron", ids["Super Finishers"], "One Winged Angel off the stage"),
                     ("w_marq", ids["Variants"], "One Winged Angel (to the floor)")])
    _moves(page, base).fill("one winged")
    groups = page.locator(".movesearch-group")
    expect(groups.locator(".movesearch-who .credit-name")).to_have_text(["Aaron Solo", "Marq Quen"])
    expect(groups.nth(0).locator("video")).to_have_count(1)  # his variant and super finisher are left out
    expect(groups.nth(0).locator("video")).to_have_attribute("aria-label", "One Winged Angel")
    expect(groups.nth(1).locator("video")).to_have_attribute("aria-label", "One Winged Angel (to the floor)")


def test_moves_search_from_the_address_and_videos_load_only_when_shown(server, page):
    base, _ = server
    _moves(page, base, "corkscrew")
    expect(page.locator("#moveSearch")).to_have_value("corkscrew")
    video = _cards(page).locator("video")
    expect(video).to_have_count(1)
    expect(video.locator("source")).to_have_attribute("src", re.compile(r"/media/0+2\.mp4$"))


def test_moves_search_shows_24_at_a_time(server, page):
    base, app = server
    site, version = app.store.load_site()
    cat = site.categories[0].id
    for i in range(30):
        ops.add_move(site, ops.Owner("wrestler", "w_marq"), cat, 1,
                     f"media/{1000 + i:064x}.mp4", f"Lariat {i:02d}")
    app.store.save_site(site, version)
    app.full_rebuild()
    box = _moves(page, base)
    box.fill("lariat")
    expect(page.locator(".movesearch-status")).to_have_text("30 moves from 1 wrestler match “lariat”.")
    expect(_cards(page)).to_have_count(24)
    more = page.get_by_role("button", name="Show more (6 left)")
    more.click()
    expect(_cards(page)).to_have_count(30)
    expect(more).to_be_hidden()
    # only the videos on screen have started downloading
    loaded = page.locator(".movesearch-results video[data-loaded='1']").count()
    assert 0 < loaded < 30


def _brainbusters(app):
    site, _ = app.store.load_site()
    cat = site.categories[0].id
    _add_moves(app, [("w_marq", cat, "Brainbuster"), ("w_aaron", cat, "Avalanche Brainbuster"),
                     ("w_aaron", cat, "Brainbuster"), ("w_isiah", cat, "Brain Buster")])


def _who(page):
    return page.locator(".movesearch-who .credit-name")


def test_moves_search_can_leave_out_words_and_exact_names(server, page):
    base, app = server
    _brainbusters(app)
    box = _moves(page, base)
    box.fill('brainbuster -avalanche')
    expect(_cards(page)).to_have_count(3)
    box.fill('brainbuster -"Isiah Kassidy"')
    expect(_who(page)).to_have_text(["Aaron Solo", "Marq Quen"])
    box.fill('brainbuster -"brainbuster"')  # exact move name only (spaces ignored: "Brain Buster" too)
    expect(_cards(page)).to_have_count(1)
    expect(_cards(page).locator("video")).to_have_attribute("aria-label", "Avalanche Brainbuster")
    expect(page.locator(".movesearch-status")).to_have_text(
        "1 move from 1 wrestler match \u201cbrainbuster\u201d.")
    box.fill("-brainbuster")  # nothing to look for, only something to leave out
    expect(page.locator(".movesearch-status")).to_have_text("Type at least 3 letters of a move's name.")


def test_x_buttons_hide_a_wrestler_or_a_move_and_chips_bring_them_back(server, page):
    base, app = server
    _brainbusters(app)
    box = _moves(page, base)
    box.fill("brainbust")
    expect(_who(page)).to_have_text(["Aaron Solo", "Isiah Kassidy", "Marq Quen"])
    page.get_by_role("button", name="Hide Isiah Kassidy", exact=True).click()
    expect(box).to_have_value('brainbust -"Isiah Kassidy"')
    expect(_who(page)).to_have_text(["Aaron Solo", "Marq Quen"])
    expect(page.locator(".movesearch-status")).to_be_focused()  # announces the new count
    # The × on a video hides just that wrestler's move: Marq's Brainbuster stays.
    page.get_by_role("button", name="Hide Aaron Solo\u2019s \u201cBrainbuster\u201d").click()
    expect(box).to_have_value('brainbust -"Isiah Kassidy" -"Aaron Solo: Brainbuster"')
    expect(_cards(page)).to_have_count(2)
    expect(page.locator(".movesearch-group").nth(0).locator("video")).to_have_attribute(
        "aria-label", "Avalanche Brainbuster")
    expect(page.locator(".movesearch-group").nth(1).locator("video")).to_have_attribute(
        "aria-label", "Brainbuster")  # Marq's
    expect(page).to_have_url(re.compile(r"q=brainbust"))
    chips = page.locator(".movesearch-chip")
    expect(chips).to_have_text(["Isiah Kassidy \u00d7", "Aaron Solo: Brainbuster \u00d7"])
    page.get_by_role("button", name="Show Isiah Kassidy again").click()
    expect(box).to_have_value('brainbust -"Aaron Solo: Brainbuster"')
    expect(_who(page)).to_have_text(["Aaron Solo", "Isiah Kassidy", "Marq Quen"])
    page.get_by_role("button", name="Clear filters").click()
    expect(box).to_have_value("brainbust")
    expect(_cards(page)).to_have_count(4)
    expect(page.locator(".movesearch-filters")).to_be_hidden()


def test_small_groups_sit_side_by_side_on_a_computer(server, page):
    base, app = server
    _brainbusters(app)
    page.set_viewport_size({"width": 1600, "height": 900})
    _moves(page, base).fill("brainbust")
    groups = page.locator(".movesearch-group")
    expect(groups).to_have_count(3)
    tops = [groups.nth(i).bounding_box()["y"] for i in range(3)]
    assert tops[0] == tops[1]  # Aaron (2 videos) and Isiah (1) share a row
    page.set_viewport_size({"width": 390, "height": 800})
    tops = [groups.nth(i).bounding_box()["y"] for i in range(3)]
    assert tops[0] < tops[1] < tops[2]  # stacked on a phone
    for i in range(_cards(page).count()):  # and no video is wider than the screen
        card = _cards(page).nth(i)
        box = card.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390
        video = card.locator("video").bounding_box()
        assert abs(video["height"] - video["width"]) < 1  # square: no bands above and below
        x = card.locator(".movesearch-x").bounding_box()
        assert video["y"] <= x["y"] <= video["y"] + 12  # the × sits on the picture


def test_suggestions_are_edited_in_the_editor_and_fill_the_search(admin):
    page, base, app = admin
    page.goto(f"{base}/{ADMIN_PREFIX}/moves/")
    edit = page.get_by_role("button", name="Edit suggestions")
    expect(edit).to_be_hidden()  # only in Edit Mode, like every Edit button
    page.click("#aem-edit-toggle")
    edit.click()
    d = dialog(page)
    d.get_by_label("New suggestion").fill("Silly String")
    d.get_by_role("button", name="Add", exact=True).click()
    d.get_by_label("New suggestion").fill("Corkscrew")
    d.get_by_label("New suggestion").press("Enter")
    d.locator("li", has_text="Corkscrew").locator("button[title='Move up']").click()
    d.get_by_role("button", name="Save").click()
    expect(page.locator(".aem-toast")).to_contain_text("Corkscrew, Silly String")
    site, _ = app.store.load_site()
    assert site.move_suggestions == ["Corkscrew", "Silly String"]

    page.goto(f"{base}/moves/")
    chips = page.locator(".suggestion")
    expect(chips).to_have_text(["Corkscrew", "Silly String"])
    chips.nth(1).click()
    expect(page.locator("#moveSearch")).to_have_value("Silly String")
    expect(_cards(page)).to_have_count(1)
    expect(page.locator(".movesearch-suggestions")).to_be_hidden()  # a search is showing
    page.locator("#moveSearch").fill("")
    expect(page.locator(".movesearch-suggestions")).to_be_visible()  # back for the next one


def test_videos_line_up_beside_a_two_line_team_heading(server, page):
    base, app = server
    site, version = app.store.load_site()
    cat = site.categories[0].id
    team_cat = next(c.id for c in site.categories if c.kind == "team")
    ops.add_move(site, ops.Owner("wrestler", "w_aaron"), cat, 1, f"media/{7000:064x}.mp4", "Brainbuster")
    ops.add_move(site, ops.Owner("team", "t_pp"), team_cat, 1, f"media/{7001:064x}.mp4", "Brainbuster Assist")
    app.store.save_site(site, version)
    app.full_rebuild()
    page.set_viewport_size({"width": 1600, "height": 900})
    _moves(page, base).fill("brainbuster")
    expect(_cards(page)).to_have_count(2)
    expect(page.locator(".movesearch-members")).to_be_visible()  # Private Party, then its members
    tops = [_cards(page).nth(i).bounding_box()["y"] for i in range(2)]
    assert abs(tops[0] - tops[1]) < 1  # side by side, and level


def test_counts_wrestlers_once_each_and_tag_teams_separately(server, page):
    base, app = server
    site, version = app.store.load_site()
    cat = site.categories[0].id
    team_cat = next(c.id for c in site.categories if c.kind == "team")
    ops.add_move(site, ops.Owner("wrestler", "w_marq"), cat, 1, f"media/{7100:064x}.mp4", "Canadian Destroyer")
    ops.add_move(site, ops.Owner("team", "t_pp"), team_cat, 1, f"media/{7101:064x}.mp4", "Double Canadian Destroyer")
    app.store.save_site(site, version)
    app.full_rebuild()
    _moves(page, base).fill("canadian destroyer")
    # Marq solo + Private Party (Isiah & Marq): 2 moves, 2 wrestlers (Marq once), 1 tag team.
    expect(page.locator(".movesearch-status")).to_have_text(
        "2 moves from 2 wrestlers and 1 tag team match \u201ccanadian destroyer\u201d.")


def test_exact_matches_whole_move_names_by_quotes_or_the_switch(server, page):
    base, app = server
    _brainbusters(app)
    box = _moves(page, base)
    exact = page.get_by_role("button", name="Exact")
    box.fill('brainbuster -"Isiah Kassidy"')
    expect(_cards(page)).to_have_count(3)
    expect(exact).to_have_attribute("aria-pressed", "false")
    exact.click()  # quotes the search, keeps what's hidden
    expect(box).to_have_value('"brainbuster" -"Isiah Kassidy"')
    expect(exact).to_have_attribute("aria-pressed", "true")
    expect(_cards(page)).to_have_count(2)  # Aaron's and Marq's Brainbuster, not "Avalanche Brainbuster"
    expect(page.locator(".movesearch-status")).to_have_text(
        "2 moves from 2 wrestlers match \u201cbrainbuster\u201d exactly.")
    exact.click()
    expect(box).to_have_value('brainbuster -"Isiah Kassidy"')
    expect(_cards(page)).to_have_count(3)
    box.fill('"brain buster"')  # typed quotes work too, and turn the switch on
    expect(exact).to_have_attribute("aria-pressed", "true")
    expect(_cards(page)).to_have_count(3)  # spaces don't matter: Brainbuster and Brain Buster


def _search_roster(page, url, term):
    page.goto(url)
    page.fill("#searchInput", term)
    return page.locator(".othermatch")


def test_no_match_here_offers_wrestlers_from_the_other_page(server, page):
    base, _ = server
    other = _search_roster(page, base + "/", "willow")  # alumni, searched on Main
    expect(page.locator(".nomatch")).to_be_visible()
    chip = other.locator(".othermatch-chip")
    expect(chip).to_have_text("Willow Nightingalein Alumni \u2192")
    chip.click()
    page.wait_for_url("**/women/Willow%20Nightingale/")
    other = _search_roster(page, base + "/alumni.html", "aaron")  # and the other way
    expect(other.locator(".othermatch-chip")).to_have_text("Aaron Soloin Main \u2192")
    page.fill("#searchInput", "nobody at all")
    expect(other).to_be_hidden()
    page.fill("#searchInput", "willow")  # matches here: nothing offered
    expect(other).to_be_hidden()


def test_did_you_mean_shows_three_then_a_link_to_the_rest(server, page):
    base, app = server
    site, version = app.store.load_site()
    for name in ["Hardy One", "Hardy Two", "Hardy Three", "Hardy Four", "Hardy Five"]:
        ops.add_wrestler(site, name, "men", "alumni")
    app.store.save_site(site, version)
    app.full_rebuild()
    other = _search_roster(page, base + "/", "hardy")
    expect(other.locator(".othermatch-chip")).to_have_count(3)
    more = other.locator(".othermatch-more")
    expect(more).to_have_text("+2 more in Alumni \u2192")
    more.click()
    page.wait_for_url("**/alumni.html?q=hardy")
    expect(page.locator("#searchInput")).to_have_value("hardy")
    expect(page.locator(".pfp:visible")).to_have_count(5)
