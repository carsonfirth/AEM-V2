"""Name rules: slugs keep V1 URLs, sort/match keys ignore case and accents."""

import pytest

from aem.names import (anchor_id, clean_display_name, filename_prefix, match_key,
                       move_name_from_filename, slugify, sort_key)


@pytest.mark.parametrize("name,slug", [
    ("Aaron Solo", "Aaron Solo"),              # unchanged V1 URL
    ("Kyle O'Reilly", "Kyle O Reilly"),        # apostrophe -> space, as V1 did
    ("Britt Baker D.M.D.", "Britt Baker D M D"),
    ("Fuwa-Chan", "Fuwa-Chan"),                # hyphens survive
    ("Topé Star", "Tope Star"),                # accents folded
    ("  Too   Many   Spaces ", "Too Many Spaces"),
    ("!!!", ""),                               # nothing usable -> invalid
])
def test_slugify(name, slug):
    assert slugify(name) == slug


def test_clean_display_name_keeps_spelling_but_tidies_spaces():
    assert clean_display_name("  Kyle   O'Reilly ") == "Kyle O'Reilly"
    assert clean_display_name("") == ""


def test_sort_key_ignores_case_and_accents():
    names = ["zack", "Ángel", "adam", "Bandido"]
    assert sorted(names, key=sort_key) == ["adam", "Ángel", "Bandido", "zack"]


@pytest.mark.parametrize("a,b", [
    ("MR. BRODIE LEE", "Brodie Lee"),
    ("Mercedes Moné", "MERCEDES MONE"),
    ("brodie-lee", "Brodie Lee"),
    ("The Hurricane", "Hurricane"),
])
def test_match_key_equates_spellings(a, b):
    assert match_key(a) == match_key(b)


@pytest.mark.parametrize("filename,move", [
    ("AR Fox - 450 Splash.mp4", "450 Splash"),
    ("Julia Hart- Standing Sliced Bread.mp4", "Standing Sliced Bread"),  # no space before dash
    ("El Clon - ERROR #193.mp4", "ERROR #193"),
    ("Gut Punch.mp4", "Gut Punch"),                                       # no separator
    ("A - B - C.MP4", "B - C"),                                           # only first split
])
def test_move_name_from_filename(filename, move):
    assert move_name_from_filename(filename) == move


def test_filename_prefix():
    assert filename_prefix("Private Party - Silly String.mp4") == "Private Party"
    assert filename_prefix("Nick Jackson, Kenny Omega- BTE Trigger.mp4") == "Nick Jackson, Kenny Omega"
    assert filename_prefix("Gut Punch.mp4") is None


def test_anchor_id_is_valid_html_id():
    assert anchor_id("Signature Moves") == "signature-moves"
    assert anchor_id("Tag Team Moves") == "tag-team-moves"
    assert anchor_id("!!!") == "section"
