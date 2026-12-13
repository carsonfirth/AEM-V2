"""Manual line breaks in V2 move-name labels (aem.labels)."""

import pytest

from aem.errors import AdminError
from aem.labels import (check_line_breaks, edit_text, line_width_em, parse_move_text,
                        split_move_label)
from aem.model import Move


def test_typed_breaks_become_positions_in_a_one_line_name():
    name, breaks = parse_move_text("Camel Clutch +\nDual Basement Dropkicks")
    assert name == "Camel Clutch + Dual Basement Dropkicks"
    assert breaks == [14] and name[14] == " "
    assert edit_text(name, breaks) == "Camel Clutch +\nDual Basement Dropkicks"


def test_lines_are_tidied_and_blank_lines_dropped():
    assert parse_move_text("  Undisputed   Elite Trigger \r\n\n  + The Boom ") == \
        ("Undisputed Elite Trigger + The Boom", [24])
    assert parse_move_text("Spear") == ("Spear", [])
    assert parse_move_text("") == ("", [])


def test_a_break_just_before_the_brackets_is_dropped():
    name, breaks = parse_move_text("Panama Sunrise\n(to floor)")
    assert check_line_breaks(name, breaks) == []


def test_a_break_inside_the_brackets_is_refused():
    name, breaks = parse_move_text("Panama Sunrise (off\ntruss beam)")
    with pytest.raises(AdminError) as e:
        check_line_breaks(name, breaks)
    assert e.value.code == "line_break_in_brackets"


def test_breaks_before_a_bracket_line_are_kept():
    name, breaks = parse_move_text("Fireman's Carry\nPowerslam (through table)")
    assert check_line_breaks(name, breaks) == [15]
    main, sub = split_move_label(name)
    assert edit_text(main, [15]) == "Fireman's Carry\nPowerslam" and sub == "(through table)"


def test_at_most_three_lines():
    name, breaks = parse_move_text("A\nB\nC")
    assert check_line_breaks(name, breaks) == breaks
    name, breaks = parse_move_text("A\nB\nC\nD")
    with pytest.raises(AdminError) as e:
        check_line_breaks(name, breaks)
    assert e.value.code == "too_many_lines"


def test_a_line_too_wide_for_the_video_is_refused():
    fits = "Undisputed Elite Trigger Undisputed Elite"  # long, but fits at the smallest size
    name, breaks = parse_move_text(f"Short\n{fits}")
    assert check_line_breaks(name, breaks) == breaks
    wide = "WWWWWWWWWWWWWWWWWWWWWWWWWW"
    name, breaks = parse_move_text(f"Short\n{wide}")
    with pytest.raises(AdminError) as e:
        check_line_breaks(name, breaks)
    assert e.value.code == "line_too_wide" and wide in e.value.message


def test_width_uses_the_font_and_is_cautious_with_unknown_characters():
    assert line_width_em("W") > line_width_em("i") > 0
    assert line_width_em("一") >= 0.9  # not in the font: assumed wide


def test_line_breaks_round_trip_in_the_data():
    m = Move("m1", "Camel Clutch + Dual Basement Dropkicks", "c1", 2, "media/x.mp4", line_breaks=[14])
    assert m.to_dict()["lineBreaks"] == [14]
    assert Move.from_dict(m.to_dict()).line_breaks == [14]
    plain = Move("m2", "Spear", "c1", 2, "media/y.mp4")
    assert "lineBreaks" not in plain.to_dict()
    assert Move.from_dict(plain.to_dict()).line_breaks == []
