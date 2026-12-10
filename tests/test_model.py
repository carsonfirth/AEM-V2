"""The data model round-trips through JSON and rejects corrupt files."""

import json

import pytest

from aem.errors import AdminError
from aem.model import DEFAULT_CATEGORIES, Site


def test_round_trip_is_lossless(site):
    data = site.to_dict()
    again = Site.from_dict(json.loads(json.dumps(data)))
    assert again.to_dict() == data


def test_empty_site_has_the_seven_v1_categories_in_order():
    s = Site.empty()
    assert [(c.name, c.kind) for c in s.sorted_categories()] == DEFAULT_CATEGORIES
    assert sum(c.kind == "team" for c in s.categories) == 1


def test_derived_names(site):
    w = site.wrestler("w_willow")
    assert w.path == "women/Willow Nightingale"
    assert w.alt == "Willow Nightingale (Willow)"
    assert site.wrestler("w_aaron").alt == "Aaron Solo"


@pytest.mark.parametrize("mutate,message", [
    (lambda d: d.update(schemaVersion=99), "schemaVersion"),
    (lambda d: d["wrestlers"][0].update(gender="other"), "gender"),
    (lambda d: d["wrestlers"][0].update(status="retired"), "status"),
    (lambda d: d["categories"][0].update(kind="duo"), "kind"),
    (lambda d: d["wrestlers"][0]["moves"][0].update(version=3), "version"),
])
def test_corrupt_files_fail_loudly(site, mutate, message):
    data = site.to_dict()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        Site.from_dict(data)


def test_lookups_raise_404_admin_errors(site):
    for lookup in (site.wrestler, site.team, site.category):
        with pytest.raises(AdminError) as exc:
            lookup("nope")
        assert exc.value.status == 404
        assert "reload" in exc.value.message


def test_team_members_skips_missing_wrestlers(site):
    team = site.team("t_pp")
    team.member_ids.append("w_gone")
    assert [w.id for w in site.team_members(team)] == ["w_isiah", "w_marq"]


def test_admin_error_json_shape():
    err = AdminError("x", "Something failed because y.", details={"a": 1})
    assert err.to_dict() == {"error": {"code": "x", "message": "Something failed because y.",
                                       "details": {"a": 1}}}
    assert AdminError("x", "m").to_dict() == {"error": {"code": "x", "message": "m"}}
