"""The V2 data model: everything the site shows lives in one ``Site`` object.

The JSON form (``site.json`` in S3) uses camelCase keys; Python attributes use
snake_case. :func:`Site.from_dict` / :meth:`Site.to_dict` convert between them
and validate the basics, so a hand-edited or corrupted file fails loudly.

Shape (the owner guide describes it in full)::

    categories[]  id, name, order, kind ("solo" | "team")
    wrestlers[]   id, name, gender, status, picture, rosterName, redirects[], moves[]
    teams[]       id, name, memberIds[], moves[]
    removed[]     wrestler, teamIds[], removedAt, removedBy

Solo moves belong to a wrestler; tag-team moves belong to a team and appear on
every member's page.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

from .errors import AdminError
from .names import slugify

SCHEMA_VERSION = 1
GENDERS = ("men", "women")
STATUSES = ("active", "alumni")
CATEGORY_KINDS = ("solo", "team")
MOVE_VERSIONS = (1, 2)

# The seven V1 categories, in V1's order. "Tag Team Moves" is the team category.
DEFAULT_CATEGORIES = [
    ("Finishers", "solo"),
    ("Signature Moves", "solo"),
    ("Full Moveset", "solo"),
    ("Tag Team Moves", "team"),
    ("Submissions", "solo"),
    ("Super Finishers", "solo"),
    ("Variants", "solo"),
]


def new_id(prefix: str) -> str:
    """A short random id such as ``w_3f9a1c0b7d2e``. Prefix shows the kind."""
    return f"{prefix}_{secrets.token_hex(6)}"


@dataclass
class Move:
    """One move video.

    ``version`` 1: the move name is burned into the video; ``name`` comes
    from the V1 filename and is only used for search and the text move list.
    ``version`` 2: the video has no text; ``name`` is overlaid with HTML/CSS.

    ``performer_ids`` (team moves only): the members who actually do this
    move, when not all of them do. None means every member, including anyone
    who joins the team later. It may keep the id of someone who has left the
    team (harmless: only current members are shown), so that restoring a
    removed wrestler puts their team moves back too.
    """

    id: str
    name: str
    category_id: str
    version: int
    video: str  # media key, e.g. "media/<sha256>.mp4"
    source_file: str | None = None  # original V1 filename, kept for reference
    performer_ids: list[str] | None = None
    # V2 only: positions of spaces in ``name`` shown as line breaks in the
    # label over the video (chosen in the editor; see aem.labels).
    line_breaks: list[int] = field(default_factory=list)

    def performed_by(self, wrestler_id: str) -> bool:
        """For a team move: does this member do it?"""
        return self.performer_ids is None or wrestler_id in self.performer_ids

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "categoryId": self.category_id,
            "version": self.version,
            "video": self.video,
        }
        if self.source_file:
            data["sourceFile"] = self.source_file
        if self.performer_ids is not None:
            data["performerIds"] = list(self.performer_ids)
        if self.line_breaks:
            data["lineBreaks"] = list(self.line_breaks)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Move":
        move = cls(
            id=data["id"],
            name=data["name"],
            category_id=data["categoryId"],
            version=int(data["version"]),
            video=data["video"],
            source_file=data.get("sourceFile"),
            performer_ids=list(data["performerIds"]) if data.get("performerIds") is not None else None,
            line_breaks=[int(b) for b in data.get("lineBreaks", [])],
        )
        if move.version not in MOVE_VERSIONS:
            raise ValueError(f"move {move.id}: version must be 1 or 2")
        return move


@dataclass
class Category:
    """A section on wrestler pages, e.g. "Finishers". ``kind`` "team" sections
    hold team moves and are split into one subsection per tag team."""

    id: str
    name: str
    order: int
    kind: str = "solo"

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "order": self.order, "kind": self.kind}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Category":
        cat = cls(id=data["id"], name=data["name"], order=int(data["order"]),
                  kind=data.get("kind", "solo"))
        if cat.kind not in CATEGORY_KINDS:
            raise ValueError(f"category {cat.id}: kind must be solo or team")
        return cat


@dataclass
class Wrestler:
    """A wrestler. Every visible form of the name derives from ``name``, which
    is shown with its capitals exactly as typed ("MJF", "Kyle O'Reilly"):
    URL = ``<gender>/<slug>/``, and the picture's
    alt text = name plus any ``aliases`` ("Adam Copeland (Edge)"), which is
    what the home-page search matches on."""

    id: str
    name: str
    gender: str
    status: str = "active"
    picture: str | None = None  # media key; None shows the placeholder image
    roster_name: str | None = None  # name on the AEW roster, once confirmed
    roster_image: str | None = None  # hash of the roster photo last accepted/kept
    aliases: list[str] = field(default_factory=list)  # other names, searchable
    redirects: list[str] = field(default_factory=list)  # old paths -> this page
    moves: list[Move] = field(default_factory=list)  # solo moves only

    @property
    def path(self) -> str:
        """Site-relative folder of this wrestler's page, e.g. "men/Aaron Solo"."""
        return f"{self.gender}/{slugify(self.name)}"

    @property
    def alt(self) -> str:
        """Alt text for the picture: "Name (Alias, Alias)"."""
        return f"{self.name} ({', '.join(self.aliases)})" if self.aliases else self.name

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "gender": self.gender,
            "status": self.status,
            "picture": self.picture,
            "rosterName": self.roster_name,
            "rosterImage": self.roster_image,
            "aliases": list(self.aliases),
            "redirects": list(self.redirects),
            "moves": [m.to_dict() for m in self.moves],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Wrestler":
        w = cls(
            id=data["id"],
            name=data["name"],
            gender=data["gender"],
            status=data.get("status", "active"),
            picture=data.get("picture"),
            roster_name=data.get("rosterName"),
            roster_image=data.get("rosterImage"),
            aliases=list(data.get("aliases", [])),
            redirects=list(data.get("redirects", [])),
            moves=[Move.from_dict(m) for m in data.get("moves", [])],
        )
        if w.gender not in GENDERS:
            raise ValueError(f"wrestler {w.id}: gender must be men or women")
        if w.status not in STATUSES:
            raise ValueError(f"wrestler {w.id}: status must be active or alumni")
        return w


@dataclass
class Team:
    """A tag team (or trio, etc.). Its moves show on every member's page."""

    id: str
    name: str
    member_ids: list[str] = field(default_factory=list)
    moves: list[Move] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "memberIds": list(self.member_ids),
            "moves": [m.to_dict() for m in self.moves],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Team":
        return cls(
            id=data["id"],
            name=data["name"],
            member_ids=list(data.get("memberIds", [])),
            moves=[Move.from_dict(m) for m in data.get("moves", [])],
        )


@dataclass
class Removed:
    """A removed wrestler kept for 30 days so "Restore wrestler" can undo it."""

    wrestler: Wrestler
    team_ids: list[str]
    removed_at: str  # ISO-8601 UTC timestamp
    removed_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "wrestler": self.wrestler.to_dict(),
            "teamIds": list(self.team_ids),
            "removedAt": self.removed_at,
            "removedBy": self.removed_by,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Removed":
        return cls(
            wrestler=Wrestler.from_dict(data["wrestler"]),
            team_ids=list(data.get("teamIds", [])),
            removed_at=data["removedAt"],
            removed_by=data.get("removedBy", ""),
        )


@dataclass
class Site:
    """The whole site. Lookup helpers raise :class:`AdminError` (404) when an
    id no longer exists, which is what the admin user should see."""

    categories: list[Category] = field(default_factory=list)
    wrestlers: list[Wrestler] = field(default_factory=list)
    teams: list[Team] = field(default_factory=list)
    removed: list[Removed] = field(default_factory=list)
    # Searches offered as one-click chips on the Moves page ("Brainbuster").
    move_suggestions: list[str] = field(default_factory=list)

    # ---- construction -------------------------------------------------
    @classmethod
    def empty(cls) -> "Site":
        """A site with no wrestlers and the seven V1 categories."""
        cats = [
            Category(id=f"c_{slugify(name).lower().replace(' ', '-')}", name=name,
                     order=i, kind=kind)
            for i, (name, kind) in enumerate(DEFAULT_CATEGORIES)
        ]
        return cls(categories=cats)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "categories": [c.to_dict() for c in self.sorted_categories()],
            "wrestlers": [w.to_dict() for w in self.wrestlers],
            "teams": [t.to_dict() for t in self.teams],
            "removed": [r.to_dict() for r in self.removed],
            "moveSuggestions": list(self.move_suggestions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Site":
        version = data.get("schemaVersion")
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"site.json schemaVersion is {version!r}; this code reads {SCHEMA_VERSION}"
            )
        return cls(
            categories=[Category.from_dict(c) for c in data.get("categories", [])],
            wrestlers=[Wrestler.from_dict(w) for w in data.get("wrestlers", [])],
            teams=[Team.from_dict(t) for t in data.get("teams", [])],
            removed=[Removed.from_dict(r) for r in data.get("removed", [])],
            move_suggestions=[str(s) for s in data.get("moveSuggestions", [])],
        )

    # ---- lookups ------------------------------------------------------
    def sorted_categories(self) -> list[Category]:
        return sorted(self.categories, key=lambda c: (c.order, c.name))

    def wrestler(self, wrestler_id: str) -> Wrestler:
        for w in self.wrestlers:
            if w.id == wrestler_id:
                return w
        raise AdminError("wrestler_not_found",
                         f"No wrestler with id '{wrestler_id}' exists. They may have "
                         "been removed by someone else; reload and try again.",
                         status=404, details={"id": wrestler_id})

    def team(self, team_id: str) -> Team:
        for t in self.teams:
            if t.id == team_id:
                return t
        raise AdminError("team_not_found",
                         f"No team with id '{team_id}' exists. It may have been "
                         "deleted by someone else; reload and try again.",
                         status=404, details={"id": team_id})

    def category(self, category_id: str) -> Category:
        for c in self.categories:
            if c.id == category_id:
                return c
        raise AdminError("category_not_found",
                         f"No category with id '{category_id}' exists. It may have "
                         "been removed; reload and try again.",
                         status=404, details={"id": category_id})

    def teams_of(self, wrestler_id: str) -> list[Team]:
        """Teams that list this wrestler as a member."""
        return [t for t in self.teams if wrestler_id in t.member_ids]

    def team_members(self, team: Team) -> list[Wrestler]:
        """The team's members that currently exist (removed ones are skipped)."""
        by_id = {w.id: w for w in self.wrestlers}
        return [by_id[m] for m in team.member_ids if m in by_id]
