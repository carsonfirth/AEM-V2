"""The V1 migration, run against a tiny fake V1 site with V1's real quirks."""

import json
from pathlib import Path

import pytest

import migrate_v1
from aem.model import Site

# Tiles copied from V1's real markup patterns: duplicated loading attribute,
# the one-line Rush tile, a commented-out (removed) wrestler, mismatched
# alt/nameplate, and a .png picture.
INDEX = """<!doctype html><html><body>
<div id="men" class="textheading">Men</div>
<div class="profile">
  <div class="pfp">
    <a href="men/Aaron Solo/"><img src="men/Aaron Solo/Aaron Solo.jpg" loading="lazy"
       width="190" height="190" loading="lazy" alt="Aaron Solo" /></a>
    <div class="nameplate">AARON SOLO</div>
  </div>
  <div class="pfp"><a href="men/Rush/"><img src="men/Rush/Rush.jpg" width="190" height="190" alt="RUSH"/></a><div class="nameplate">RUSH</div></div>
  <div class="pfp">
    <a href="men/Kyle O Reilly/"><img src="men/Kyle O Reilly/Kyle O Reilly.jpg" alt="Kyle O'Reilly" /></a>
    <div class="nameplate">KYLE O'REILLY</div>
  </div>
  <div class="pfp">
    <a href="men/Isiah Kassidy/"><img src="men/Isiah Kassidy/Isiah Kassidy.jpg" alt="Isiah Kassidy" /></a>
    <div class="nameplate">ISIAH KASSIDY</div>
  </div>
  <div class="pfp">
    <a href="men/Marq Quen/"><img src="men/Marq Quen/Marq Quen.jpg" alt="Marq Quen" /></a>
    <div class="nameplate">MARQ QUEN</div>
  </div>
  <div class="pfp">
    <a href="men/Adam Copeland/"><img src="men/Adam Copeland/Adam Copeland.jpg" alt="Adam Copeland (Edge)" /></a>
    <div class="nameplate">ADAM COPELAND</div>
  </div>
  <!-- <div class="pfp">
    <a href="men/Old Guy/"><img src="men/Old Guy/Old Guy.jpg" alt="Old Guy" /></a>
    <div class="nameplate">OLD GUY</div>
  </div> -->
</div>
<div id="women" class="textheading">Women</div>
<div class="profile"></div>
</body></html>"""

ALUMNI = """<!DOCTYPE html><html><body>
<div class="profile">
      <div class="pfp">
        <a href="men/Old Guy/"><img src="men/Old Guy/Old Guy.jpg" alt="Old Guy" /></a>
        <div class="nameplate">OLD GUY</div>
      </div>
      <div class="pfp">
        <a href="women/Momo Watanabe/"><img src="women/Momo Watanabe/Momo Watanabe.png" alt="Momo Watanabe" /></a>
        <div class="nameplate">MOMO WATANABE</div>
      </div>
</div></body></html>"""

CATS = ["Finishers", "Signature Moves", "Full Moveset", "Tag Team Moves",
        "Submissions", "Super Finishers", "Variants"]


def build_v1(root: Path) -> None:
    (root / "index.html").write_text(INDEX, encoding="utf-8")
    (root / "alumni.html").write_text(ALUMNI, encoding="utf-8")
    files = {
        "men/Aaron Solo/Finishers/Aaron Solo - Double Underhook Facebuster.mp4": b"aaron-1",
        "men/Aaron Solo/Full Moveset/Aaron Solo - Gin & Juice #2.mp4": b"aaron-2",
        "men/Rush/Finishers/Rush - Bull's Horns.mp4": b"rush-1",
        "men/Kyle O Reilly/Submissions/Kyle O Reilly - Armbar.mp4": b"kyle-1",
        "men/Adam Copeland/Finishers/Adam Copeland - Spear.mp4": b"edge-1",
        "men/Old Guy/Finishers/Old Guy - Old Move.mp4": b"old-1",
        "women/Momo Watanabe/Finishers/Momo Watanabe - Peach Sunrise.mp4": b"momo-1",
        # The same tag clip copied into both partners' folders -> one team move.
        "men/Isiah Kassidy/Tag Team Moves/Private Party - Silly String.mp4": b"pp-1",
        "men/Marq Quen/Tag Team Moves/Private Party - Silly String.mp4": b"pp-1",
        # A tag clip only saved in one partner's folder -> joins the same team.
        "men/Isiah Kassidy/Tag Team Moves/Private Party - Gin and Juice.mp4": b"pp-2",
        # A listed pairing with a misspelled partner name.
        "men/Aaron Solo/Tag Team Moves/Aaron Solo, Isiah Kasidy - Combo.mp4": b"pair-1",
        # Same move clip also kept as a solo copy (deduplicated in storage).
        "men/Marq Quen/Full Moveset/Marq Quen - Silly String.mp4": b"pp-1",
        # Things the report must mention:
        "men/Sonjay Dutt/Finishers/Sonjay Dutt - Unlinked.mp4": b"orphan",
        "men/Aaron Solo/Stray Move.mp4": b"stray",
        "men/Aaron Solo/Finishers/notes.txt": b"not a video",
        "men/Aaron Solo/Entrances/Aaron Solo - Walk.mp4": b"unknown-folder",
    }
    pictures = ["men/Aaron Solo/Aaron Solo.jpg", "men/Rush/Rush.jpg",
                "men/Kyle O Reilly/Kyle O Reilly.jpg", "men/Isiah Kassidy/Isiah Kassidy.jpg",
                "men/Adam Copeland/Adam Copeland.jpg", "men/Old Guy/Old Guy.jpg",
                "women/Momo Watanabe/Momo Watanabe.png"]  # Marq Quen has no picture
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for rel in pictures:
        (root / rel).write_bytes(b"img-" + rel.encode())
    for folder in ["men/Aaron Solo", "men/Marq Quen", "men/Rush"]:
        for cat in CATS:
            (root / folder / cat).mkdir(exist_ok=True)


@pytest.fixture
def migrated(tmp_path, monkeypatch):
    v1, out, tools = tmp_path / "v1", tmp_path / "out", tmp_path / "tools"
    v1.mkdir()
    tools.mkdir()
    build_v1(v1)
    (tools / "name_overrides.json").write_text(json.dumps({"men/Rush": "RUSH!"}), "utf-8")
    monkeypatch.setattr(migrate_v1, "TOOLS", tools)
    site, report = migrate_v1.migrate(v1, out, link_media=tmp_path / "preview")
    return site, report, out, tmp_path


def by_name(site: Site, name: str):
    return next(w for w in site.wrestlers if w.name == name)


def test_wrestlers_status_and_commented_tiles(migrated):
    site, *_ = migrated
    names = {w.name: w.status for w in site.wrestlers}
    assert names["Aaron Solo"] == "active"
    assert names["Old Guy"] == "alumni"  # commented in index, live in alumni
    assert names["Momo Watanabe"] == "alumni"
    assert "Sonjay Dutt" not in names  # orphan folder skipped


def test_names_aliases_and_addresses(migrated):
    site, *_ = migrated
    kyle = by_name(site, "Kyle O'Reilly")
    assert kyle.path == "men/Kyle O Reilly" and kyle.redirects == []  # URL unchanged
    edge = by_name(site, "Adam Copeland")
    assert edge.aliases == ["Edge"] and edge.alt == "Adam Copeland (Edge)"
    rush = by_name(site, "RUSH!")  # override applied
    assert rush.path == "men/RUSH" and rush.redirects == ["men/Rush"]


def test_pictures_including_png_and_missing(migrated):
    site, *_ = migrated
    assert by_name(site, "Momo Watanabe").picture.endswith(".png")
    assert by_name(site, "Marq Quen").picture is None


def test_solo_moves_and_names(migrated):
    site, *_ = migrated
    aaron = by_name(site, "Aaron Solo")
    assert sorted(m.name for m in aaron.moves) == ["Double Underhook Facebuster", "Gin & Juice #2"]
    assert all(m.version == 1 and m.source_file for m in aaron.moves)


def test_tag_clips_become_team_moves(migrated):
    site, *_ = migrated
    teams = {t.name: t for t in site.teams}
    pp = teams["Private Party"]
    members = {w.name for w in site.team_members(pp)}
    assert members == {"Isiah Kassidy", "Marq Quen"}
    assert sorted(m.name for m in pp.moves) == ["Gin and Juice", "Silly String"]
    pair = teams["Aaron Solo & Isiah Kassidy"]  # misspelling resolved
    assert {w.name for w in site.team_members(pair)} == {"Aaron Solo", "Isiah Kassidy"}


def test_media_is_deduplicated(migrated):
    site, _, out, _ = migrated
    manifest = json.loads((out / "media-manifest.json").read_text("utf-8"))
    marq = by_name(site, "Marq Quen")
    pp_key = next(m.video for m in marq.moves)
    team_key = next(m.video for t in site.teams for m in t.moves if m.name == "Silly String")
    assert pp_key == team_key and pp_key in manifest


def test_report_lists_everything_to_review(migrated):
    _, _, out, _ = migrated
    report = (out / "migration-report.md").read_text("utf-8")
    for expected in [
        "men/Sonjay Dutt",                          # orphan
        "Stray Move.mp4",                           # outside category folders
        "notes.txt",                                # non-mp4
        "Entrances",                                # unknown folder
        "men/Marq Quen: men/Marq Quen/Marq Quen.jpg",  # missing picture
        "'Isiah Kasidy' → Isiah Kassidy (spelling)",
        "Marq Quen: Private Party - Gin and Juice.mp4",  # page gains partner's clip
        "/men/Rush/ → /men/RUSH/",
        "Names set by name_overrides.json",
    ]:
        assert expected in report, expected
    assert "VERIFY" not in report


def test_output_loads_and_is_deterministic(migrated, tmp_path):
    site, _, out, root = migrated
    data = json.loads((out / "site.json").read_text("utf-8"))
    assert Site.from_dict(data).to_dict() == site.to_dict()
    again, _ = migrate_v1.migrate(root / "v1", tmp_path / "out2")
    assert again.to_dict() == site.to_dict()


def test_preview_media_links(migrated):
    site, _, _, root = migrated
    key = by_name(site, "Aaron Solo").moves[0].video
    assert (root / "preview" / key).read_bytes() in (b"aaron-1", b"aaron-2")


def test_split_alt():
    assert migrate_v1.split_alt("Adam Copeland (Edge)") == ("Adam Copeland", ["Edge"])
    assert migrate_v1.split_alt("Austin Creed a.k.a Xavier Woods") == ("Austin Creed", ["Xavier Woods"])
    assert migrate_v1.split_alt("Aaron Solo") == ("Aaron Solo", [])


def test_choose_name_prefers_folder_casing():
    assert migrate_v1.choose_name("Cima", "CIMA", "CIMA") == ("Cima", [], False)
    assert migrate_v1.choose_name("Kofi", "Kofi Kingston", "KOFI")[2] is True
