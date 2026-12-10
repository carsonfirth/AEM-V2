"""Small assertion helpers shared by the test modules."""

import pytest

from aem.errors import AdminError


def fails(site, code, fn, *args, **kwargs):
    """Assert the operation raises AdminError(code) and leaves the data unchanged."""
    before = site.to_dict()
    with pytest.raises(AdminError) as exc:
        fn(site, *args, **kwargs)
    assert exc.value.code == code, exc.value.message
    assert site.to_dict() == before, "a failed operation must not change anything"
    return exc.value
