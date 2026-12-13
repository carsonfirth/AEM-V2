"""V2 move-name labels: the text drawn over a video, and manual line breaks.

A move has one ``name`` (one line, used by search, the text move list, the
Moves page and duplicate checks). For V2 moves the editor can also choose
where the label breaks onto a new line, e.g. "Camel Clutch +" / "Dual
Basement Dropkicks". Those breaks are stored apart from the name, as
character positions (``Move.line_breaks``): the position of each space in
the name that is shown as a line break instead.

In the editor the name is typed with Enter for a break; ``parse_move_text``
turns that into (name, breaks) and ``edit_text`` turns it back.

Lines broken by hand never wrap by themselves: site.js shrinks the text
until the longest line fits (down to MIN_SIZE_CQW). ``check_line_widths``
refuses a line that wouldn't fit even then, using the font's own character
widths (label_metrics.json, made by tools/make_label_metrics.py).
"""

import json
import pathlib

from .errors import AdminError
from .names import clean_display_name

MAX_MAIN_LINES = 3      # lines of the name above any (bracket line)
MIN_SIZE_CQW = 4.5      # smallest name size, % of the video's width (site.js MAIN_WRAP)
LABEL_WIDTH_CQW = 95.0  # the label spans the video less 2.5% each side (style.css)
LETTER_SPACING_EM = -0.0245  # .move-main letter-spacing (style.css)
UNKNOWN_ADVANCE_EM = 1.0    # a character the font lacks: assume a wide one

_METRICS = json.loads((pathlib.Path(__file__).with_name("label_metrics.json"))
                      .read_text(encoding="utf-8"))["advances"]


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


def parse_move_text(raw: str) -> tuple[str, list[int]]:
    """A typed name, with a newline wherever the label should break, ->
    (the one-line name, the positions of the spaces that are breaks).

    Each line is tidied like any name (spaces collapsed, ends trimmed) and
    blank lines are dropped. Breaks are not validated here: see
    ``check_line_breaks``.
    """
    lines = [clean_display_name(line) for line in (raw or "").replace("\r\n", "\n").split("\n")]
    lines = [line for line in lines if line]
    name, breaks = "", []
    for line in lines:
        if name:
            breaks.append(len(name))
            name += " "
        name += line
    return name, breaks


def edit_text(name: str, breaks: list[int]) -> str:
    """The name as typed in the editor: a newline at each break."""
    chars = list(name)
    for b in breaks:
        if 0 <= b < len(chars) and chars[b] == " ":
            chars[b] = "\n"
    return "".join(chars)


def check_line_breaks(name: str, breaks: list[int]) -> list[int]:
    """Validate a V2 name's breaks; returns the breaks to store.

    A break just before the trailing "(...)" is dropped (that part is
    already on its own line). Raises AdminError for a break inside it, more
    than MAX_MAIN_LINES lines, or a line too wide for the video.
    """
    if not breaks:
        return []
    main, sub = split_move_label(name)
    kept = []
    for b in breaks:
        if b >= len(main):
            if sub is not None and b == len(main):
                continue  # right before the brackets: they start a line anyway
            raise AdminError(
                "line_break_in_brackets",
                f"'{name}' has a line break inside '{sub}'. The bracketed part is "
                "always shown on its own smaller line; put line breaks only in the "
                "part before it.", details={"name": name})
        kept.append(b)
    if len(kept) + 1 > MAX_MAIN_LINES:
        raise AdminError(
            "too_many_lines",
            f"'{name}' has {len(kept) + 1} lines; a move name can have at most "
            f"{MAX_MAIN_LINES} ({MAX_MAIN_LINES - 1} line breaks), so it doesn't "
            "cover the video.", details={"lines": len(kept) + 1})
    check_line_widths(edit_text(main, kept).split("\n"))
    return kept


def line_width_em(line: str) -> float:
    """A line's width in em of the label font, never less than browsers draw."""
    return sum(_METRICS.get(ch, UNKNOWN_ADVANCE_EM) + LETTER_SPACING_EM for ch in line)


def check_line_widths(lines: list[str]) -> None:
    """Refuse a line that is wider than the video even at the smallest size."""
    limit = LABEL_WIDTH_CQW / MIN_SIZE_CQW
    for line in lines:
        width = line_width_em(line)
        if width > limit:
            raise AdminError(
                "line_too_wide",
                f"The line '{line}' is too long to fit across the video, even at the "
                "smallest text size. Add a line break in it, or shorten it.",
                details={"line": line, "percentOfLimit": round(100 * width / limit)})
