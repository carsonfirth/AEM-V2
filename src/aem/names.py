"""Name rules shared by rendering, operations, migration and roster matching.

V1 derived names in several inconsistent places (folder names, alt text,
nameplates, picture filenames). V2 stores exactly one display name per
wrestler and derives everything else from it with the functions here.
"""

from __future__ import annotations

import re
import unicodedata

# Characters allowed to survive into a URL path segment. Everything else
# becomes a space, which matches V1's habit ("Kyle O'Reilly" -> "Kyle O Reilly").
_SLUG_UNSAFE = re.compile(r"[^A-Za-z0-9 \-]+")
_SPACES = re.compile(r"\s+")


def fold_accents(text: str) -> str:
    """Strip accents: "Topé" -> "Tope", "Día" -> "Dia"."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def clean_display_name(name: str) -> str:
    """Normalise whitespace in a user-typed name without changing its spelling."""
    return _SPACES.sub(" ", unicodedata.normalize("NFC", name or "")).strip()


def slugify(name: str) -> str:
    """The URL path segment for a wrestler name.

    Accents are folded, any character other than letters, digits, spaces and
    hyphens becomes a space, and runs of spaces collapse. Case is kept so
    existing V1 URLs such as ``men/Aaron Solo/`` stay identical.

    Returns an empty string if nothing usable is left; callers must treat
    that as an invalid name.
    """
    ascii_name = fold_accents(name)
    return _SPACES.sub(" ", _SLUG_UNSAFE.sub(" ", ascii_name)).strip()


def sort_key(text: str) -> tuple[str, str]:
    """Alphabetical order that ignores case and accents, with a stable tiebreak."""
    return (fold_accents(text).casefold(), text)


def match_key(name: str) -> str:
    """Aggressive normalisation for *matching* names, never for display.

    Used to compare a typed name with roster names and existing wrestlers:
    "MR. BRODIE LEE", "Brodie Lee" and "brodie-lee" all produce "brodie lee".
    """
    text = fold_accents(name).casefold()
    text = re.sub(r"^(mr|mrs|ms|miss|dr|the)\.?\s+", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return text.strip()


def move_name_from_filename(filename: str) -> str:
    """V1 rule: the move name is everything after the first "- ", minus ".mp4".

    "AR Fox - 450 Splash.mp4" -> "450 Splash". Files written without the space
    before the dash ("Julia Hart- Standing Sliced Bread.mp4") work too. A file
    with no separator keeps its whole stem as the name.
    """
    stem = re.sub(r"\.mp4$", "", filename, flags=re.IGNORECASE)
    if "- " in stem:
        return stem.split("- ", 1)[1].strip()
    return stem.strip()


def filename_prefix(filename: str) -> str | None:
    """The part of a V1 filename before the first "- " (who performs the move).

    "Private Party - Extreme Combination.mp4" -> "Private Party".
    Returns None when the filename has no separator.
    """
    stem = re.sub(r"\.mp4$", "", filename, flags=re.IGNORECASE)
    if "- " not in stem:
        return None
    return stem.split("- ", 1)[0].strip()


def anchor_id(text: str) -> str:
    """A valid HTML id for a section heading: "Signature Moves" -> "signature-moves"."""
    slug = re.sub(r"[^a-z0-9]+", "-", fold_accents(text).casefold()).strip("-")
    return slug or "section"
