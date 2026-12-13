"""Move, category and team operations."""

import pytest

from aem import ops
from aem.ops import Owner
from helpers import fails

AARON = Owner("wrestler", "w_aaron")
TEAM = Owner("team", "t_pp")


def media(n):
    return f"media/{n:064x}.mp4"


# ---- moves ---------------------------------------------------------------------

def test_add_v1_and_v2_moves(site, cats):
    eff = ops.add_move(site, AARON, cats["Submissions"], 2, media(9), "  Rope   Choke ")
    move = next(m for m in site.wrestler("w_aaron").moves if m.id == eff.result["moveId"])
    assert (move.name, move.version) == ("Rope Choke", 2)
    assert eff.wrestler_ids == {"w_aaron"}


def test_add_team_move_affects_all_members(site, cats):
    eff = ops.add_move(site, TEAM, cats["Tag Team Moves"], 2, media(9), "Assisted Senton")
    assert eff.wrestler_ids == {"w_isiah", "w_marq"}


@pytest.mark.parametrize("owner,cat,code", [
    (AARON, "Tag Team Moves", "category_kind_mismatch"),  # solo move into team category
    (TEAM, "Finishers", "category_kind_mismatch"),        # team move into solo category
])
def test_category_kind_must_match_owner(site, cats, owner, cat, code):
    err = fails(site, code, ops.add_move, owner, cats[cat], 2, media(9), "X")
    assert "Choose" in err.message


def test_add_move_validation(site, cats):
    fails(site, "invalid_version", ops.add_move, AARON, cats["Finishers"], 3, media(9), "X")
    fails(site, "name_required", ops.add_move, AARON, cats["Finishers"], 2, media(9), " ")
    fails(site, "video_required", ops.add_move, AARON, cats["Finishers"], 2, "", "X")
    fails(site, "category_not_found", ops.add_move, AARON, "c_nope", 2, media(9), "X")
    fails(site, "team_not_found", ops.add_move, Owner("team", "t_x"), cats["Finishers"], 2, media(9), "X")
    fails(site, "invalid_owner", ops.add_move, Owner("bogus", "x"), cats["Finishers"], 2, media(9), "X")


def test_rename_only_v2_moves(site):
    err = fails(site, "v1_name_locked", ops.rename_move, AARON, "m_a1", "New")
    assert "Change to V2" in err.message
    willow = Owner("wrestler", "w_willow")
    ops.rename_move(site, willow, "m_w1", "Doctor Bomb")
    assert site.wrestler("w_willow").moves[0].name == "Doctor Bomb"
    fails(site, "move_not_found", ops.rename_move, willow, "m_nope", "X")


def test_upgrade_to_v2_replaces_video_and_name(site):
    ops.upgrade_move(site, AARON, "m_a1", media(99), "Double Underhook Facebuster (V2)")
    m = site.wrestler("w_aaron").moves[0]
    assert (m.version, m.video, m.name) == (2, media(99), "Double Underhook Facebuster (V2)")
    fails(site, "video_required", ops.upgrade_move, AARON, "m_a2", "", "X")


def test_replace_video_of_v2_move_keeps_category(site, cats):
    eff = ops.upgrade_move(site, Owner("wrestler", "w_willow"), "m_w1", media(98), "Doctor Bomb")
    m = site.wrestler("w_willow").moves[0]
    assert (m.version, m.video, m.name, m.category_id) == (2, media(98), "Doctor Bomb", cats["Full Moveset"])
    assert eff.summary.startswith("Replaced the video")


def test_upgrade_team_move_changes_every_members_page(site):
    eff = ops.upgrade_move(site, TEAM, "m_t1", media(77), "Silly String")
    assert eff.wrestler_ids == {"w_isiah", "w_marq"}


def test_change_category_same_kind(site, cats):
    ops.change_move_category(site, AARON, "m_a1", cats["Variants"])
    assert site.wrestler("w_aaron").moves[0].category_id == cats["Variants"]
    fails(site, "no_change", ops.change_move_category, AARON, "m_a1", cats["Variants"])


def test_change_category_solo_to_team_needs_a_team_the_wrestler_is_in(site, cats):
    isiah = Owner("wrestler", "w_isiah")
    fails(site, "category_kind_mismatch", ops.change_move_category, isiah, "m_i1",
          cats["Tag Team Moves"])
    ops.add_team(site, "Other Team", ["w_aaron"], team_id="t_other")
    fails(site, "not_a_member", ops.change_move_category, isiah, "m_i1",
          cats["Tag Team Moves"], Owner("team", "t_other"))
    eff = ops.change_move_category(site, isiah, "m_i1", cats["Tag Team Moves"], TEAM)
    assert eff.wrestler_ids == {"w_isiah", "w_marq"}
    assert [m.id for m in site.team("t_pp").moves] == ["m_t1", "m_i1"]
    assert site.wrestler("w_isiah").moves == []


def test_change_category_team_to_solo_needs_a_member(site, cats):
    fails(site, "wrestler_required", ops.change_move_category, TEAM, "m_t1",
          cats["Finishers"], Owner("team", "t_pp"))
    fails(site, "not_a_member", ops.change_move_category, TEAM, "m_t1",
          cats["Finishers"], Owner("wrestler", "w_aaron"))
    ops.change_move_category(site, TEAM, "m_t1", cats["Finishers"], Owner("wrestler", "w_marq"))
    assert site.team("t_pp").moves == []
    assert site.wrestler("w_marq").moves[0].category_id == cats["Finishers"]


def test_remove_move_including_last_in_category(site, cats):
    eff = ops.remove_move(site, AARON, "m_a1")  # the only Finisher
    assert eff.result == {"video": media(1)}
    assert all(m.category_id != cats["Finishers"] for m in site.wrestler("w_aaron").moves)
    fails(site, "move_not_found", ops.remove_move, AARON, "m_a1")


# ---- categories -------------------------------------------------------------------

def test_category_lifecycle(site):
    eff = ops.add_category(site, "Entrances", "solo")
    cid = eff.result["categoryId"]
    assert site.category(cid).order == 7
    assert ops.rename_category(site, cid, "Entrance Moves").full_rebuild
    fails(site, "category_name_taken", ops.add_category, "entrance-moves")
    fails(site, "category_name_taken", ops.rename_category, cid, "Finishers")
    fails(site, "no_change", ops.rename_category, cid, "Entrance Moves")
    fails(site, "invalid_kind", ops.add_category, "Trios", "trio")
    ops.remove_category(site, cid)
    assert [c.order for c in site.sorted_categories()] == list(range(7))


def test_remove_category_in_use_lists_users(site, cats):
    err = fails(site, "category_in_use", ops.remove_category, cats["Finishers"])
    assert err.details == {"moves": 2, "usedBy": ["Aaron Solo", "Isiah Kassidy"]}
    assert "2 moves across 2" in err.message


def test_reorder_categories(site):
    ids = [c.id for c in site.sorted_categories()]
    eff = ops.reorder_categories(site, list(reversed(ids)))
    assert eff.full_rebuild
    assert [c.id for c in site.sorted_categories()] == list(reversed(ids))
    fails(site, "reorder_mismatch", ops.reorder_categories, ids[:-1])
    fails(site, "reorder_mismatch", ops.reorder_categories, ids[:-1] + ids[:1])


# ---- teams ---------------------------------------------------------------------------

def test_team_lifecycle(site):
    eff = ops.add_team(site, "Trio", ["w_aaron", "w_isiah", "w_marq", "w_aaron"])
    tid = eff.result["teamId"]
    assert site.team(tid).member_ids == ["w_aaron", "w_isiah", "w_marq"]  # deduped
    fails(site, "team_exists", ops.add_team, "trio", ["w_marq", "w_isiah", "w_aaron"])
    ops.rename_team(site, tid, "The Trio")
    eff = ops.set_team_members(site, tid, ["w_aaron"])
    assert eff.wrestler_ids == {"w_aaron", "w_isiah", "w_marq"}  # removed members re-render
    ops.remove_team(site, tid)


@pytest.mark.parametrize("typed", ["Private Party", "private party", "  PRIVATE   party ", "Privaté Party"])
def test_team_names_are_unique_whatever_the_members(site, typed):
    err = fails(site, "team_exists", ops.add_team, typed, ["w_aaron"])
    assert err.details == {"teamId": "t_pp"}
    assert "Private Party" in err.message and "Isiah Kassidy" in err.message


def test_renaming_a_team_onto_another_teams_name_is_refused(site):
    tid = ops.add_team(site, "Other Team", ["w_aaron"]).result["teamId"]
    fails(site, "team_exists", ops.rename_team, tid, "PRIVATE PARTY")
    assert site.team(tid).name == "Other Team"
    ops.rename_team(site, "t_pp", "PRIVATE PARTY")  # a team may change its own name's case
    assert site.team("t_pp").name == "PRIVATE PARTY"


def test_merging_misspelled_teams_moves_everything_into_one(site, cats):
    tag = cats["Tag Team Moves"]
    typo = ops.add_team(site, "Privat Party", ["w_isiah", "w_marq"]).result["teamId"]
    ops.add_move(site, Owner("team", typo), tag, 1, media(7), "Double Dropkick")
    before = len(site.team("t_pp").moves)
    eff = ops.merge_teams(site, "t_pp", [typo])
    assert [t.id for t in site.teams] == ["t_pp"]
    assert len(site.team("t_pp").moves) == before + 1
    assert all(m.performer_ids is None for m in site.team("t_pp").moves)  # same members
    assert eff.wrestler_ids == {"w_isiah", "w_marq"}
    assert "Merged 'Privat Party' into 'Private Party'" == eff.summary


def test_merging_teams_with_different_members_keeps_who_does_each_move(site, cats):
    tag = cats["Tag Team Moves"]
    other = ops.add_team(site, "Solo Party", ["w_aaron", "w_isiah"]).result["teamId"]
    ops.add_move(site, Owner("team", other), tag, 1, media(7), "Double Dropkick")
    ops.merge_teams(site, "t_pp", [other], name="The Party")
    team = site.team("t_pp")
    assert team.name == "The Party" and team.member_ids == ["w_isiah", "w_marq", "w_aaron"]
    by_name = {m.name: m.performer_ids for m in team.moves}
    assert by_name["Double Dropkick"] == ["w_aaron", "w_isiah"]
    assert all(set(p) == {"w_isiah", "w_marq"} for n, p in by_name.items() if n != "Double Dropkick")


def test_merging_teams_refuses_a_move_name_both_have(site, cats):
    tag = cats["Tag Team Moves"]
    name = site.team("t_pp").moves[0].name
    other = ops.add_team(site, "Other", ["w_isiah", "w_marq"]).result["teamId"]
    ops.add_move(site, Owner("team", other), tag, 1, media(7), name.upper())
    fails(site, "duplicate_move", ops.merge_teams, "t_pp", [other])
    fails(site, "bad_field", ops.merge_teams, "t_pp", ["t_pp"])


def test_team_validation(site):
    fails(site, "members_required", ops.add_team, "Empty", [])
    fails(site, "wrestler_not_found", ops.add_team, "Ghosts", ["w_ghost"])
    err = fails(site, "team_has_moves", ops.remove_team, "t_pp")
    assert err.details == {"moves": 1}


def test_single_member_team_is_allowed(site):
    eff = ops.add_team(site, "Aaron & Someone Not On The Site", ["w_aaron"])
    assert site.team(eff.result["teamId"]).member_ids == ["w_aaron"]


# ---- adding a move whose name the owner already has ---------------------------------

@pytest.mark.parametrize("typed", ["Corkscrew Kick", "corkscrew  KICK", " Corkscrew Kick "])
def test_same_name_asks_first(site, cats, typed):
    err = fails(site, "duplicate_move", ops.add_move, AARON, cats["Finishers"], 2, media(9), typed)
    assert err.status == 409
    assert "'Aaron Solo' already has a move called 'Corkscrew Kick' (V1, Signature Moves)" in err.message
    assert err.details == {"moveId": "m_a2", "name": "Corkscrew Kick", "version": 1,
                           "category": "Signature Moves", "count": 1}
    assert len(site.wrestler("w_aaron").moves) == 2  # nothing added


def test_similar_but_different_names_are_not_duplicates(site, cats):
    ops.add_move(site, AARON, cats["Finishers"], 2, media(9), "Corkscrew Kick (to floor)")
    assert len(site.wrestler("w_aaron").moves) == 3


def test_duplicate_add_keeps_both(site, cats):
    eff = ops.add_move(site, AARON, cats["Finishers"], 2, media(9), "Corkscrew Kick",
                       if_duplicate="add")
    names = [m.name for m in site.wrestler("w_aaron").moves]
    assert names.count("Corkscrew Kick") == 2 and eff.result["moveId"] != "m_a2"


def test_duplicate_replace_updates_the_existing_move_in_place(site, cats):
    before = [m.id for m in site.wrestler("w_aaron").moves]
    eff = ops.add_move(site, AARON, cats["Finishers"], 2, media(9), "Corkscrew kick",
                       if_duplicate="replace")
    moves = site.wrestler("w_aaron").moves
    assert [m.id for m in moves] == before  # same move, same place
    m = moves[1]
    assert (m.name, m.version, m.video, m.category_id) == ("Corkscrew kick", 2, media(9),
                                                            cats["Finishers"])
    assert eff.result == {"moveId": "m_a2", "replaced": True}
    assert eff.summary == ("Replaced move 'Corkscrew kick' on 'Aaron Solo' with a new V2 video, "
                           "moved from Signature Moves to Finishers")


def test_duplicate_check_is_per_owner(site, cats):
    # Isiah's solo "Gin & Juice" doesn't make the team's move a duplicate…
    ops.add_move(site, TEAM, cats["Tag Team Moves"], 2, media(9), "Gin & Juice")
    # …but the team's own "Silly String" does.
    fails(site, "duplicate_move", ops.add_move, TEAM, cats["Tag Team Moves"], 2, media(8),
          "Silly String")


def test_bad_if_duplicate_value(site, cats):
    fails(site, "bad_field", ops.add_move, AARON, cats["Finishers"], 2, media(9), "X",
          if_duplicate="maybe")


# ---- who does a team move (performers) -----------------------------------------

@pytest.fixture
def trio(site):
    """Private Party gets a third member, Aaron, so 'some but not all' is possible."""
    site.team("t_pp").member_ids.append("w_aaron")
    return site


def test_team_move_for_some_members(trio, cats):
    eff = ops.add_move(trio, TEAM, cats["Tag Team Moves"], 2, media(9), "Assisted Senton",
                       performer_ids=["w_isiah", "w_marq"])
    move = next(m for m in trio.team("t_pp").moves if m.id == eff.result["moveId"])
    assert move.performer_ids == ["w_isiah", "w_marq"]
    assert not move.performed_by("w_aaron") and move.performed_by("w_marq")
    assert move.to_dict()["performerIds"] == ["w_isiah", "w_marq"]


def test_all_members_ticked_means_everyone(trio, cats):
    eff = ops.add_move(trio, TEAM, cats["Tag Team Moves"], 2, media(9), "Assisted Senton",
                       performer_ids=["w_marq", "w_aaron", "w_isiah"])
    move = next(m for m in trio.team("t_pp").moves if m.id == eff.result["moveId"])
    assert move.performer_ids is None and "performerIds" not in move.to_dict()


@pytest.mark.parametrize("owner,ids,code", [
    (TEAM, [], "no_performers"),
    (TEAM, ["w_willow"], "not_a_member"),
    (AARON, ["w_aaron"], "bad_field"),
])
def test_performer_validation(trio, cats, owner, ids, code):
    cat = cats["Tag Team Moves"] if owner is TEAM else cats["Finishers"]
    fails(trio, code, ops.add_move, owner, cat, 2, media(9), "X", performer_ids=ids)


def test_remove_team_move_for_one_wrestler(trio):
    eff = ops.remove_move_for_wrestler(trio, "t_pp", "m_t1", "w_isiah")
    move = trio.team("t_pp").moves[0]
    assert move.performer_ids == ["w_marq", "w_aaron"]
    assert eff.result["removed"] is False
    assert eff.wrestler_ids == {"w_isiah", "w_marq", "w_aaron"}


def test_removing_last_performer_removes_the_move(site):
    ops.remove_move_for_wrestler(site, "t_pp", "m_t1", "w_isiah")
    assert site.team("t_pp").moves[0].performer_ids == ["w_marq"]
    eff = ops.remove_move_for_wrestler(site, "t_pp", "m_t1", "w_marq")
    assert site.team("t_pp").moves == [] and eff.result["removed"] is True


def test_remove_for_wrestler_who_does_not_do_it(site):
    ops.remove_move_for_wrestler(site, "t_pp", "m_t1", "w_isiah")
    fails(site, "not_a_performer", ops.remove_move_for_wrestler, "t_pp", "m_t1", "w_isiah")
    fails(site, "not_a_performer", ops.remove_move_for_wrestler, "t_pp", "m_t1", "w_aaron")


def test_replacing_a_duplicate_updates_performers(trio, cats):
    ops.add_move(trio, TEAM, cats["Tag Team Moves"], 2, media(9), "Silly String",
                 if_duplicate="replace", performer_ids=["w_marq"])
    assert trio.team("t_pp").moves[0].performer_ids == ["w_marq"]


def test_moving_team_move_to_another_team_resets_performers(trio, cats):
    ops.remove_move_for_wrestler(trio, "t_pp", "m_t1", "w_aaron")
    ops.change_move_category(trio, TEAM, "m_t1", cats["Finishers"],
                             new_owner=Owner("wrestler", "w_isiah"))
    move = next(m for m in trio.wrestler("w_isiah").moves if m.id == "m_t1")
    assert move.performer_ids is None


# ---- Moves page suggestions -------------------------------------------------

def test_move_suggestions_are_tidied_and_kept_in_order(site):
    eff = ops.set_move_suggestions(site, ["  Brainbuster ", "", "German   Suplex", "brainbuster", "  "])
    assert site.move_suggestions == ["Brainbuster", "German Suplex"]
    assert eff.wrestler_ids == set() and not eff.full_rebuild  # shared pages only
    ops.set_move_suggestions(site, [])
    assert site.move_suggestions == []


def test_move_suggestions_are_validated(site):
    fails(site, "bad_field", ops.set_move_suggestions, "Brainbuster")
    fails(site, "bad_field", ops.set_move_suggestions, ["Brainbuster", 3])
    fails(site, "name_too_long", ops.set_move_suggestions, ["x" * 200])
    err = fails(site, "too_many_suggestions", ops.set_move_suggestions, [f"Move {i}" for i in range(31)])
    assert err.details == {"count": 31}


# ---- line breaks in V2 names -------------------------------------------------------

def test_v2_move_keeps_typed_line_breaks(site, cats):
    eff = ops.add_move(site, AARON, cats["Finishers"], 2, media(9), "Camel Clutch +\nDual Basement Dropkicks")
    move = next(m for m in site.wrestler("w_aaron").moves if m.id == eff.result["moveId"])
    assert (move.name, move.line_breaks) == ("Camel Clutch + Dual Basement Dropkicks", [14])


def test_v1_move_ignores_line_breaks(site, cats):
    eff = ops.add_move(site, AARON, cats["Finishers"], 1, media(9), "Camel Clutch +\nDual Basement Dropkicks")
    move = next(m for m in site.wrestler("w_aaron").moves if m.id == eff.result["moveId"])
    assert (move.name, move.line_breaks) == ("Camel Clutch + Dual Basement Dropkicks", [])


def test_rename_can_change_only_the_line_breaks(site):
    willow = Owner("wrestler", "w_willow")
    ops.rename_move(site, willow, "m_w1", "Doctor\nBomb")
    move = site.wrestler("w_willow").moves[0]
    assert (move.name, move.line_breaks) == ("Doctor Bomb", [6])
    eff = ops.rename_move(site, willow, "m_w1", "Doctor Bomb")
    assert move.line_breaks == [] and "line breaks" in eff.summary
    fails(site, "no_change", ops.rename_move, willow, "m_w1", "Doctor Bomb")
    fails(site, "line_too_wide", ops.rename_move, willow, "m_w1", "Doctor\n" + "W" * 30)
    assert (move.name, move.line_breaks) == ("Doctor Bomb", [])


def test_change_to_v2_takes_line_breaks(site):
    ops.upgrade_move(site, AARON, "m_a1", media(99), "Double Underhook\nFacebuster")
    m = site.wrestler("w_aaron").moves[0]
    assert (m.name, m.line_breaks) == ("Double Underhook Facebuster", [16])
