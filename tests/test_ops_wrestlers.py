"""Wrestler operations: add, rename, gender/status, aliases, remove/restore."""

from datetime import timedelta

import pytest

from aem import ops
from helpers import fails


# ---- add --------------------------------------------------------------------

def test_add_wrestler(site):
    eff = ops.add_wrestler(site, "  Kyle   O'Reilly ", "men")
    w = site.wrestler(eff.result["wrestlerId"])
    assert w.name == "Kyle O'Reilly"
    assert w.path == "men/Kyle O Reilly"
    assert w.picture is None  # placeholder
    assert eff.wrestler_ids == {w.id}


@pytest.mark.parametrize("name,code", [
    ("", "name_required"),
    ("   ", "name_required"),
    ("!!!", "name_unusable"),
    ("x" * 81, "name_too_long"),
    ("aaron solo", "name_taken"),          # case-insensitive duplicate
    ("Aaron-Solo", "name_taken"),          # punctuation-insensitive duplicate
])
def test_add_wrestler_rejects_bad_names(site, name, code):
    fails(site, code, ops.add_wrestler, name, "men")


def test_add_wrestler_rejects_bad_choices(site):
    fails(site, "invalid_gender", ops.add_wrestler, "New Person", "other")
    fails(site, "invalid_status", ops.add_wrestler, "New Person", "men", "retired")


def test_same_name_in_other_gender_is_still_a_duplicate(site):
    err = fails(site, "name_taken", ops.add_wrestler, "Aaron Solo", "women")
    assert "already exists" in err.message


def test_path_collision_with_different_name(site):
    ops.add_wrestler(site, "Kyle O'Reilly", "men")
    # Different spelling, same page address.
    fails(site, "name_taken", ops.add_wrestler, "Kyle O Reilly", "men")


def test_new_wrestler_takes_over_a_redirect_path(site):
    ops.rename_wrestler(site, "w_aaron", "Aaron Solo Jr")
    assert "men/Aaron Solo" in site.wrestler("w_aaron").redirects
    ops.add_wrestler(site, "Aaron Solo", "men")
    assert "men/Aaron Solo" not in site.wrestler("w_aaron").redirects


# ---- rename / gender / status ------------------------------------------------

def test_rename_leaves_redirect_and_updates_teammates(site):
    eff = ops.rename_wrestler(site, "w_isiah", "Isiah Kassidy Jr")
    w = site.wrestler("w_isiah")
    assert w.path == "men/Isiah Kassidy Jr"
    assert w.redirects == ["men/Isiah Kassidy"]
    assert eff.wrestler_ids == {"w_isiah", "w_marq"}  # Marq's page shows Isiah's name


def test_repeated_renames_have_no_chains_and_renaming_back_clears(site):
    ops.rename_wrestler(site, "w_aaron", "B Name")
    ops.rename_wrestler(site, "w_aaron", "C Name")
    w = site.wrestler("w_aaron")
    assert w.redirects == ["men/Aaron Solo", "men/B Name"]  # both point at C directly
    ops.rename_wrestler(site, "w_aaron", "Aaron Solo")
    assert w.redirects == ["men/B Name", "men/C Name"]


def test_rename_errors(site):
    fails(site, "no_change", ops.rename_wrestler, "w_aaron", "Aaron Solo")
    fails(site, "name_taken", ops.rename_wrestler, "w_aaron", "marq quen")
    fails(site, "wrestler_not_found", ops.rename_wrestler, "w_nobody", "X")


def test_rename_case_only_change_is_allowed(site):
    ops.rename_wrestler(site, "w_aaron", "AARON SOLO")
    assert site.wrestler("w_aaron").redirects == ["men/Aaron Solo"]


def test_gender_change_moves_page(site):
    ops.set_gender(site, "w_aaron", "women")
    w = site.wrestler("w_aaron")
    assert w.path == "women/Aaron Solo"
    assert w.redirects == ["men/Aaron Solo"]


def test_gender_change_errors(site):
    fails(site, "no_change", ops.set_gender, "w_aaron", "men")
    fails(site, "invalid_gender", ops.set_gender, "w_aaron", "both")


def test_status_toggle(site):
    ops.set_status(site, "w_aaron", "alumni")
    assert site.wrestler("w_aaron").status == "alumni"
    fails(site, "no_change", ops.set_status, "w_aaron", "alumni")
    ops.set_status(site, "w_aaron", "active")


def test_aliases_are_cleaned_and_deduped(site):
    ops.set_aliases(site, "w_aaron", [" Solo ", "Solo", "aaron solo"])
    assert site.wrestler("w_aaron").aliases == ["Solo"]  # own name dropped
    fails(site, "name_required", ops.set_aliases, "w_aaron", [""])


# ---- remove / restore ----------------------------------------------------------

def test_remove_requires_exact_typed_name(site, now):
    fails(site, "confirm_name_mismatch", ops.remove_wrestler, "w_aaron", "aaron solo", "me", now)
    fails(site, "confirm_name_mismatch", ops.remove_wrestler, "w_aaron", "", "me", now)
    fails(site, "confirm_name_mismatch", ops.remove_wrestler, "w_aaron", None, "me", now)
    ops.remove_wrestler(site, "w_aaron", " Aaron Solo ", "me", now)  # outer spaces ok


def test_remove_then_restore_round_trips_exactly(site, now):
    before = site.to_dict()
    eff = ops.remove_wrestler(site, "w_isiah", "Isiah Kassidy", "carson", now)
    assert eff.deleted_paths == ["men/Isiah Kassidy"]
    assert eff.wrestler_ids == {"w_marq"}  # teammate page loses the partner
    assert site.team("t_pp").member_ids == ["w_marq"]
    assert site.team("t_pp").moves, "team moves stay with the team"
    entry = site.removed[0]
    assert (entry.removed_by, entry.removed_at, entry.team_ids) == (
        "carson", "2026-12-10T12:00:00Z", ["t_pp"])
    ops.restore_wrestler(site, "w_isiah")
    after = site.to_dict()
    # Order of the wrestler list may change; compare as sets of records.
    assert sorted(map(repr, after["wrestlers"])) == sorted(map(repr, before["wrestlers"]))
    assert sorted(site.team("t_pp").member_ids) == ["w_isiah", "w_marq"]
    assert after["removed"] == []


def test_remove_deletes_redirect_pages_too(site, now):
    ops.rename_wrestler(site, "w_aaron", "New Aaron")
    eff = ops.remove_wrestler(site, "w_aaron", "New Aaron", "me", now)
    assert eff.deleted_paths == ["men/New Aaron", "men/Aaron Solo"]


def test_restore_collision_and_unknown(site, now):
    ops.remove_wrestler(site, "w_aaron", "Aaron Solo", "me", now)
    ops.add_wrestler(site, "Aaron Solo", "men")
    err = fails(site, "name_taken", ops.restore_wrestler, "w_aaron")
    assert "already exists" in err.message
    fails(site, "removed_not_found", ops.restore_wrestler, "w_nobody")


def test_restore_skips_teams_deleted_meanwhile(site, now):
    ops.remove_wrestler(site, "w_isiah", "Isiah Kassidy", "me", now)
    ops.remove_move(site, ops.Owner("team", "t_pp"), "m_t1")
    ops.remove_team(site, "t_pp")
    assert site.removed[0].team_ids == []
    ops.restore_wrestler(site, "w_isiah")
    assert site.teams == []


def test_purge_after_30_days(site, now):
    ops.remove_wrestler(site, "w_aaron", "Aaron Solo", "me", now)
    assert ops.purge_removed(site, now + timedelta(days=29, hours=23)) == []
    assert ops.days_left(site.removed[0], now + timedelta(days=10)) == 20
    assert ops.days_left(site.removed[0], now + timedelta(minutes=1)) == 30
    assert ops.days_left(site.removed[0], now + timedelta(days=29, hours=23)) == 1
    assert ops.days_left(site.removed[0], now + timedelta(days=31)) == 0
    assert ops.purge_removed(site, now + timedelta(days=30, seconds=1)) == ["Aaron Solo"]
    assert site.removed == []
