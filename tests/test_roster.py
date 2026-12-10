"""Matching names against the scraped AEW roster."""

from aem import ops
from aem.roster import entry_for, review_queue, suggest

ROSTER = {"scrapedAt": "2026-12-01T00:00:00Z", "entries": [
    {"name": "AARON SOLO", "section": "men", "image": "roster/img/a.jpg", "hash": "ha"},
    {"name": "MR. BRODIE LEE", "section": "men", "image": "roster/img/b.jpg", "hash": "hb"},
    {"name": "KYLE O'REILLY", "section": "men", "image": "roster/img/k.jpg", "hash": "hk"},
    {"name": "WILLOW", "section": "women", "image": "roster/img/w.jpg", "hash": "hw"},
    {"name": "TOPÉ MAN", "section": "men", "image": "roster/img/t.jpg", "hash": "ht"},
]}


def test_exact_match_ignores_case_punctuation_titles_and_accents():
    from aem.model import Site
    site = Site.empty()
    assert suggest("Kyle O Reilly", ROSTER, site)["exact"]["name"] == "KYLE O'REILLY"
    assert suggest("Brodie Lee", ROSTER, site)["exact"]["name"] == "MR. BRODIE LEE"
    assert suggest("tope man", ROSTER, site)["exact"]["name"] == "TOPÉ MAN"


def test_did_you_mean_suggestions():
    from aem.model import Site
    result = suggest("Kyle OReily", ROSTER, Site.empty())
    assert result["exact"] is None
    assert result["suggestions"][0]["name"] == "KYLE O'REILLY"
    assert result["rosterScrapedAt"] == "2026-12-01T00:00:00Z"


def test_similar_existing_wrestlers_including_removed(site, now):
    result = suggest("Aron Solo", ROSTER, site)
    assert [e["id"] for e in result["existing"]] == ["w_aaron"]
    ops.remove_wrestler(site, "w_aaron", "Aaron Solo", "me", now)
    result = suggest("Aaron Solo", ROSTER, site)
    assert result["existing"][0]["removed"] is True


def test_no_roster_yet(site):
    result = suggest("Anyone", None, site)
    assert result["exact"] is None and result["suggestions"] == []


def test_entry_for_prefers_confirmed_roster_name_then_aliases(site):
    willow = site.wrestler("w_willow")
    assert entry_for(willow, ROSTER)["name"] == "WILLOW"  # via alias
    aaron = site.wrestler("w_aaron")
    aaron.roster_name = "KYLE O'REILLY"
    assert entry_for(aaron, ROSTER)["name"] == "KYLE O'REILLY"
    assert entry_for(site.wrestler("w_marq"), ROSTER) is None


def test_review_queue_skips_already_decided(site):
    queue = review_queue(site, ROSTER)
    assert [q["wrestlerId"] for q in queue] == ["w_aaron", "w_willow"]
    site.wrestler("w_aaron").roster_image = "ha"  # kept or used before
    assert [q["wrestlerId"] for q in review_queue(site, ROSTER)] == ["w_willow"]
    assert review_queue(site, None) == []
