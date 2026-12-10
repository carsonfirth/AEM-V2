"""Shared test fixtures: a small but realistic site to run operations on.

The sample site has:
- Aaron Solo (men, active) with solo moves in two categories
- Isiah Kassidy and Marq Quen (men, active) in the team "Private Party"
- Willow Nightingale (women, alumni) whose move name has special characters
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from aem import ops
from aem.model import Move, Site, Team, Wrestler
from aem.ops import Owner

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def media(n: int) -> str:
    """A fake but well-formed media key."""
    return f"media/{n:064x}.mp4"


@pytest.fixture
def site() -> Site:
    s = Site.empty()
    cat = {c.name: c.id for c in s.categories}
    s.wrestlers = [
        Wrestler(id="w_aaron", name="Aaron Solo", gender="men", picture="media/aa.jpg", moves=[
            Move("m_a1", "Double Underhook Facebuster", cat["Finishers"], 1, media(1)),
            Move("m_a2", "Corkscrew Kick", cat["Signature Moves"], 1, media(2)),
        ]),
        Wrestler(id="w_isiah", name="Isiah Kassidy", gender="men", moves=[
            Move("m_i1", "Gin & Juice", cat["Finishers"], 1, media(3)),
        ]),
        Wrestler(id="w_marq", name="Marq Quen", gender="men"),
        Wrestler(id="w_willow", name="Willow Nightingale", gender="women", status="alumni",
                 aliases=["Willow"], moves=[
                     Move("m_w1", "Doctor Bomb #2 'Topé'", cat["Full Moveset"], 2, media(4)),
                 ]),
    ]
    s.teams = [Team(id="t_pp", name="Private Party", member_ids=["w_isiah", "w_marq"], moves=[
        Move("m_t1", "Silly String", cat["Tag Team Moves"], 1, media(5)),
    ])]
    return s


@pytest.fixture
def cats(site) -> dict[str, str]:
    """Category name -> id for the sample site."""
    return {c.name: c.id for c in site.categories}


@pytest.fixture
def now() -> datetime:
    return NOW


__all__ = ["NOW", "Owner", "media", "ops"]
