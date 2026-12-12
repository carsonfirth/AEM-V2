"""Render the site's static HTML from the data model.

Two copies of every page are produced:

- **public** pages at the site root (``/``, ``/alumni.html``, ``/moves/``,
  ``/men/<slug>/``).
- **admin** pages under the secret prefix (``/<admin_prefix>/...``). They are
  identical apart from: no Google Analytics, ``noindex``, ``no-store``
  caching, ``data-*`` ids on editable elements, and the admin script.

Links between pages use ``root`` ("/" or "/<prefix>/") so admin pages link to
admin pages. Assets (CSS, media, graphics) always use absolute paths from "/".

The Moves page (``/moves/``) searches every move on the site in the browser,
from one shared file, ``/moves/index.json`` (see :func:`move_index`).

Rendering is deterministic (same data in, same bytes out), which the golden
tests in tests/test_render.py rely on.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup

from .model import Category, Move, Site, Team, Wrestler
from .names import anchor_id, sort_key

TEMPLATE_DIR = Path(__file__).parent / "templates"

# Cache headers. Media keys are content hashes, so they never change.
HTML_CACHE = "public, max-age=60"
ADMIN_CACHE = "no-store"
MEDIA_CACHE = "public, max-age=31536000, immutable"
MOVE_INDEX_KEY = "moves/index.json"  # one copy, used by the public and admin Moves pages
NOT_FOUND_KEY = "404.html"  # served by CloudFront for missing files (see the deploy template)
# The Moves page hides a wrestler's Variants and Super Finishers when they
# have other matching moves. Matched by id, which stays the same if a
# category is renamed.
VARIANTS_CATEGORY_ID = "c_variants"
SUPER_FINISHERS_CATEGORY_ID = "c_super-finishers"
SECONDARY_CATEGORY_IDS = frozenset({VARIANTS_CATEGORY_ID, SUPER_FINISHERS_CATEGORY_ID})


@dataclass
class RenderConfig:
    """Settings that differ between environments (local preview vs AWS)."""

    site_url: str = "https://allelitemoves.com"  # used only in sitemap/robots/canonical
    ga_id: str | None = "G-45DZXZZWFM"
    admin_prefix: str | None = None  # e.g. "_k3x9..."; None = render no admin pages
    admin_settings: dict = field(default_factory=dict)  # API/login config for admin.js
    # Content versions of the site's own scripts and styles ({"style.css": "3fa9c01b2e"}).
    # When set, pages link to "/style.3fa9c01b2e.css" etc., copies the deploy uploads
    # with a one-year cache: browsers keep them until the file really changes (it
    # then gets a new name). Empty = plain names (local previews, tests).
    asset_versions: dict = field(default_factory=dict)


VERSIONED_ASSETS = ("style.css", "site.js", "ga.js")  # see RenderConfig.asset_versions


def versioned_name(name: str, version: str | None) -> str:
    """"style.css" + "abc" -> "style.abc.css" (the name the deploy uploads)."""
    if not version:
        return name
    stem, dot, ext = name.rpartition(".")
    return f"{stem}.{version}.{ext}"


@dataclass
class Page:
    """One rendered file, ready to upload."""

    key: str  # storage key, e.g. "men/Aaron Solo/index.html"
    body: bytes
    content_type: str
    cache_control: str


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        undefined=StrictUndefined,  # a typo in a template fails loudly in tests
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["urlpath"] = lambda p: quote(p, safe="/")
    return env


_ENV = _env()


# --------------------------------------------------------------------------
# View helpers: turn model objects into what the templates need
# --------------------------------------------------------------------------

def page_key(path: str) -> str:
    """Storage key of a wrestler (or redirect) folder: "men/X" -> "men/X/index.html"."""
    return f"{path}/index.html"


def _media_url(key: str | None) -> str:
    return "/" + quote(key, safe="/") if key else "/placeholder.jpg"


def split_move_label(name: str) -> tuple[str, str | None]:
    """Split a V2 move name into its main line and an optional bracketed line.

    Like the burned-in V1 captions, a trailing "(...)" goes on a second,
    smaller line: "Apron One Winged Angel (to floor)" ->
    ("Apron One Winged Angel", "(to floor)"). Only a bracket group at the
    very end is split off; brackets mid-name stay inline, and a name that is
    only brackets is left whole.
    """
    name = name.strip()
    if not name.endswith(")"):
        return name, None
    depth = 0
    for i in range(len(name) - 1, -1, -1):
        if name[i] == ")":
            depth += 1
        elif name[i] == "(":
            depth -= 1
            if depth == 0:
                main = name[:i].strip()
                return (main, name[i:]) if main else (name, None)
    return name, None  # unbalanced brackets: show as typed


def _move_view(move: Move, owner_kind: str, owner_id: str, shared_with: list[str],
               team_name: str | None = None) -> dict:
    main, sub = split_move_label(move.name)
    return {
        "team_name": team_name,  # page search matches the team too
        "id": move.id,
        "name": move.name,
        "label_main": main,
        "label_sub": sub,
        "version": move.version,
        "url": _media_url(move.video),
        "owner_kind": owner_kind,
        "owner_id": owner_id,
        "shared_with": shared_with,
    }


def wrestler_sections(site: Site, w: Wrestler) -> list[dict]:
    """The category sections shown on a wrestler page, in category order.

    Solo categories have one group (the wrestler's own moves). Team categories
    have one group per team the wrestler belongs to, holding only the team
    moves this wrestler does (a move's performerIds), with the teams that have
    the most moves first (ties alphabetical). Empty groups and empty
    categories are left out, so they never show an empty heading.
    """
    teams = site.teams_of(w.id)
    sections = []
    for cat in site.sorted_categories():
        groups = []
        if cat.kind == "solo":
            moves = [m for m in w.moves if m.category_id == cat.id]
            if moves:
                groups.append({"team": None, "title": None, "moves": [
                    _move_view(m, "wrestler", w.id, []) for m in _sorted_moves(moves)]})
        else:
            found = []
            for t in teams:
                moves = [m for m in t.moves if m.category_id == cat.id and m.performed_by(w.id)]
                if moves:
                    found.append((t, moves))
            found.sort(key=lambda tm: (-len(tm[1]), sort_key(tm[0].name), tm[0].id))
            for t, moves in found:
                members = [x for x in site.team_members(t) if x.id != w.id]
                groups.append({"team": t, "title": t.name, "moves": [
                    _move_view(m, "team", t.id,
                               [x.name for x in members if m.performed_by(x.id)], t.name)
                    for m in _sorted_moves(moves)]})
        if groups:
            sections.append({"category": cat, "anchor": anchor_id(cat.name), "groups": groups})
    return sections


def _sorted_moves(moves: list[Move]) -> list[Move]:
    return sorted(moves, key=lambda m: (sort_key(m.name), m.id))


def _is_pairing_name(site: Site, team: Team) -> bool:
    """True for made-up team names that are just the members' names joined,
    like "Kenny Omega & Nick Jackson": searching one partner's name shouldn't
    bring up the other on the roster pages."""
    parts = [p.strip() for p in re.split(r"\s*(?:&|,|\band\b)\s*", team.name) if p.strip()]
    names = {sort_key(x.name) for x in site.team_members(team)}
    return bool(parts) and all(sort_key(p) in names for p in parts)


def _search_teams(site: Site, w: Wrestler) -> str:
    """The real tag-team names a roster tile also matches in search."""
    names = sorted({t.name for t in site.teams_of(w.id) if not _is_pairing_name(site, t)},
                   key=sort_key)
    return " | ".join(names)


def _roster(site: Site, status: str, gender: str) -> list[dict]:
    people = [w for w in site.wrestlers if w.status == status and w.gender == gender]
    return [{
        "id": w.id,
        "name": w.name,
        "alt": w.alt,
        "teams": _search_teams(site, w),
        "path": w.path,
        "picture": _media_url(w.picture),
    } for w in sorted(people, key=lambda w: sort_key(w.name))]


def _script_json(data: dict) -> Markup:
    """JSON safe to put inside <script> as-is: script content is not HTML-decoded,
    so it must not be HTML-escaped; escaping "<" keeps it from closing the tag."""
    text = json.dumps(data, sort_keys=True).replace("<", "\\u003c").replace(">", "\\u003e")
    return Markup(text)


def _base_context(cfg: RenderConfig, admin: bool) -> dict:
    root = f"/{cfg.admin_prefix}/" if admin else "/"
    return {
        "asset": lambda name: "/" + versioned_name(name, cfg.asset_versions.get(name)),
        "admin": admin,
        "root": root,
        "ga_id": None if admin else cfg.ga_id,
        "site_url": cfg.site_url.rstrip("/"),
        # admin.js needs its own root for links and the login redirect address.
        "admin_settings_json": _script_json({**cfg.admin_settings, "root": root}) if admin else "",
    }


def move_index(site: Site) -> dict:
    """Everything the Moves page searches, as compact JSON:

        {"w": [[name, path, isAlumni], ...],          # wrestlers
         "m": [[name, version, video, [w...], team, secondary]]} # moves

    ``video`` is the media key without its "media/" prefix; ``[w...]`` are
    indexes into "w" (a team move lists the members who do it); ``team`` is
    the team's name, or null for a solo move; ``secondary`` is 1 for a move in
    Variants or Super Finishers, else 0. Moves are sorted by name. It's
    about 1.3 MB (650 KB compressed) for ~15,000 moves: smaller than one clip,
    and cached by the browser.
    """
    people = sorted(site.wrestlers, key=lambda w: (sort_key(w.name), w.id))
    index = {w.id: i for i, w in enumerate(people)}
    rows = []
    for w in site.wrestlers:
        for m in w.moves:
            rows.append((m, [index[w.id]], None))
    for t in site.teams:
        for m in t.moves:
            doers = sorted((index[x.id] for x in site.team_members(t) if m.performed_by(x.id)))
            if doers:
                rows.append((m, doers, t.name))
    rows.sort(key=lambda r: (sort_key(r[0].name), r[1], r[0].id))
    return {
        "w": [[w.name, w.path, w.status == "alumni"] for w in people],
        "m": [[m.name, m.version, m.video.removeprefix("media/"), doers, team,
               int(m.category_id in SECONDARY_CATEGORY_IDS)]
              for m, doers, team in rows if m.video],
    }


# --------------------------------------------------------------------------
# Individual pages
# --------------------------------------------------------------------------

def render_roster_page(site: Site, cfg: RenderConfig, status: str, admin: bool = False) -> str:
    """index.html (status="active") or alumni.html (status="alumni")."""
    ctx = _base_context(cfg, admin)
    ctx.update(
        page="home" if status == "active" else "alumni",
        title="All Elite Moves" if status == "active" else "All Elite Moves Alumni",
        canonical=("/" if status == "active" else "/alumni.html"),
        men=_roster(site, status, "men"),
        women=_roster(site, status, "women"),
    )
    return _ENV.get_template("roster.html").render(**ctx)


def render_wrestler_page(site: Site, w: Wrestler, cfg: RenderConfig, admin: bool = False) -> str:
    ctx = _base_context(cfg, admin)
    ctx.update(
        page="wrestler",
        title=f"{w.name} Moves",
        canonical="/" + quote(w.path, safe="/") + "/",
        wrestler=w,
        sections=wrestler_sections(site, w),
        teams=sorted(site.teams_of(w.id), key=lambda t: sort_key(t.name)),
    )
    return _ENV.get_template("wrestler.html").render(**ctx)


def render_moves_page(site: Site, cfg: RenderConfig, admin: bool = False) -> str:
    """The Moves page: a search box over every wrestler's moves (site.js)."""
    ctx = _base_context(cfg, admin)
    ctx.update(
        page="moves",
        title="All Elite Moves: Search Moves",
        canonical="/moves/",
        suggestions=site.move_suggestions,
        index_url="/" + MOVE_INDEX_KEY,
    )
    return _ENV.get_template("moves.html").render(**ctx)


def render_not_found_page(cfg: RenderConfig) -> str:
    """The 404 page (public only: CloudFront serves it for any missing file).
    No canonical address, so base.html marks it noindex."""
    ctx = _base_context(cfg, False)
    ctx.update(page="notfound", title="404, page not found", canonical="")
    return _ENV.get_template("notfound.html").render(**ctx)


def render_redirect_page(target_path: str, cfg: RenderConfig, admin: bool = False) -> str:
    ctx = _base_context(cfg, admin)
    ctx.update(target=ctx["root"] + quote(target_path, safe="/") + "/",
               canonical="/" + quote(target_path, safe="/") + "/")
    return _ENV.get_template("redirect.html").render(**ctx)


def render_sitemap(site: Site, cfg: RenderConfig) -> str:
    base = cfg.site_url.rstrip("/")
    urls = [f"{base}/", f"{base}/alumni.html", f"{base}/moves/"]
    for w in sorted(site.wrestlers, key=lambda w: sort_key(w.path)):
        urls.append(f"{base}/{quote(w.path, safe='/')}/")
    return _ENV.get_template("sitemap.xml").render(urls=urls)


def render_robots(cfg: RenderConfig) -> str:
    # The admin prefix is deliberately NOT listed: listing it would reveal it.
    return f"User-agent: *\nAllow: /\nSitemap: {cfg.site_url.rstrip('/')}/sitemap.xml\n"


# --------------------------------------------------------------------------
# Sets of pages
# --------------------------------------------------------------------------

def _html(key: str, text: str, admin: bool) -> Page:
    return Page(key, text.encode("utf-8"), "text/html; charset=utf-8",
                ADMIN_CACHE if admin else HTML_CACHE)


def _variants(cfg: RenderConfig) -> list[tuple[bool, str]]:
    """(admin?, key prefix) for each copy of the site to render."""
    out = [(False, "")]
    if cfg.admin_prefix:
        out.append((True, f"{cfg.admin_prefix}/"))
    return out


def render_pages(site: Site, cfg: RenderConfig, wrestler_ids: set[str] | None = None) -> list[Page]:
    """Render the shared pages plus the given wrestlers' pages (all if None).

    Shared pages (index, alumni, moves, the move index, sitemap, robots) are
    always included: they list every wrestler (or move), so nearly every edit
    changes them, and they're cheap.
    """
    pages: list[Page] = [
        Page("sitemap.xml", render_sitemap(site, cfg).encode("utf-8"),
             "application/xml; charset=utf-8", HTML_CACHE),
        Page("robots.txt", render_robots(cfg).encode("utf-8"),
             "text/plain; charset=utf-8", HTML_CACHE),
        _html(NOT_FOUND_KEY, render_not_found_page(cfg), False),
        Page(MOVE_INDEX_KEY, json.dumps(move_index(site), ensure_ascii=False,
                                        separators=(",", ":")).encode("utf-8"),
             "application/json; charset=utf-8", HTML_CACHE),
    ]
    targets = [w for w in site.wrestlers if wrestler_ids is None or w.id in wrestler_ids]
    live_paths = {w.path for w in site.wrestlers}
    for admin, prefix in _variants(cfg):
        pages.append(_html(f"{prefix}index.html", render_roster_page(site, cfg, "active", admin), admin))
        pages.append(_html(f"{prefix}alumni.html", render_roster_page(site, cfg, "alumni", admin), admin))
        pages.append(_html(f"{prefix}moves/index.html", render_moves_page(site, cfg, admin), admin))
        for w in targets:
            pages.append(_html(prefix + page_key(w.path), render_wrestler_page(site, w, cfg, admin), admin))
            for old in w.redirects:
                if old not in live_paths:  # a live page always wins
                    pages.append(_html(prefix + page_key(old),
                                       render_redirect_page(w.path, cfg, admin), admin))
    return pages


def page_keys_for_paths(paths: list[str], cfg: RenderConfig) -> list[str]:
    """Storage keys (public and admin) of the given page folders, for deletion."""
    return [prefix + page_key(p) for _, prefix in _variants(cfg) for p in paths]


def expected_page_keys(site: Site, cfg: RenderConfig) -> set[str]:
    """Every page key a full render produces; anything else under men/ or
    women/ is stale and is deleted by a full rebuild."""
    return {p.key for p in render_pages(site, cfg)}
