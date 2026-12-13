"""Rendering: valid, deterministic HTML that matches the golden snapshots.

Golden files live in tests/golden/. After an intentional template change,
regenerate them with:  UPDATE_GOLDEN=1 pytest tests/test_render.py
and review the diff in git before committing.
"""

import json
import os
from html.parser import HTMLParser
from pathlib import Path

import pytest

from aem import ops
from aem.render import (RenderConfig, expected_page_keys, page_keys_for_paths,
                        render_pages, render_roster_page, render_wrestler_page)

GOLDEN = Path(__file__).parent / "golden"
CFG = RenderConfig(site_url="https://example.test", admin_prefix="_secret123",
                   admin_settings={"apiBase": "/api"})
VOID = {"meta", "link", "img", "br", "hr", "input", "source"}


class BalanceChecker(HTMLParser):
    """Fails on unclosed or stray tags, the V1 bug of extra </div>s."""

    def __init__(self):
        super().__init__()
        self.stack, self.errors = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.stack.append(tag)
        if len(attrs) != len({a for a, _ in attrs}):
            self.errors.append(f"duplicate attribute on <{tag}>")
        for name, value in attrs:
            if name == "id" and value and " " in value:
                self.errors.append(f"id with a space: {value!r}")

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}> (open: {self.stack[-3:]})")
        else:
            self.stack.pop()


def assert_balanced(html: str):
    checker = BalanceChecker()
    checker.feed(html)
    assert checker.errors == []
    assert checker.stack == [], f"unclosed tags: {checker.stack}"


def pages_by_key(site, ids=None):
    return {p.key: p for p in render_pages(site, CFG, ids)}


# ---- page set --------------------------------------------------------------------

def test_full_render_produces_public_and_admin_copies(site):
    keys = set(pages_by_key(site))
    for prefix in ("", "_secret123/"):
        assert f"{prefix}index.html" in keys
        assert f"{prefix}alumni.html" in keys
        assert f"{prefix}men/Aaron Solo/index.html" in keys
        assert f"{prefix}women/Willow Nightingale/index.html" in keys
    assert {"sitemap.xml", "robots.txt"} <= keys
    assert "_secret123/sitemap.xml" not in keys


def test_partial_render_only_named_wrestlers(site):
    keys = set(pages_by_key(site, {"w_aaron"}))
    assert "men/Aaron Solo/index.html" in keys
    assert "men/Marq Quen/index.html" not in keys
    assert "index.html" in keys  # shared pages always re-render


def test_every_page_is_balanced_html(site):
    ops.rename_wrestler(site, "w_aaron", "Aaron Renamed")  # adds a redirect page
    for page in render_pages(site, CFG):
        if page.key.endswith(".html"):
            assert_balanced(page.body.decode())


def test_render_is_deterministic(site):
    a = [(p.key, p.body) for p in render_pages(site, CFG)]
    b = [(p.key, p.body) for p in render_pages(site, CFG)]
    assert a == b


def test_cache_headers(site):
    pages = pages_by_key(site)
    assert pages["index.html"].cache_control == "public, max-age=60"
    assert pages["_secret123/index.html"].cache_control == "no-store"
    assert pages["index.html"].content_type.startswith("text/html")


# ---- public vs admin --------------------------------------------------------------

def test_public_pages_have_analytics_and_no_admin_traces(site):
    html = pages_by_key(site)["men/Aaron Solo/index.html"].body.decode()
    assert "G-45DZXZZWFM" in html
    assert "data-move-id" not in html and "admin.js" not in html and "_secret123" not in html
    assert '<link rel="canonical" href="https://example.test/men/Aaron%20Solo/"' in html


def test_admin_pages_are_hidden_and_editable(site):
    html = pages_by_key(site)["_secret123/men/Aaron Solo/index.html"].body.decode()
    assert "googletagmanager" not in html
    assert '<meta name="robots" content="noindex, nofollow" />' in html
    assert 'data-move-id="m_a1"' in html and 'data-owner-kind="wrestler"' in html
    assert '<script src="/_secret123/admin/admin.js"></script>' in html
    assert '<a href="/_secret123/">' in html  # admin links stay inside admin


def test_robots_and_sitemap_never_mention_admin(site):
    pages = pages_by_key(site)
    for key in ("robots.txt", "sitemap.xml"):
        assert b"_secret123" not in pages[key].body
    sitemap = pages["sitemap.xml"].body.decode()
    assert "<loc>https://example.test/men/Aaron%20Solo/</loc>" in sitemap


# ---- content rules ------------------------------------------------------------------

def test_special_characters_are_escaped(site):
    html = render_wrestler_page(site, site.wrestler("w_isiah"), CFG)
    assert "Gin &amp; Juice" in html
    willow = render_wrestler_page(site, site.wrestler("w_willow"), CFG)
    assert "Doctor Bomb #2 &#39;Topé&#39;" in willow


def test_empty_categories_are_hidden(site):
    html = render_wrestler_page(site, site.wrestler("w_aaron"), CFG)
    assert 'href="#finishers"' in html and 'href="#signature-moves"' in html
    assert "Submissions" not in html and "Tag Team Moves" not in html


def test_team_moves_show_on_every_member_page(site):
    for wid in ("w_isiah", "w_marq"):
        html = render_wrestler_page(site, site.wrestler(wid), CFG)
        assert '<h3 class="teamheading">Private Party</h3>' in html
        assert 'aria-label="Silly String"' in html
    assert "Silly String" not in render_wrestler_page(site, site.wrestler("w_aaron"), CFG)


def test_v2_moves_get_a_text_overlay_v1_do_not(site):
    willow = render_wrestler_page(site, site.wrestler("w_willow"), CFG)
    assert '<div class="move-label" aria-hidden="true"><span class="move-main">Doctor Bomb #2 &#39;Topé&#39;</span></div>' in willow
    assert 'class="video v2"' in willow
    aaron = render_wrestler_page(site, site.wrestler("w_aaron"), CFG)
    assert "move-label" not in aaron


def test_videos_lazy_load(site):
    html = render_wrestler_page(site, site.wrestler("w_aaron"), CFG)
    assert 'preload="none"' in html and "data-src=" in html and " src=\"/media" not in html


def test_roster_pages_sorted_and_split_by_status(site):
    ops.add_wrestler(site, "abel", "men")
    ops.add_wrestler(site, "Ángel", "men")
    home = render_roster_page(site, CFG, "active")
    plate = '<div class="nameplate">{}</div>'.format
    assert home.index(plate("Aaron Solo")) < home.index(plate("abel")) < home.index(plate("Ángel"))
    assert "abel" in home and "ABEL" not in home  # capitals exactly as typed
    assert plate("Willow Nightingale") not in home
    alumni = render_roster_page(site, CFG, "alumni")
    assert plate("Willow Nightingale") in alumni and plate("Aaron Solo") not in alumni
    assert 'alt="Willow Nightingale (Willow)"' in alumni  # alias is searchable


def test_placeholder_when_no_picture(site):
    home = render_roster_page(site, CFG, "active")
    assert 'src="/placeholder.jpg"' in home  # Isiah has no picture
    assert 'src="/media/aa.jpg"' in home


# ---- redirects and deletions ------------------------------------------------------

def test_redirect_pages_point_at_new_address(site):
    ops.rename_wrestler(site, "w_aaron", "Aaron Renamed")
    pages = pages_by_key(site)
    old = pages["men/Aaron Solo/index.html"].body.decode()
    assert 'url=/men/Aaron%20Renamed/' in old
    admin_old = pages["_secret123/men/Aaron Solo/index.html"].body.decode()
    assert 'url=/_secret123/men/Aaron%20Renamed/' in admin_old


def test_not_found_page(site):
    """CloudFront serves 404.html for missing files: absolute links only (it can
    appear at any address), noindex, no canonical, public copy only, not in the sitemap."""
    pages = pages_by_key(site)
    html = pages["404.html"].body.decode()
    assert '<meta name="robots" content="noindex" />' in html and "canonical" not in html
    assert "Kenny can't find your page" in html and 'data-src="/Kenny.mp4"' in html
    assert 'href="/"' in html and 'src="/site.js"' in html
    assert "_secret123/404.html" not in pages
    assert "404" not in pages["sitemap.xml"].body.decode()


def test_pages_have_one_main_region_and_no_inline_scripts(site):
    """Screen readers jump to <main>; the site's CSP blocks inline scripts."""
    import re
    ops.rename_wrestler(site, "w_aaron", "Aaron Renamed")  # adds a redirect page
    for page in render_pages(site, CFG):
        if not page.key.endswith(".html"):
            continue
        html = page.body.decode()
        # Every <script> either loads a file or is the admin settings JSON.
        for tag in re.findall(r"<script\b[^>]*>", html):
            assert "src=" in tag or 'type="application/json"' in tag, (page.key, tag)
        if "http-equiv=\"refresh\"" not in html:  # not a redirect page
            assert html.count("<main>") == 1 and html.count("</main>") == 1, page.key


def test_live_page_wins_over_another_wrestlers_redirect(site):
    site.wrestler("w_marq").redirects.append("men/Aaron Solo")  # corrupt-ish data
    page = pages_by_key(site)["men/Aaron Solo/index.html"].body.decode()
    assert "Moved" not in page


def test_deletion_keys_cover_both_copies():
    assert page_keys_for_paths(["men/X"], CFG) == ["men/X/index.html", "_secret123/men/X/index.html"]


def test_expected_keys_match_full_render(site):
    assert expected_page_keys(site, CFG) == set(pages_by_key(site))


# ---- golden snapshots ---------------------------------------------------------------

@pytest.mark.parametrize("key", [
    "index.html",
    "alumni.html",
    "moves/index.html",
    "men/Isiah Kassidy/index.html",
    "women/Willow Nightingale/index.html",
    "_secret123/men/Isiah Kassidy/index.html",
    "sitemap.xml",
])
def test_golden(site, key):
    body = pages_by_key(site)[key].body.decode()
    golden = GOLDEN / (key.replace("/", "__"))
    if os.environ.get("UPDATE_GOLDEN") or not golden.exists():
        golden.parent.mkdir(exist_ok=True)
        golden.write_text(body, encoding="utf-8", newline="\n")
    assert body == golden.read_text(encoding="utf-8")


def test_admin_settings_json_is_parseable_and_cannot_break_out(site):
    import json as _json
    import re
    cfg = RenderConfig(admin_prefix="_secret123", admin_settings={"x": "</script><b>"})
    html = render_wrestler_page(site, site.wrestler("w_aaron"), cfg, admin=True)
    raw = re.search(r'<script id="aem-admin-settings" type="application/json">(.*?)</script>', html).group(1)
    assert _json.loads(raw) == {"x": "</script><b>", "root": "/_secret123/"}
    assert "</script><b>" not in raw


@pytest.mark.parametrize("name, expected", [
    ("Spear", ("Spear", None)),
    ("Apron One Winged Angel (to floor)", ("Apron One Winged Angel", "(to floor)")),
    ("  V-Trigger (to trashcan)  ", ("V-Trigger", "(to trashcan)")),
    ("Spear (2x) to floor", ("Spear (2x) to floor", None)),  # mid-name: inline
    ("(2x)", ("(2x)", None)),  # nothing before the brackets
    ("Bomb (one (two))", ("Bomb", "(one (two))")),  # nested
    ("Bomb (a) (b)", ("Bomb (a)", "(b)")),  # only the last group
    ("Bomb two)", ("Bomb two)", None)),  # unbalanced: as typed
])
def test_split_move_label(name, expected):
    from aem.render import split_move_label
    assert split_move_label(name) == expected


def test_v2_label_markup_with_bracket_line(site, cats):
    from aem.model import Move
    site.wrestlers[0].moves.append(
        Move("m_a3", "Spear (to floor)", cats["Finishers"], 2, "media/" + "f" * 64 + ".mp4"))
    html = render_wrestler_page(site, site.wrestlers[0], RenderConfig())
    assert ('<div class="move-label has-sub" aria-hidden="true"><span class="move-main">Spear</span>'
            '<span class="move-sub">(to floor)</span></div>') in html
    assert 'aria-label="Spear (to floor)"' in html  # screen readers and search get the full name


# ---- tag-team groups: who does each move, order, search ----------------------------

def _team(site, tid, name, members, n, cat):
    from aem.model import Move, Team
    site.teams.append(Team(id=tid, name=name, member_ids=members, moves=[
        Move(f"{tid}_{i}", f"{name} move {i}", cat, 1, f"media/{i:064x}.mp4") for i in range(n)]))


def _team_order(html):
    import re
    return re.findall(r'<h3 class="teamheading"[^>]*>([^<]+)</h3>', html)


def test_team_groups_sorted_by_move_count_then_name(site, cats):
    tag = cats["Tag Team Moves"]
    _team(site, "t_b", "Bravo", ["w_isiah", "w_aaron"], 3, tag)
    _team(site, "t_a", "Alpha", ["w_isiah", "w_willow"], 3, tag)
    # Private Party has 1 move: it comes last; Alpha and Bravo tie, so A before B.
    html = render_wrestler_page(site, site.wrestler("w_isiah"), CFG)
    assert _team_order(html) == ["Alpha", "Bravo", "Private Party"]
    movelist = html.split('<div class="movelist">')[1].split("</details>")[0]
    assert movelist.index("Alpha") < movelist.index("Bravo") < movelist.index("Private Party")


def test_team_move_only_on_pages_of_who_does_it(site):
    site.team("t_pp").member_ids.append("w_aaron")
    site.team("t_pp").moves[0].performer_ids = ["w_isiah", "w_aaron"]
    assert 'aria-label="Silly String"' not in render_wrestler_page(site, site.wrestler("w_marq"), CFG)
    html = render_wrestler_page(site, site.wrestler("w_isiah"), CFG, admin=True)
    assert 'aria-label="Silly String"' in html
    assert 'data-shared-with="Aaron Solo"' in html  # Marq doesn't do it, so isn't listed


def test_roster_tiles_carry_real_team_names_for_search(site):
    from aem.model import Team
    site.teams.append(Team(id="t_pair", name="Aaron Solo & Isiah Kassidy",
                           member_ids=["w_aaron", "w_isiah"]))
    html = render_roster_page(site, CFG, "active")
    # A real team name is searchable; a made-up "A & B" pairing name isn't, so
    # searching "Aaron" doesn't bring up Isiah.
    assert 'class="pfp" data-teams="Private Party"' in html
    assert "Aaron Solo &amp; Isiah Kassidy" not in html


def test_team_videos_carry_the_team_name_for_search(site):
    html = render_wrestler_page(site, site.wrestler("w_isiah"), CFG)
    assert 'class="video" data-team="Private Party"' in html
    solo = html.split('aria-label="Gin &amp; Juice"')[0].rsplit('<div class="video', 1)[1]
    assert "data-team" not in solo


# ---- Moves page ------------------------------------------------------------------

def test_move_index_lists_every_move_with_who_does_it(site):
    from aem.render import move_index
    ops.add_move(site, ops.Owner("team", "t_pp"), next(c.id for c in site.categories if c.kind == "team"),
                 1, "media/" + "f" * 64 + ".mp4", "Isiah Only", performer_ids=["w_isiah"])
    idx = move_index(site)
    people = [p[0] for p in idx["w"]]
    assert people == ["Aaron Solo", "Isiah Kassidy", "Marq Quen", "Willow Nightingale"]
    assert idx["w"][3] == ["Willow Nightingale", "women/Willow Nightingale", True]  # alumni flag
    moves = {m[0]: m for m in idx["m"]}
    assert [m[0] for m in idx["m"]] == sorted(moves, key=str.casefold)  # A-Z
    assert moves["Corkscrew Kick"] == ["Corkscrew Kick", 1, "0" * 63 + "2.mp4", [0], None, 0]
    assert moves["Silly String"][3:] == [[1, 2], "Private Party", 0]  # both members
    assert moves["Isiah Only"][3:] == [[1], "Private Party", 0]  # only who does it
    assert moves["Doctor Bomb #2 'Topé'"][1] == 2
    cats = {c.name: c.id for c in site.categories}
    for name in ["Variants", "Super Finishers", "Finishers"]:
        ops.add_move(site, ops.Owner("wrestler", "w_aaron"), cats[name], 1,
                     "media/" + "e" * 64 + ".mp4", "Test " + name)
    moves = {m[0]: m for m in move_index(site)["m"]}
    # Variants and Super Finishers are marked: shown only when they're all a wrestler has.
    assert [moves["Test " + n][5] for n in ["Variants", "Super Finishers", "Finishers"]] == [1, 1, 0]


def test_moves_page_is_rendered_with_its_index_and_suggestions(site):
    ops.set_move_suggestions(site, ["Brainbuster", "Doctor Bomb #2"])
    pages = pages_by_key(site)
    page = pages["moves/index.html"].body.decode()
    assert 'data-index="/moves/index.json"' in page and 'id="searchInput"' not in page
    assert 'href="?q=Doctor%20Bomb%20%232">Doctor Bomb #2</a>' in page
    assert "_secret123/moves/index.html" in pages  # the editor has its own copy
    assert 'data-root="/_secret123/"' in pages["_secret123/moves/index.html"].body.decode()
    index = pages["moves/index.json"]
    assert index.content_type.startswith("application/json")
    assert json.loads(index.body)["m"]
    assert '<a class="navitem" href="/moves/">Moves</a>' in pages["index.html"].body.decode()
    assert '<a class="navitem" href="/moves/">Moves</a>' in pages["alumni.html"].body.decode()
    assert 'href="/moves/"' not in pages["men/Isiah Kassidy/index.html"].body.decode()  # home + alumni only


def test_scripts_and_styles_link_to_versioned_copies(site):
    plain = pages_by_key(site)["index.html"].body.decode()
    assert 'href="/style.css"' in plain and 'src="/site.js"' in plain  # no versions: plain names
    cfg = RenderConfig(site_url="https://example.test", admin_prefix="_secret123",
                       asset_versions={"style.css": "abc123", "site.js": "def456", "ga.js": "0a1b2c"})
    pages = {p.key: p.body.decode() for p in render_pages(site, cfg)}
    for key in ("index.html", "men/Aaron Solo/index.html", "404.html", "_secret123/index.html"):
        html = pages[key]
        assert 'href="/style.abc123.css"' in html and 'src="/site.def456.js"' in html, key
        assert "/style.css" not in html and "/site.js" not in html, key
    assert 'src="/ga.0a1b2c.js"' in pages["index.html"]


def test_v2_label_with_line_breaks(site, cats):
    from aem.model import Move
    site.wrestlers[0].moves.append(Move("m_a3", "Camel Clutch + Dual Basement Dropkicks (in the ring)",
                                        cats["Finishers"], 2, "media/" + "f" * 64 + ".mp4", line_breaks=[14]))
    html = render_wrestler_page(site, site.wrestlers[0], RenderConfig())
    assert ('<span class="move-main manual">Camel Clutch +\nDual Basement Dropkicks</span>'
            '<span class="move-sub">(in the ring)</span>') in html
    assert 'aria-label="Camel Clutch + Dual Basement Dropkicks (in the ring)"' in html  # one line for search
    admin = render_wrestler_page(site, site.wrestlers[0], CFG, admin=True)
    assert 'data-move-text="Camel Clutch +\nDual Basement Dropkicks (in the ring)"' in admin
