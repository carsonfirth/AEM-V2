"""One-time migration: turn the V1 site (folders + hand-edited HTML) into V2 data.

Usage (from the repo root, with the V1 site checked out somewhere):

    python tools/migrate_v1.py --v1 <path-to-V1-checkout> --out migration-out
    python tools/migrate_v1.py --v1 . --out migration-out --link-media build

Inputs read from the V1 checkout:
    index.html, alumni.html     which wrestlers are active / alumni, their
                                 names (alt text) and pictures
    men/<Name>/<Category>/*.mp4  every move video

Outputs written to --out:
    site.json            the V2 data file (upload to s3://<bucket>/data/site.json)
    media-manifest.json  {media key: source file} for tools/upload_media.py
    migration-report.md  everything a human should review before going live
    hash-cache.json      speeds up re-runs (hashing 8 GB takes a while)

Optional --link-media DIR hard-links every media file into DIR/media/ so a
local preview (python -m aem render --out DIR) shows real videos without
copying 8 GB.

Review the report, then fix names in tools/name_overrides.json and teams in
tools/team_overrides.json and run again. Re-runs are deterministic: the same
input always produces the same ids.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aem.model import Move, Site, Team, Wrestler  # noqa: E402
from aem.names import (filename_prefix, match_key, move_name_from_filename,  # noqa: E402
                       slugify, sort_key)

TOOLS = Path(__file__).resolve().parent
TEAM_CATEGORY = "Tag Team Moves"


def stable_id(prefix: str, *parts: str) -> str:
    """Deterministic id so re-running the migration gives identical output."""
    return f"{prefix}_{hashlib.sha1('|'.join(parts).encode('utf-8')).hexdigest()[:12]}"


# --------------------------------------------------------------------------
# Hashing (cached by path + size + mtime)
# --------------------------------------------------------------------------

class Hasher:
    def __init__(self, cache_file: Path):
        self.cache_file = cache_file
        self.cache = json.loads(cache_file.read_text("utf-8")) if cache_file.exists() else {}

    def _one(self, path: Path) -> str:
        st = path.stat()
        key = f"{path}|{st.st_size}|{int(st.st_mtime)}"
        if key in self.cache:
            return self.cache[key]
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        self.cache[key] = h.hexdigest()
        return self.cache[key]

    def many(self, paths: list[Path]) -> dict[Path, str]:
        with ThreadPoolExecutor(max_workers=8) as pool:
            return dict(zip(paths, pool.map(self._one, paths)))

    def save(self) -> None:
        self.cache_file.write_text(json.dumps(self.cache), "utf-8")


# --------------------------------------------------------------------------
# Parsing the V1 roster pages
# --------------------------------------------------------------------------

@dataclass
class V1Entry:
    v1_path: str  # "men/Aaron Solo"
    alt: str
    nameplate: str
    picture: str | None  # path relative to V1 root
    source: str  # "index.html" or "alumni.html"


def parse_roster(html_file: Path) -> list[V1Entry]:
    """Every live (not commented-out) .pfp tile on a V1 roster page.

    BeautifulSoup treats <!-- ... --> as a Comment node, so the commented-out
    removed wrestlers are skipped automatically. It also copes with V1's
    duplicate attributes and the one-line Rush tile.
    """
    soup = BeautifulSoup(html_file.read_text("utf-8"), "html.parser")
    entries = []
    for tile in soup.select("div.pfp"):
        link = tile.find("a")
        img = tile.find("img")
        plate = tile.find(class_="nameplate")
        if not link or not link.get("href"):
            continue
        path = unquote(link["href"]).strip().strip("/")
        entries.append(V1Entry(
            v1_path=path,
            alt=(img.get("alt") or "").strip() if img else "",
            nameplate=plate.get_text(strip=True) if plate else "",
            picture=unquote(img["src"]).strip() if img and img.get("src") else None,
            source=html_file.name,
        ))
    return entries


# --------------------------------------------------------------------------
# Migration
# --------------------------------------------------------------------------

@dataclass
class Report:
    lines: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def add(self, section: str, line: str) -> None:
        self.lines[section].append(line)

    def render(self, header: list[str]) -> str:
        out = ["# V1 → V2 migration report", "", *header, ""]
        for section, items in self.lines.items():
            out += [f"## {section} ({len(items)})", ""]
            out += [f"- {x}" for x in items] or ["- none"]
            out.append("")
        return "\n".join(out)


def split_alt(alt: str) -> tuple[str, list[str]]:
    """V1 alt text often carries a searchable alias: "Adam Copeland (Edge)",
    "Austin Creed a.k.a Xavier Woods". Split it into (name, [aliases])."""
    m = re.match(r"^(.*?)\s*\((.+)\)\s*$", alt)
    if m:
        return m.group(1).strip(), [m.group(2).strip()]
    m = re.match(r"^(.*?)\s+a\.?k\.?a\.?\s+(.+)$", alt, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip(), [m.group(2).strip()]
    return alt.strip(), []


def choose_name(folder: str, alt: str, nameplate: str) -> tuple[str, list[str], bool]:
    """Pick the V2 name for a V1 wrestler.

    Returns (name, aliases, needs_review). The alt text (minus its alias) is
    preferred because it has proper capitalisation and punctuation, but when it
    only differs from the folder name by letter case ("CIMA" vs "Cima") the
    folder spelling wins, so the page address doesn't change for no reason.
    needs_review is True when the result disagrees with the V1 nameplate.
    """
    base, aliases = split_alt(alt) if alt else (folder, [])
    if base.casefold() == folder.casefold():
        base = folder
    needs_review = bool(nameplate) and match_key(nameplate) != match_key(base)
    return base, aliases, needs_review


def load_overrides(name: str) -> dict:
    path = TOOLS / name
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def migrate(v1: Path, out: Path, link_media: Path | None = None) -> tuple[Site, Report]:
    report = Report()
    name_overrides: dict[str, str] = load_overrides("name_overrides.json")
    team_overrides: dict = load_overrides("team_overrides.json")
    site = Site.empty()
    cat_by_name = {c.name: c for c in site.categories}
    out.mkdir(parents=True, exist_ok=True)
    hasher = Hasher(out / "hash-cache.json")
    manifest: dict[str, str] = {}

    # ---- 1. wrestlers from index.html (active) and alumni.html (alumni) ----
    entries: dict[str, tuple[V1Entry, str]] = {}
    for page, status in (("index.html", "active"), ("alumni.html", "alumni")):
        for e in parse_roster(v1 / page):
            if e.v1_path in entries:
                prev_status = entries[e.v1_path][1]
                if prev_status != status:
                    report.add("Listed on both index.html and alumni.html (kept active)", e.v1_path)
                continue
            entries[e.v1_path] = (e, status)

    wrestlers_by_path: dict[str, Wrestler] = {}
    for v1_path, (e, status) in sorted(entries.items()):
        gender = v1_path.split("/", 1)[0]
        if gender not in ("men", "women") or not (v1 / v1_path).is_dir():
            report.add("Tiles pointing at a missing folder (skipped)", f"{v1_path} ({e.source})")
            continue
        folder_name = v1_path.split("/", 1)[1]
        name, aliases, needs_review = choose_name(folder_name, e.alt, e.nameplate)
        override = name_overrides.get(v1_path)
        if override:
            # Either "New Name" or {"name": "New Name", "aliases": ["..."]}
            if isinstance(override, str):
                override = {"name": override}
            name = override.get("name", name)
            aliases = override.get("aliases", aliases)
            report.add("Names set by name_overrides.json",
                       f"{v1_path} → '{name}'" + (f" (also: {', '.join(aliases)})" if aliases else ""))
        elif needs_review:
            report.add("Name differs from the V1 nameplate (review; fix in name_overrides.json)",
                       f"{v1_path}: using '{name}' (alt '{e.alt}', nameplate '{e.nameplate}')")
        w = Wrestler(id=stable_id("w", v1_path), name=name, gender=gender, status=status,
                     aliases=aliases)
        if w.path != v1_path:
            w.redirects.append(v1_path)
            report.add("Page address changes (old address redirects)", f"/{v1_path}/ → /{w.path}/")
        # Picture
        pic = v1 / e.picture if e.picture else None
        if pic and pic.is_file():
            digest = hasher.many([pic])[pic]
            key = f"media/{digest}{pic.suffix.lower()}"
            manifest[key] = str(pic)
            w.picture = key
        else:
            report.add("Missing profile picture (placeholder used)", f"{v1_path}: {e.picture}")
        wrestlers_by_path[v1_path] = w
        site.wrestlers.append(w)

    # Orphan folders: on disk but on neither page.
    for gender in ("men", "women"):
        for d in sorted((v1 / gender).iterdir(), key=lambda p: sort_key(p.name)):
            if d.is_dir() and f"{gender}/{d.name}" not in entries:
                report.add("Folders not linked from any page (skipped; re-add with Add Wrestler)",
                           f"{gender}/{d.name}")

    # Duplicate names / paths after cleaning.
    seen: dict[str, str] = {}
    for w in site.wrestlers:
        k = w.path.casefold()
        if k in seen:
            report.add("Two wrestlers map to the same page address (fix with name_overrides.json)",
                       f"{seen[k]} and {w.name} → /{w.path}/")
        seen[k] = w.name

    # ---- 2. move videos ----------------------------------------------------
    solo_files: list[tuple[Wrestler, str, Path]] = []
    team_files: list[tuple[Wrestler, Path]] = []
    for v1_path, w in wrestlers_by_path.items():
        folder = v1 / v1_path
        for item in sorted(folder.iterdir(), key=lambda p: sort_key(p.name)):
            if item.is_file():
                if item.suffix.lower() == ".mp4":
                    report.add("Videos outside any category folder (skipped)", str(item.relative_to(v1)))
                continue
            if item.name not in cat_by_name:
                report.add("Unknown folders inside wrestler folders (skipped)", str(item.relative_to(v1)))
                continue
            for f in sorted(item.iterdir(), key=lambda p: sort_key(p.name)):
                if not f.is_file():
                    continue
                if f.suffix.lower() != ".mp4":
                    report.add("Non-mp4 files in category folders (skipped)", str(f.relative_to(v1)))
                    continue
                if item.name == TEAM_CATEGORY:
                    team_files.append((w, f))
                else:
                    solo_files.append((w, item.name, f))

    all_files = [f for _, _, f in solo_files] + [f for _, f in team_files]
    print(f"Hashing {len(all_files)} videos (cached after the first run)...", flush=True)
    hashes = hasher.many(all_files)
    hasher.save()

    def media_key(f: Path) -> str:
        key = f"media/{hashes[f]}.mp4"
        manifest[key] = str(f)
        return key

    for w, cat_name, f in solo_files:
        w.moves.append(Move(
            id=stable_id("m", w.id, cat_name, f.name),
            name=move_name_from_filename(f.name),
            category_id=cat_by_name[cat_name].id,
            version=1,
            video=media_key(f),
            source_file=f.name,
        ))

    # ---- 3. tag teams --------------------------------------------------------
    build_teams(site, team_files, hashes, media_key, cat_by_name[TEAM_CATEGORY].id,
                team_overrides, report)

    # ---- 4. verification ---------------------------------------------------
    verify(site, solo_files, team_files, hashes, report)

    # ---- 5. outputs ----------------------------------------------------------
    (out / "site.json").write_text(json.dumps(site.to_dict(), indent=1, ensure_ascii=False), "utf-8")
    (out / "media-manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True), "utf-8")
    sizes = sum(os.path.getsize(p) for p in manifest.values())
    header = [
        f"- Wrestlers: {sum(w.status == 'active' for w in site.wrestlers)} active, "
        f"{sum(w.status == 'alumni' for w in site.wrestlers)} alumni",
        f"- Solo moves: {sum(len(w.moves) for w in site.wrestlers)}; "
        f"team moves: {sum(len(t.moves) for t in site.teams)} in {len(site.teams)} teams",
        f"- V1 video files: {len(all_files)}; unique media files to upload: {len(manifest)} "
        f"({sizes / 1e9:.2f} GB)",
    ]
    (out / "migration-report.md").write_text(report.render(header), "utf-8")
    if link_media:
        link_media_files(manifest, link_media)
    return site, report


class NameResolver:
    """Resolves the names written in V1 tag-clip filenames to wrestlers.

    Filenames were typed by hand, so they contain typos ("Swerve Strictland"),
    short forms ("Mike Bailey" for "Speedball Mike Bailey") and team names
    inside partner lists ("FTR, Daniel Garcia"). Matching is tried in order:
    exact (name, alias or V1 folder), unique whole-word containment, then a
    close fuzzy match. Each fuzzy/containment match is reported for review.
    """

    def __init__(self, site: Site, report: Report):
        self.report = report
        self.exact: dict[str, Wrestler] = {}
        for w in site.wrestlers:
            for n in [w.name, *w.aliases, *(r.split("/", 1)[1] for r in w.redirects)]:
                self.exact.setdefault(match_key(n), w)
                self.exact.setdefault(match_key(n).replace(" ", ""), w)
        self.wrestlers = site.wrestlers
        self.teams: dict[str, set[str]] = {}  # compact team-name key -> member ids
        self._noted: set[str] = set()

    @staticmethod
    def compact(text: str) -> str:
        return match_key(text).replace(" ", "")

    def wrestler(self, text: str) -> Wrestler | None:
        key = match_key(text)
        if not key:
            return None
        hit = self.exact.get(key) or self.exact.get(key.replace(" ", ""))
        if hit:
            return hit
        padded = f" {key} "
        contains = [w for w in self.wrestlers if padded in f" {match_key(w.name)} "]
        if len(contains) == 1:
            self._note(text, contains[0].name, "contains")
            return contains[0]
        close = difflib.get_close_matches(key, [match_key(w.name) for w in self.wrestlers],
                                          n=1, cutoff=0.88)
        if close:
            w = next(w for w in self.wrestlers if match_key(w.name) == close[0])
            self._note(text, w.name, "spelling")
            return w
        return None

    def _note(self, text: str, name: str, how: str) -> None:
        if text not in self._noted:
            self._noted.add(text)
            self.report.add("Filename names matched to a wrestler (check these are right)",
                            f"'{text}' → {name} ({how})")


def build_teams(site: Site, team_files, hashes, media_key, team_cat_id: str,
                overrides: dict, report: Report) -> None:
    """Group V1 tag-team clips into teams.

    V1 copied each tag clip into every partner's folder. Identical files
    (same hash) are therefore one move, performed by a team whose members
    include every wrestler whose folder held it. The team comes from the
    filename prefix:

    - "Private Party - X.mp4": a named team ("Private Party").
    - "Nick Jackson, Kenny Omega - X.mp4": a pairing; each listed name is
      resolved to a wrestler (or to a named team's members), and the team is
      named "Nick Jackson & Kenny Omega".
    - "Adam Cole - X.mp4" in a tag folder: a pairing of the named wrestler and
      the other folder holders.
    """
    resolver = NameResolver(site, report)
    names_by_id = {w.id: w.name for w in site.wrestlers}

    clips: dict[str, list[tuple[Wrestler, Path]]] = defaultdict(list)
    for w, f in team_files:
        clips[hashes[f]].append((w, f))

    groups = []  # (digest, filename, holders, prefix)
    for digest, holders in sorted(clips.items()):
        filenames = sorted({f.name for _, f in holders})
        prefixes = sorted({filename_prefix(n) or "" for n in filenames})
        if len(prefixes) > 1:
            report.add("Same clip saved under different names (first name used)",
                       " / ".join(filenames))
        groups.append((digest, filenames[0], holders, prefixes[0]))

    def split_parts(prefix: str) -> list[str]:
        return [p.strip() for p in re.split(r",\s*|\s+&\s+|\s+and\s+", prefix) if p.strip()]

    def is_named_team(prefix: str) -> bool:
        return bool(prefix) and "," not in prefix and resolver.wrestler(prefix) is None and \
            not (len(split_parts(prefix)) > 1 and all(resolver.wrestler(p) for p in split_parts(prefix)))

    # key -> {"name", "members", "moves", "named"}
    teams: dict[tuple, dict] = {}

    def add(key, name, members, move, named):
        t = teams.setdefault(key, {"name": name, "members": set(), "moves": [], "named": named})
        t["members"] |= members
        t["moves"].append(move)

    # Pass 1: named teams, so pairings that mention them ("FTR, Daniel Garcia") can expand them.
    for digest, filename, holders, prefix in groups:
        if is_named_team(prefix):
            owners = {w.id for w, _ in holders}
            add(("named", resolver.compact(prefix)), prefix, owners, (digest, filename, holders), True)
    for key, t in teams.items():
        resolver.teams[key[1]] = t["members"]

    # Pass 2: everything else.
    for digest, filename, holders, prefix in groups:
        if is_named_team(prefix):
            continue
        owners = {w.id for w, _ in holders}
        members, display = set(owners), []
        for part in split_parts(prefix):
            w = resolver.wrestler(part)
            team_members = resolver.teams.get(resolver.compact(part))
            if w:
                members.add(w.id)
                display.append(w.name)
            elif team_members:
                members |= team_members
                display.append(part)
            else:
                display.append(part)
                report.add("Tag partners not on the site (kept in the team name only)",
                           f"'{part}' in '{prefix}'")
        if len(display) <= 1:
            # One wrestler named (or no prefix): name the pairing after everyone.
            display = sorted((names_by_id[m] for m in members), key=sort_key)
            if not prefix:
                report.add("Tag clips without a 'Team - Move' filename (team named after holders)",
                           filename)
        add(("set", frozenset(members)), " & ".join(display), members,
            (digest, filename, holders), False)

    # Dedupe report lines (one per distinct text).
    for section in ("Tag partners not on the site (kept in the team name only)",):
        if section in report.lines:
            report.lines[section] = sorted(set(report.lines[section]))

    # A pairing with exactly a named team's members is that named team.
    named_by_members = defaultdict(list)
    for key, t in teams.items():
        if t["named"]:
            named_by_members[frozenset(t["members"])].append(key)
    for key in [k for k, t in teams.items() if not t["named"]]:
        targets = named_by_members.get(frozenset(teams[key]["members"]), [])
        if len(targets) == 1:
            teams[targets[0]]["moves"] += teams.pop(key)["moves"]

    # Overrides: {"rename": {"Old": "New"}, "merge": {"From": "Into"}} by team name.
    renames = overrides.get("rename", {})
    merges = overrides.get("merge", {})
    by_tname = {t["name"]: k for k, t in teams.items()}
    for src, dst in merges.items():
        if src in by_tname and dst in by_tname:
            moved = teams.pop(by_tname.pop(src))
            teams[by_tname[dst]]["members"] |= moved["members"]
            teams[by_tname[dst]]["moves"] += moved["moves"]
            report.add("Teams merged by team_overrides.json", f"{src} → {dst}")
        else:
            report.add("team_overrides.json merge names not found", f"{src} → {dst}")

    for key, t in sorted(teams.items(), key=lambda kv: sort_key(kv[1]["name"])):
        name = renames.get(t["name"], t["name"])
        ident = repr(sorted(key[1])) if key[0] == "set" else key[1]
        team = Team(id=stable_id("t", ident), name=name, member_ids=sorted(t["members"]))
        seen_names = set()
        for digest, filename, holders in t["moves"]:
            move_name = move_name_from_filename(filename)
            if move_name in seen_names:
                report.add("Teams with two different clips of the same move name",
                           f"{name}: {move_name}")
            seen_names.add(move_name)
            team.moves.append(Move(id=stable_id("m", team.id, digest), name=move_name,
                                   category_id=team_cat_id, version=1,
                                   video=media_key(holders[0][1]), source_file=filename))
            gained = set(team.member_ids) - {w.id for w, _ in holders}
            for wid in sorted(gained):
                report.add("Pages gaining a tag clip they didn't have in V1 (partner's copy was missing)",
                           f"{names_by_id[wid]}: {filename}")
        site.teams.append(team)
        members = ", ".join(sorted((x.name for x in site.team_members(team)), key=sort_key))
        report.add("Inferred tag teams (review; rename/merge in team_overrides.json)",
                   f"{name} — members: {members} — {len(team.moves)} moves")



def verify(site: Site, solo_files, team_files, hashes, report: Report) -> None:
    """Every V1 clip must still appear on every page it appeared on, once."""
    by_id = {w.id: w for w in site.wrestlers}
    shown: dict[str, list[str]] = defaultdict(list)  # wrestler id -> media keys on page
    for w in site.wrestlers:
        shown[w.id] += [m.video for m in w.moves]
    for t in site.teams:
        for mid in t.member_ids:
            shown[mid] += [m.video for m in t.moves]
    missing = 0
    for w, f in [(w, f) for w, _, f in solo_files] + list(team_files):
        if f"media/{hashes[f]}.mp4" not in shown[w.id]:
            missing += 1
            report.add("VERIFY: clips missing from their V1 page", f"{w.name}: {f.name}")
    # A clip may legitimately show twice on a page when V1 did the same (the
    # same video in two category folders). Flag only *new* duplicates.
    v1_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for w, f in [(w, f) for w, _, f in solo_files] + list(team_files):
        v1_counts[w.id][f"media/{hashes[f]}.mp4"] += 1
    for wid, keys in shown.items():
        for k in sorted(set(keys)):
            if keys.count(k) > max(1, v1_counts[wid][k]):
                report.add("VERIFY: video shown more often than in V1", f"{by_id[wid].name}: {k}")
    print(f"Verification: {missing} V1 clips missing from their pages.")


def link_media_files(manifest: dict[str, str], dest: Path) -> None:
    """Hard-link media into dest/ for local preview (no 8 GB copy)."""
    for key, src in manifest.items():
        target = dest / key
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, target)
        except OSError:
            import shutil
            shutil.copy2(src, target)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--v1", type=Path, required=True, help="path to the V1 site checkout")
    ap.add_argument("--out", type=Path, default=Path("migration-out"))
    ap.add_argument("--link-media", type=Path, help="hard-link media into DIR/media for preview")
    args = ap.parse_args(argv)
    site, _ = migrate(args.v1.resolve(), args.out.resolve(), args.link_media)
    print(f"Wrote {args.out / 'site.json'} and {args.out / 'migration-report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
