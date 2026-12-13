"""Every admin operation, as a pure function that edits a :class:`Site` in place.

Rules for this module:

- No AWS, no I/O, no clocks: callers pass in timestamps and media keys. That
  keeps every rule here unit-testable (see tests/test_ops_*.py).
- Validate first, then mutate. If an operation raises :class:`AdminError`,
  the site must be unchanged. (The API also works on a copy and only saves
  after success, as a second line of defence.)
- Every operation returns an :class:`Effect` saying which wrestler pages need
  re-rendering, which page paths disappeared, and a one-line audit summary.

An *owner* is who a move belongs to: ``Owner("wrestler", id)`` for solo
moves, ``Owner("team", id)`` for tag-team moves.
"""

from __future__ import annotations

import math

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .errors import AdminError
from .model import (CATEGORY_KINDS, GENDERS, STATUSES, Category, Move, Removed,
                    Site, Team, Wrestler, new_id)
from .labels import check_line_breaks, parse_move_text
from .names import clean_display_name, match_key, slugify

REMOVED_RETENTION_DAYS = 30
MAX_NAME_LENGTH = 80


@dataclass(frozen=True)
class Owner:
    """Who a move belongs to: a wrestler (solo) or a team (tag team)."""

    kind: str  # "wrestler" | "team"
    id: str


@dataclass
class Effect:
    """What an operation changed, so the caller re-renders only what it must.

    Attributes:
        wrestler_ids: Wrestlers whose pages must be re-rendered.
        deleted_paths: Page folders (e.g. "men/Old Name") that no longer exist
            and should be deleted from storage.
        full_rebuild: True when every page is affected (category renames etc.).
        summary: One line for the audit log, e.g. "Renamed X to Y".
        result: Optional data returned to the admin UI (e.g. a new id).
    """

    wrestler_ids: set[str] = field(default_factory=set)
    deleted_paths: list[str] = field(default_factory=list)
    full_rebuild: bool = False
    summary: str = ""
    result: dict = field(default_factory=dict)


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------

def _require_name(raw: str, what: str) -> str:
    """Clean a typed name and reject empty, too long or symbol-only names."""
    name = clean_display_name(raw)
    if not name:
        raise AdminError("name_required", f"The {what} name is empty. Type a name.")
    if len(name) > MAX_NAME_LENGTH:
        raise AdminError("name_too_long",
                         f"The {what} name is {len(name)} characters; the limit is "
                         f"{MAX_NAME_LENGTH}.", details={"length": len(name)})
    return name


def _require_wrestler_name(raw: str) -> str:
    name = _require_name(raw, "wrestler")
    if not slugify(name):
        raise AdminError("name_unusable",
                         f"'{name}' has no letters or digits, so it can't be used "
                         "as a page address. Use the wrestler's real name.")
    return name


def _require_choice(value: str, allowed: tuple, what: str) -> str:
    if value not in allowed:
        raise AdminError(f"invalid_{what}",
                         f"'{value}' is not a valid {what}. Choose one of: "
                         f"{', '.join(map(str, allowed))}.",
                         details={"allowed": list(allowed)})
    return value


def _check_wrestler_free(site: Site, name: str, gender: str,
                         ignore_id: str | None = None) -> None:
    """Reject a name or page address that another live wrestler already uses."""
    path = f"{gender}/{slugify(name)}"
    for w in site.wrestlers:
        if w.id == ignore_id:
            continue
        if match_key(w.name) == match_key(name):
            raise AdminError("name_taken",
                             f"A wrestler named '{w.name}' already exists ({w.status}, "
                             f"{w.gender}). Use a different name or edit that wrestler.",
                             status=409, details={"wrestlerId": w.id})
        if w.path.casefold() == path.casefold():
            raise AdminError("path_taken",
                             f"'{name}' would use the page address /{path}/, which "
                             f"'{w.name}' already uses.",
                             status=409, details={"wrestlerId": w.id, "path": path})


def _set_redirects_after_move(site: Site, w: Wrestler, old_path: str) -> None:
    """After a rename or gender change, keep the old URL working.

    The old path becomes a redirect to the new one. Redirects are stored on the
    wrestler, so all old URLs point straight at the current page (no chains).
    A path that is the wrestler's current page is never also a redirect.
    """
    # Paths compare exactly: storage keys are case-sensitive, so a case-only
    # rename ("Hook" -> "HOOK") still needs the old address to redirect.
    if old_path != w.path and old_path not in w.redirects:
        w.redirects.append(old_path)
    w.redirects = [p for p in w.redirects if p != w.path]
    # Another wrestler's redirect must not shadow this wrestler's live page.
    for other in site.wrestlers:
        if other.id != w.id:
            other.redirects = [p for p in other.redirects if p != w.path]


def _members_of_team_ids(site: Site, team_ids) -> set[str]:
    ids: set[str] = set()
    for t in site.teams:
        if t.id in team_ids:
            ids.update(m for m in t.member_ids if any(w.id == m for w in site.wrestlers))
    return ids


# --------------------------------------------------------------------------
# Wrestlers
# --------------------------------------------------------------------------

def add_wrestler(site: Site, name: str, gender: str, status: str = "active",
                 picture: str | None = None, roster_name: str | None = None,
                 wrestler_id: str | None = None) -> Effect:
    """Add a wrestler. ``picture`` None means the placeholder image is shown."""
    name = _require_wrestler_name(name)
    _require_choice(gender, GENDERS, "gender")
    _require_choice(status, STATUSES, "status")
    _check_wrestler_free(site, name, gender)
    w = Wrestler(id=wrestler_id or new_id("w"), name=name, gender=gender,
                 status=status, picture=picture, roster_name=roster_name)
    site.wrestlers.append(w)
    _set_redirects_after_move(site, w, w.path)  # clears any redirect at this path
    return Effect({w.id}, summary=f"Added wrestler '{name}' ({gender}, {status})",
                  result={"wrestlerId": w.id, "path": w.path})


def rename_wrestler(site: Site, wrestler_id: str, new_name: str) -> Effect:
    """Rename a wrestler. Their page moves; the old address redirects."""
    w = site.wrestler(wrestler_id)
    new_name = _require_wrestler_name(new_name)
    if new_name == w.name:
        raise AdminError("no_change", f"'{w.name}' already has that exact name.")
    _check_wrestler_free(site, new_name, w.gender, ignore_id=w.id)
    old_name, old_path = w.name, w.path
    w.name = new_name
    _set_redirects_after_move(site, w, old_path)
    affected = {w.id} | _members_of_team_ids(site, [t.id for t in site.teams_of(w.id)])
    return Effect(affected, summary=f"Renamed wrestler '{old_name}' to '{new_name}'",
                  result={"path": w.path})


def set_gender(site: Site, wrestler_id: str, gender: str) -> Effect:
    """Move a wrestler between the Men and Women sections (their URL changes)."""
    w = site.wrestler(wrestler_id)
    _require_choice(gender, GENDERS, "gender")
    if gender == w.gender:
        raise AdminError("no_change", f"'{w.name}' is already listed under {gender}.")
    _check_wrestler_free(site, w.name, gender, ignore_id=w.id)
    old_path = w.path
    w.gender = gender
    _set_redirects_after_move(site, w, old_path)
    return Effect({w.id}, summary=f"Moved '{w.name}' to {gender}",
                  result={"path": w.path})


def set_status(site: Site, wrestler_id: str, status: str) -> Effect:
    """Switch a wrestler between the main page (active) and the Alumni page."""
    w = site.wrestler(wrestler_id)
    _require_choice(status, STATUSES, "status")
    if status == w.status:
        raise AdminError("no_change", f"'{w.name}' is already {status}.")
    w.status = status
    return Effect({w.id}, summary=f"Set '{w.name}' to {status}")


def set_aliases(site: Site, wrestler_id: str, aliases: list[str]) -> Effect:
    """Set the wrestler's other names (e.g. "Edge"). They're added to the
    picture's alt text, so the home-page search finds them; they're not shown."""
    w = site.wrestler(wrestler_id)
    cleaned = []
    for raw in aliases or []:
        alias = _require_name(raw, "alias")
        if match_key(alias) != match_key(w.name) and alias not in cleaned:
            cleaned.append(alias)
    w.aliases = cleaned
    return Effect({w.id}, summary=f"Set the other names of '{w.name}' to "
                                  f"{', '.join(cleaned) or '(none)'}")


def set_picture(site: Site, wrestler_id: str, picture: str | None,
                roster_name: str | None = None, roster_image: str | None = None) -> Effect:
    """Change the profile picture (``None`` = placeholder).

    When the picture came from the AEW roster, ``roster_name`` and
    ``roster_image`` record which roster photo it was, so the picture review
    job only asks again when the roster photo changes.
    """
    w = site.wrestler(wrestler_id)
    w.picture = picture
    if roster_name:
        w.roster_name = roster_name
    if roster_image:
        w.roster_image = roster_image
    return Effect({w.id}, summary=f"Changed the picture of '{w.name}'")


def keep_picture(site: Site, wrestler_id: str, roster_name: str, roster_image: str) -> Effect:
    """Picture review "Keep current": remember this roster photo was seen and
    declined, so the review doesn't offer it again. Pages don't change."""
    w = site.wrestler(wrestler_id)
    w.roster_name, w.roster_image = roster_name, roster_image
    return Effect(summary=f"Kept the current picture of '{w.name}'")


def remove_wrestler(site: Site, wrestler_id: str, confirm_name: str,
                    removed_by: str, now: datetime) -> Effect:
    """Remove a wrestler, keeping them restorable for 30 days.

    ``confirm_name`` must match the wrestler's name exactly (the admin types
    it) so a wrestler can't be removed by a stray click.
    """
    w = site.wrestler(wrestler_id)
    if (confirm_name or "").strip() != w.name:
        raise AdminError("confirm_name_mismatch",
                         f"You typed '{(confirm_name or '').strip()}', but the wrestler's "
                         f"name is '{w.name}'. Type the name exactly (including "
                         "capital letters) to confirm the removal.")
    team_ids = [t.id for t in site.teams_of(w.id)]
    teammates = _members_of_team_ids(site, team_ids) - {w.id}
    for t in site.teams:
        if w.id in t.member_ids:
            t.member_ids.remove(w.id)
    site.wrestlers.remove(w)
    site.removed.append(Removed(wrestler=w, team_ids=team_ids,
                                removed_at=_iso(now), removed_by=removed_by))
    return Effect(teammates, deleted_paths=[w.path, *w.redirects],
                  summary=f"Removed wrestler '{w.name}'")


def restore_wrestler(site: Site, wrestler_id: str) -> Effect:
    """Bring back a removed wrestler with their moves and team memberships."""
    entry = next((r for r in site.removed if r.wrestler.id == wrestler_id), None)
    if entry is None:
        raise AdminError("removed_not_found",
                         "That wrestler is not in the removed list. It may already "
                         "have been restored, or it was removed more than "
                         f"{REMOVED_RETENTION_DAYS} days ago.", status=404,
                         details={"id": wrestler_id})
    w = entry.wrestler
    _check_wrestler_free(site, w.name, w.gender)
    site.wrestlers.append(w)
    site.removed.remove(entry)
    restored_teams = []
    for t in site.teams:
        if t.id in entry.team_ids and w.id not in t.member_ids:
            t.member_ids.append(w.id)
            restored_teams.append(t.id)
    _set_redirects_after_move(site, w, w.path)
    affected = {w.id} | _members_of_team_ids(site, restored_teams)
    return Effect(affected, summary=f"Restored wrestler '{w.name}'",
                  result={"path": w.path})


def purge_removed(site: Site, now: datetime,
                  days: int = REMOVED_RETENTION_DAYS) -> list[str]:
    """Forget removed wrestlers older than ``days``. Returns their names."""
    cutoff = now - timedelta(days=days)
    keep, purged = [], []
    for r in site.removed:
        (purged if _parse_iso(r.removed_at) < cutoff else keep).append(r)
    site.removed = keep
    return [r.wrestler.name for r in purged]


def days_left(entry: Removed, now: datetime, days: int = REMOVED_RETENTION_DAYS) -> int:
    """Days until a removed wrestler can no longer be restored, rounded up
    (removed a minute ago -> 30; 1 hour before purge -> 1; purged -> 0)."""
    remaining = _parse_iso(entry.removed_at) + timedelta(days=days) - now
    return max(0, math.ceil(remaining.total_seconds() / 86400))


# --------------------------------------------------------------------------
# Moves
# --------------------------------------------------------------------------

def _owner_obj(site: Site, owner: Owner):
    if owner.kind == "wrestler":
        return site.wrestler(owner.id)
    if owner.kind == "team":
        return site.team(owner.id)
    raise AdminError("invalid_owner", f"Unknown move owner type '{owner.kind}'.")


def _get_move(holder, move_id: str) -> Move:
    for m in holder.moves:
        if m.id == move_id:
            return m
    raise AdminError("move_not_found",
                     f"No move with id '{move_id}' exists on '{holder.name}'. It may "
                     "have been removed by someone else; reload and try again.",
                     status=404, details={"id": move_id})


def _check_category_fits(site: Site, owner: Owner, category: Category) -> None:
    """Team categories only hold team moves, and solo categories solo moves."""
    wanted = "team" if owner.kind == "team" else "solo"
    if category.kind != wanted:
        if category.kind == "team":
            msg = (f"'{category.name}' is a tag-team category, so the move must "
                   "belong to a tag team. Choose a team for it.")
        else:
            msg = (f"'{category.name}' is a single-wrestler category, so the move "
                   "must belong to one wrestler. Choose which wrestler keeps it.")
        raise AdminError("category_kind_mismatch", msg,
                         details={"categoryKind": category.kind, "ownerKind": owner.kind})


def _affected_by_owner(site: Site, owner: Owner) -> set[str]:
    if owner.kind == "wrestler":
        return {owner.id}
    return {w.id for w in site.team_members(site.team(owner.id))}


def _require_move_name(name: str) -> str:
    return _require_name(name, "move")


def _require_move_text(raw: str, version: int) -> tuple[str, list[int]]:
    """A typed move name, maybe with line breaks (newlines) -> (name, breaks).

    Breaks only mean something for V2 (the label over the video); a V1 name
    is burned into its video, so any break there is just a space.
    """
    name, breaks = parse_move_text(raw)
    name = _require_move_name(name)
    return name, (check_line_breaks(name, breaks) if version == 2 else [])


def _same_move_name(a: str, b: str) -> bool:
    """Names that are the same apart from capitals and spacing."""
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def _performers(site: Site, owner: Owner, performer_ids: list[str] | None) -> list[str] | None:
    """Check a team move's performer list; None (everyone) if it's all members."""
    if performer_ids is None:
        return None
    if owner.kind != "team":
        raise AdminError("bad_field", "Only tag-team moves have a list of who does them.")
    team = site.team(owner.id)
    chosen = list(dict.fromkeys(performer_ids))
    strangers = [i for i in chosen if i not in team.member_ids]
    if strangers:
        raise AdminError("not_a_member", f"Only members of '{team.name}' can be chosen as doing "
                         "this move.", details={"wrestlerIds": strangers})
    if not chosen:
        raise AdminError("no_performers", f"Choose at least one member of '{team.name}' who "
                         "does this move.")
    return None if set(chosen) == set(team.member_ids) else chosen


def add_move(site: Site, owner: Owner, category_id: str, version: int, video: str,
             name: str, source_file: str | None = None,
             move_id: str | None = None, if_duplicate: str | None = None,
             performer_ids: list[str] | None = None) -> Effect:
    """Add a move. V2 moves need a name (shown over the video); V1 moves need
    one too, because it is what search and the text move list show.

    If the owner already has a move with the same name (ignoring capitals and
    spacing), the editor asks first: ``if_duplicate`` is None until it has,
    then "add" (keep both) or "replace" (the existing move gets the new video,
    type, name and category, keeping its place and id).
    """
    holder = _owner_obj(site, owner)
    category = site.category(category_id)
    _check_category_fits(site, owner, category)
    if version not in (1, 2):
        raise AdminError("invalid_version", f"Move version must be V1 or V2, not '{version}'.")
    name, breaks = _require_move_text(name, version)
    if not video:
        raise AdminError("video_required", "A move needs a video. Upload one first.")
    if if_duplicate not in (None, "add", "replace"):
        raise AdminError("bad_field", "'ifDuplicate' must be 'add' or 'replace'.")
    performers = _performers(site, owner, performer_ids)
    same = [m for m in holder.moves if _same_move_name(m.name, name)]
    if same and if_duplicate is None:
        existing = same[0]
        where = site.category(existing.category_id).name
        raise AdminError(
            "duplicate_move",
            f"'{holder.name}' already has a move called '{existing.name}' "
            f"(V{existing.version}, {where}). Replace it with this video, or add this as "
            "a second move with the same name?", status=409,
            details={"moveId": existing.id, "name": existing.name, "version": existing.version,
                     "category": where, "count": len(same)})
    if same and if_duplicate == "replace":
        move = same[0]
        old_category = site.category(move.category_id).name
        move.name, move.category_id, move.version = name, category.id, version
        move.line_breaks = breaks
        move.video, move.source_file, move.performer_ids = video, source_file, performers
        moved = f", moved from {old_category} to {category.name}" if old_category != category.name else ""
        return Effect(_affected_by_owner(site, owner),
                      summary=f"Replaced move '{name}' on '{holder.name}' with a new "
                              f"V{version} video{moved}",
                      result={"moveId": move.id, "replaced": True})
    move = Move(id=move_id or new_id("m"), name=name, category_id=category.id,
                version=version, video=video, source_file=source_file,
                performer_ids=performers, line_breaks=breaks)
    holder.moves.append(move)
    return Effect(_affected_by_owner(site, owner),
                  summary=f"Added V{version} move '{name}' to '{holder.name}' "
                          f"({category.name})",
                  result={"moveId": move.id})


def rename_move(site: Site, owner: Owner, move_id: str, new_name: str) -> Effect:
    """Rename a V2 move. V1 names are burned into the video, so they can't be."""
    holder = _owner_obj(site, owner)
    move = _get_move(holder, move_id)
    if move.version != 2:
        raise AdminError("v1_name_locked",
                         f"'{move.name}' is a V1 move: its name is part of the video "
                         "itself, so it can't be renamed here. Use 'Change to V2' to "
                         "upload a text-free video, then the name can be edited.")
    new_name, breaks = _require_move_text(new_name, 2)
    old, old_breaks = move.name, move.line_breaks
    move.name, move.line_breaks = new_name, breaks
    if old == new_name:
        if old_breaks == breaks:
            raise AdminError("no_change", f"'{new_name}' already has that name and line breaks.")
        return Effect(_affected_by_owner(site, owner),
                      summary=f"Changed the line breaks of '{new_name}' on '{holder.name}'")
    return Effect(_affected_by_owner(site, owner),
                  summary=f"Renamed move '{old}' to '{new_name}' on '{holder.name}'")


def change_move_category(site: Site, owner: Owner, move_id: str, category_id: str,
                         new_owner: Owner | None = None) -> Effect:
    """Move a move to another category.

    Within the same kind (solo->solo, team->team) the move stays where it is.
    Crossing kinds needs ``new_owner``:

    - solo -> team: the team that now performs it; the wrestler must be a member.
    - team -> solo: the member who keeps it.
    """
    holder = _owner_obj(site, owner)
    move = _get_move(holder, move_id)
    category = site.category(category_id)
    if category.id == move.category_id:
        raise AdminError("no_change", f"'{move.name}' is already in '{category.name}'.")
    target_owner = owner
    current_kind = "team" if owner.kind == "team" else "solo"
    if category.kind != current_kind:
        if new_owner is None:
            _check_category_fits(site, owner, category)  # raises the helpful message
        if category.kind == "team":
            team = site.team(new_owner.id) if new_owner.kind == "team" else None
            if team is None:
                raise AdminError("team_required", "Choose the tag team that performs this move.")
            if owner.id not in team.member_ids:
                raise AdminError("not_a_member",
                                 f"'{holder.name}' is not a member of '{team.name}'. "
                                 "Add them to the team first, or pick another team.",
                                 details={"teamId": team.id})
        else:
            if new_owner.kind != "wrestler":
                raise AdminError("wrestler_required",
                                 "Choose which wrestler keeps this move.")
            keeper = site.wrestler(new_owner.id)
            if keeper.id not in holder.member_ids:
                raise AdminError("not_a_member",
                                 f"'{keeper.name}' is not a member of '{holder.name}', so "
                                 "they can't keep this move.",
                                 details={"wrestlerId": keeper.id})
        target_owner = new_owner
    affected = _affected_by_owner(site, owner)
    if target_owner != owner:
        target = _owner_obj(site, target_owner)
        holder.moves.remove(move)
        target.moves.append(move)
        move.performer_ids = None  # a new owner: every member of the new team (or the keeper)
        affected |= _affected_by_owner(site, target_owner)
    move.category_id = category.id
    return Effect(affected, summary=f"Moved '{move.name}' to '{category.name}'",
                  result={"ownerKind": target_owner.kind, "ownerId": target_owner.id})


def upgrade_move(site: Site, owner: Owner, move_id: str, video: str, name: str) -> Effect:
    """Give a move a new text-free video and an editable name.

    For a V1 move this is "Change to V2". For a V2 move it's "Replace video"
    (e.g. a better cut); its category and team stay the same either way.
    """
    holder = _owner_obj(site, owner)
    move = _get_move(holder, move_id)
    if not video:
        raise AdminError("video_required", "This needs a new video without the name in it.")
    name, breaks = _require_move_text(name, 2)
    was_v1 = move.version == 1
    move.version, move.video, move.name = 2, video, name
    move.line_breaks = breaks
    summary = (f"Changed '{name}' on '{holder.name}' to V2" if was_v1
               else f"Replaced the video of '{name}' on '{holder.name}'")
    return Effect(_affected_by_owner(site, owner), summary=summary)


def remove_move_for_wrestler(site: Site, team_id: str, move_id: str, wrestler_id: str) -> Effect:
    """Take one member off a team move ("Remove for only this wrestler"). The
    move stays on the other members' pages; if nobody in the team does it any
    more, it's removed."""
    team = site.team(team_id)
    move = _get_move(team, move_id)
    w = site.wrestler(wrestler_id)
    if wrestler_id not in team.member_ids or not move.performed_by(wrestler_id):
        raise AdminError("not_a_performer", f"{w.name} isn't listed as doing '{move.name}'.",
                         status=409)
    performers = [i for i in (move.performer_ids or team.member_ids) if i != wrestler_id]
    affected = _affected_by_owner(site, Owner("team", team_id))
    if not [i for i in performers if i in team.member_ids]:
        team.moves.remove(move)
        return Effect(affected, summary=f"Removed move '{move.name}' from '{team.name}' "
                                        f"({w.name} was the last member doing it)",
                      result={"video": move.video, "removed": True})
    move.performer_ids = performers
    return Effect(affected, summary=f"Removed '{move.name}' from {w.name}'s page; it stays "
                                    f"on the other {team.name} members' pages",
                  result={"removed": False})


def remove_move(site: Site, owner: Owner, move_id: str) -> Effect:
    """Remove a move from its wrestler or team (every member's page for teams)."""
    holder = _owner_obj(site, owner)
    move = _get_move(holder, move_id)
    affected = _affected_by_owner(site, owner)
    holder.moves.remove(move)
    return Effect(affected, summary=f"Removed move '{move.name}' from '{holder.name}'",
                  result={"video": move.video})


# --------------------------------------------------------------------------
# Categories
# --------------------------------------------------------------------------

def _check_category_name_free(site: Site, name: str, ignore_id: str | None = None) -> None:
    for c in site.categories:
        if c.id != ignore_id and match_key(c.name) == match_key(name):
            raise AdminError("category_name_taken",
                             f"A category called '{c.name}' already exists.", status=409,
                             details={"categoryId": c.id})


def add_category(site: Site, name: str, kind: str = "solo",
                 category_id: str | None = None) -> Effect:
    """Add an (empty, so not yet visible) category at the end of the order."""
    name = _require_name(name, "category")
    _require_choice(kind, CATEGORY_KINDS, "kind")
    _check_category_name_free(site, name)
    order = max((c.order for c in site.categories), default=-1) + 1
    cat = Category(id=category_id or new_id("c"), name=name, order=order, kind=kind)
    site.categories.append(cat)
    return Effect(summary=f"Added {kind} category '{name}'", result={"categoryId": cat.id})


def rename_category(site: Site, category_id: str, new_name: str) -> Effect:
    """Rename a category everywhere (every page is re-rendered)."""
    cat = site.category(category_id)
    new_name = _require_name(new_name, "category")
    if new_name == cat.name:
        raise AdminError("no_change", f"The category is already called '{cat.name}'.")
    _check_category_name_free(site, new_name, ignore_id=cat.id)
    old = cat.name
    cat.name = new_name
    return Effect(full_rebuild=True, summary=f"Renamed category '{old}' to '{new_name}'")


def reorder_categories(site: Site, ordered_ids: list[str]) -> Effect:
    """Set the order of sections on wrestler pages. Every id must appear once."""
    current = {c.id for c in site.categories}
    if sorted(ordered_ids) != sorted(current) or len(set(ordered_ids)) != len(ordered_ids):
        raise AdminError("reorder_mismatch",
                         "The new order must list every category exactly once. The "
                         "category list may have changed; reload and try again.",
                         status=409)
    for i, cid in enumerate(ordered_ids):
        site.category(cid).order = i
    return Effect(full_rebuild=True, summary="Reordered categories")


def category_usage(site: Site, category_id: str) -> tuple[int, list[str]]:
    """(number of moves, names of wrestlers/teams) using a category."""
    count, users = 0, []
    for holder in [*site.wrestlers, *site.teams]:
        n = sum(1 for m in holder.moves if m.category_id == category_id)
        if n:
            count += n
            users.append(holder.name)
    return count, sorted(users)


def remove_category(site: Site, category_id: str) -> Effect:
    """Remove a category. Refused while any move still uses it, so no move is
    ever silently re-filed somewhere unexpected."""
    cat = site.category(category_id)
    count, users = category_usage(site, cat.id)
    if count:
        shown = ", ".join(users[:10]) + (f" and {len(users) - 10} more" if len(users) > 10 else "")
        raise AdminError("category_in_use",
                         f"{count} moves across {len(users)} wrestlers/teams still use "
                         f"'{cat.name}' ({shown}). Move or remove them first.",
                         status=409, details={"moves": count, "usedBy": users})
    site.categories.remove(cat)
    for i, c in enumerate(site.sorted_categories()):
        c.order = i
    return Effect(summary=f"Removed category '{cat.name}'")


# --------------------------------------------------------------------------
# Teams
# --------------------------------------------------------------------------

def _require_members(site: Site, member_ids: list[str]) -> list[str]:
    unique = list(dict.fromkeys(member_ids or []))
    if not unique:
        raise AdminError("members_required", "A team needs at least one wrestler on the site.")
    for wid in unique:
        site.wrestler(wid)  # raises a 404 AdminError for unknown ids
    return unique


def _require_unique_team_name(site: Site, name: str, except_id: str | None = None) -> None:
    """Two teams may not share a name. Compared like wrestler names (case, accents,
    punctuation and spacing ignored), so "The Elite" and "the elite" clash too."""
    key = match_key(name)
    for t in site.teams:
        if t.id != except_id and match_key(t.name) == key:
            members = ", ".join(w.name for w in site.team_members(t)) or "no one on the site"
            raise AdminError("team_exists",
                             f"There's already a tag team called '{t.name}' (members: "
                             f"{members}). Use that team, or give this one a different name.",
                             status=409, details={"teamId": t.id})


def add_team(site: Site, name: str, member_ids: list[str],
             team_id: str | None = None) -> Effect:
    """Create a tag team. Team names are unique (see _require_unique_team_name)."""
    name = _require_name(name, "team")
    members = _require_members(site, member_ids)
    _require_unique_team_name(site, name)
    team = Team(id=team_id or new_id("t"), name=name, member_ids=members)
    site.teams.append(team)
    return Effect(set(members), summary=f"Added team '{name}'", result={"teamId": team.id})


def rename_team(site: Site, team_id: str, new_name: str) -> Effect:
    team = site.team(team_id)
    new_name = _require_name(new_name, "team")
    _require_unique_team_name(site, new_name, except_id=team.id)  # own name: case fixes are fine
    old = team.name
    team.name = new_name
    return Effect({w.id for w in site.team_members(team)},
                  summary=f"Renamed team '{old}' to '{new_name}'")


def set_team_members(site: Site, team_id: str, member_ids: list[str]) -> Effect:
    """Replace the member list. Old and new members' pages both re-render."""
    team = site.team(team_id)
    members = _require_members(site, member_ids)
    affected = set(team.member_ids) | set(members)
    team.member_ids = members
    affected = {wid for wid in affected if any(w.id == wid for w in site.wrestlers)}
    return Effect(affected, summary=f"Changed the members of '{team.name}'")


MAX_MOVE_SUGGESTIONS = 30


def set_move_suggestions(site: Site, suggestions: list[str]) -> Effect:
    """Replace the Moves page's suggested searches, in the order given.
    Blank entries are dropped and repeats (capitals/spacing ignored) kept once."""
    if not isinstance(suggestions, list):
        raise AdminError("bad_field", "'suggestions' must be a list of searches.")
    cleaned: list[str] = []
    seen = set()
    for raw in suggestions:
        if not isinstance(raw, str):
            raise AdminError("bad_field", "Each suggestion must be text.")
        if not clean_display_name(raw):
            continue
        text = _require_name(raw, "suggestion")
        if match_key(text) not in seen:
            seen.add(match_key(text))
            cleaned.append(text)
    if len(cleaned) > MAX_MOVE_SUGGESTIONS:
        raise AdminError("too_many_suggestions",
                         f"That's {len(cleaned)} suggestions; the limit is "
                         f"{MAX_MOVE_SUGGESTIONS}, so the Moves page stays tidy.",
                         details={"count": len(cleaned)})
    site.move_suggestions = cleaned
    # Only the shared pages change, and those are always re-rendered.
    return Effect(set(), summary="Set the Moves page suggestions to "
                                 f"{', '.join(cleaned) or '(none)'}")


def merge_teams(site: Site, keep_id: str, merge_ids: list[str],
                name: str | None = None) -> Effect:
    """Fold duplicate teams (e.g. misspellings) into one.

    Every move of the ``merge_ids`` teams moves to ``keep_id``; their members
    join it; the merged teams are deleted. ``name`` optionally renames the kept
    team. Refused if two moves would end up with the same name, so nothing is
    silently lost or doubled (remove or rename one first).
    """
    keep = site.team(keep_id)
    others = [site.team(t) for t in dict.fromkeys(merge_ids) if t != keep_id]
    if not others:
        raise AdminError("bad_field", "Choose at least one other team to merge.")
    seen = {match_key(m.name): m.name for m in keep.moves}
    for t in others:
        for m in t.moves:
            k = match_key(m.name)
            if k in seen:
                raise AdminError("duplicate_move",
                                 f"Both teams have a move called '{seen[k]}'. Remove or rename "
                                 "one of them first.", status=409, details={"move": seen[k]})
            seen[k] = m.name
    affected = {w.id for t in [keep, *others] for w in site.team_members(t)}
    members = list(dict.fromkeys(wid for t in [keep, *others] for wid in t.member_ids))
    # A move done by "every member" of its old team must keep showing on those
    # members' pages only, not on everyone's in the bigger merged team.
    for t in [keep, *others]:
        if set(t.member_ids) != set(members):
            for m in t.moves:
                if m.performer_ids is None:
                    m.performer_ids = list(t.member_ids)
    keep.member_ids = members
    for t in others:
        keep.moves.extend(t.moves)
        site.teams.remove(t)
        for r in site.removed:
            if t.id in r.team_ids:
                r.team_ids[:] = list(dict.fromkeys(keep_id if x == t.id else x for x in r.team_ids))
    if name is not None:
        _require_unique_team_name(site, _require_name(name, "team"), except_id=keep.id)
        keep.name = _require_name(name, "team")
    merged = ", ".join(f"'{t.name}'" for t in others)
    return Effect(affected, summary=f"Merged {merged} into '{keep.name}'")


def remove_team(site: Site, team_id: str) -> Effect:
    """Delete a team. Refused while it still has moves."""
    team = site.team(team_id)
    if team.moves:
        raise AdminError("team_has_moves",
                         f"'{team.name}' still has {len(team.moves)} moves. Remove or "
                         "move them first, so no video disappears by accident.",
                         status=409, details={"moves": len(team.moves)})
    affected = {w.id for w in site.team_members(team)}
    site.teams.remove(team)
    for r in site.removed:
        if team.id in r.team_ids:
            r.team_ids.remove(team.id)
    return Effect(affected, summary=f"Removed team '{team.name}'")


# --------------------------------------------------------------------------
# time helpers (kept tiny so tests can pass fixed datetimes)
# --------------------------------------------------------------------------

def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
