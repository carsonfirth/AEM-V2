"""The AEW roster download (aem.roster_scrape) against a small fake roster page.

The fake page is built in the same format as the real one: Nuxt's
__NUXT_DATA__, a flat JSON list whose objects refer to other entries by
position (see roster_scrape's docstring). Nothing here touches the network.
"""

from __future__ import annotations

import json

import pytest

from aem import roster_scrape
from aem.errors import AdminError
from aem.roster import ROSTER_KEY
from aem.roster_scrape import STATUS_KEY, parse_roster, read_status, scrape
from aem.storage import LocalStore

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
CATEGORIES = [(4, "Men"), (5, "Women"), (16, "Broadcast Team"), (17, "Referees")]


def person(pid, name, cats, hidden=False, image=True):
    return {"id": pid, "name": name, "categoryIds": cats, "hidden": hidden,
            "image": f"https://img.example/{pid}" if image else None}


def nuxt_page(people, categories=CATEGORIES) -> str:
    """Encode people/categories the way Nuxt does: every value is stored once
    in a flat list and referred to by its index."""
    data: list = []

    def add(v) -> int:
        data.append(v)
        return len(data) - 1

    root = add(None)  # filled in below
    cat_refs = [add({"id": add(cid), "name": add(name)}) for cid, name in categories]
    person_refs = []
    for p in people:
        url = p["image"]
        headshot = {"id": add(p["id"] * 10), "alt": add(p["name"]), "caption": add(None),
                    "src": add(f"{url}/full.jpg" if url else None),
                    "srcset": add(f"{url}/1200.jpg 1200w,{url}/992.jpg 992w,{url}/768.jpg 768w"
                                  if url else None)}
        person_refs.append(add({
            "categoryIds": add([add(c) for c in p["categoryIds"]]),
            "firstName": add(p["name"].split()[0]),
            "headshot": add(headshot), "id": add(p["id"]), "isHidden": add(p["hidden"]),
            "name": add(p["name"]), "subtitle": add(None), "to": add(f"/roster/{p['id']}"),
        }))
    people_list = add(person_refs)
    wrapped = add(["ShallowReactive", add({"roster-wrestlers": people_list})])
    data[root] = {"data": wrapped, "categories": add(cat_refs)}
    return ('<html><body><div id="__nuxt"></div><script type="application/json" '
            f'data-nuxt-data="nuxt-app" id="__NUXT_DATA__">{json.dumps(data)}</script></body></html>')


PEOPLE = [
    person(1, "MJF", [4]),
    person(2, "Kyle O'Reilly", [4]),
    person(3, "Toni Storm", [5]),
    person(4, "VACANT", [4], hidden=True),
    person(5, "Tony Schiavone", [16]),
    person(6, "Aubrey Edwards", [17]),
    person(7, "Hook  Jr", [4]),  # double space, tidied
    person(8, "No Photo", [5], image=False),
    person(9, "Adam Copeland", []),  # on the page, in no category
]


def fake_fetch(page: str, images: dict | None = None, calls: list | None = None):
    def fetch(url: str) -> bytes:
        if calls is not None:
            calls.append(url)
        if url == roster_scrape.ROSTER_URL:
            return page.encode()
        if images and url in images:
            return images[url]
        if url.startswith("https://img.example/"):
            return JPEG + url.encode()  # a different "photo" per URL
        raise OSError(f"404 for {url}")
    return fetch


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(roster_scrape, "RETRY_DELAY", 0)


@pytest.fixture
def few(monkeypatch):
    monkeypatch.setattr(roster_scrape, "MIN_ENTRIES", 3)  # the fake page is small


# ---- parsing ----------------------------------------------------------------

def test_parse_keeps_everyone_visible_and_their_capitals():
    entries = parse_roster(nuxt_page(PEOPLE))
    assert [(e["name"], e["section"]) for e in entries] == [
        ("Adam Copeland", "other"), ("Aubrey Edwards", "other"), ("Hook Jr", "men"),
        ("Kyle O'Reilly", "men"), ("MJF", "men"), ("No Photo", "women"),
        ("Toni Storm", "women"), ("Tony Schiavone", "other")]
    # only hidden cards (VACANT) are left out; broadcast team, referees and
    # people with no category are kept, so e.g. Nigel McGuinness gets a picture


def test_parse_picks_the_768_image():
    mjf = next(e for e in parse_roster(nuxt_page(PEOPLE)) if e["name"] == "MJF")
    assert mjf["imageUrl"] == "https://img.example/1/768.jpg" and mjf["aewId"] == 1


def test_parse_without_nuxt_data_explains_the_page_changed():
    with pytest.raises(AdminError) as e:
        parse_roster("<html><body>new design</body></html>")
    assert e.value.code == "roster_page_changed" and "redesigned" in e.value.message


def test_parse_without_men_and_women_categories():
    with pytest.raises(AdminError) as e:
        parse_roster(nuxt_page(PEOPLE, categories=[(4, "Roster")]))
    assert e.value.code == "roster_page_changed" and "'Men' and 'Women'" in e.value.message


def test_parse_follows_wrapped_values():
    """Like the real page, the people list sits inside a ["ShallowReactive", i] wrapper."""
    page = nuxt_page(PEOPLE)
    data = json.loads(page.split('id="__NUXT_DATA__">')[1].split("</script>")[0])
    assert any(isinstance(v, list) and v[:1] == ["ShallowReactive"] for v in data)
    assert len(parse_roster(page)) == 8


# ---- the whole job ------------------------------------------------------------

def test_scrape_saves_roster_photos_and_status(tmp_path, few):
    store = LocalStore(tmp_path)
    roster = scrape(store, fetch=fake_fetch(nuxt_page(PEOPLE)), now=lambda: "2026-12-10T12:00:00Z")
    saved = json.loads(store.get_bytes(ROSTER_KEY))
    assert saved == roster and saved["scrapedAt"] == "2026-12-10T12:00:00Z"
    mjf = next(e for e in saved["entries"] if e["name"] == "MJF")
    assert mjf["image"] == f"roster/img/{mjf['hash']}.jpg"
    assert store.get_bytes(mjf["image"]).startswith(JPEG)
    no_photo = next(e for e in saved["entries"] if e["name"] == "No Photo")
    assert no_photo["image"] is None and no_photo["hash"] is None
    assert read_status(store) == {"state": "done", "startedAt": "2026-12-10T12:00:00Z",
                                  "finishedAt": "2026-12-10T12:00:00Z", "entries": 8}


def test_unchanged_photos_are_not_downloaded_again(tmp_path, few):
    store = LocalStore(tmp_path)
    page = nuxt_page(PEOPLE)
    scrape(store, fetch=fake_fetch(page))
    calls: list = []
    scrape(store, fetch=fake_fetch(page, calls=calls))
    assert calls == [roster_scrape.ROSTER_URL]


def test_a_changed_photo_is_downloaded(tmp_path, few):
    store = LocalStore(tmp_path)
    scrape(store, fetch=fake_fetch(nuxt_page(PEOPLE)))
    people = [person(1, "MJF", [4]) | {"image": "https://img.example/new1"}, *PEOPLE[1:]]
    roster = scrape(store, fetch=fake_fetch(nuxt_page(people)))
    mjf = next(e for e in roster["entries"] if e["name"] == "MJF")
    assert mjf["imageUrl"] == "https://img.example/new1/768.jpg"
    assert store.get_bytes(mjf["image"]).endswith(b"new1/768.jpg")


def test_png_photos_keep_their_type(tmp_path, few):
    store = LocalStore(tmp_path)
    page = nuxt_page(PEOPLE)
    roster = scrape(store, fetch=fake_fetch(page, images={"https://img.example/3/768.jpg": PNG}))
    toni = next(e for e in roster["entries"] if e["name"] == "Toni Storm")
    assert toni["image"].endswith(".png")


@pytest.mark.parametrize("breakage, code, words", [
    ("page_down", "roster_download_failed", "Couldn't download the AEW roster page"),
    ("too_few", "roster_page_changed", "lists only 8 wrestlers"),
    ("photo_down", "roster_download_failed", "Couldn't download the photo of MJF"),
    ("not_an_image", "roster_download_failed", "isn't a usable image"),
])
def test_a_failed_download_keeps_the_old_roster_and_says_why(tmp_path, monkeypatch, breakage,
                                                               code, words):
    store = LocalStore(tmp_path)
    monkeypatch.setattr(roster_scrape, "MIN_ENTRIES", 3)
    scrape(store, fetch=fake_fetch(nuxt_page(PEOPLE)))
    good = store.get_bytes(ROSTER_KEY)

    people = [person(1, "MJF", [4]) | {"image": "https://down.example/mjf"}, *PEOPLE[1:]]
    page = nuxt_page(people)
    fetch = fake_fetch(page)  # serves nothing from down.example: "photo_down"
    if breakage == "page_down":
        def fetch(url):
            raise OSError("connection refused")
    elif breakage == "too_few":
        monkeypatch.setattr(roster_scrape, "MIN_ENTRIES", 50)
    elif breakage == "not_an_image":
        fetch = fake_fetch(page, images={"https://down.example/mjf/768.jpg": b"<html>oops"})
    with pytest.raises(AdminError) as e:
        scrape(store, fetch=fetch)
    assert e.value.code == code and words in e.value.message
    assert store.get_bytes(ROSTER_KEY) == good  # previous roster kept
    status = read_status(store)
    assert status["state"] == "failed" and status["code"] == code and words in status["error"]


def test_status_is_running_while_downloading(tmp_path, few):
    store = LocalStore(tmp_path)
    seen = []

    def fetch(url):
        if url == roster_scrape.ROSTER_URL:
            seen.append(json.loads(store.get_bytes(STATUS_KEY))["state"])
        return fake_fetch(nuxt_page(PEOPLE))(url)

    scrape(store, fetch=fetch)
    assert seen == ["running"]


# ---- command line ---------------------------------------------------------------

def test_command_line(tmp_path, few, monkeypatch, capsys):
    import scrape_roster  # jobs/ is on the test path
    monkeypatch.setattr(roster_scrape, "fetch_url", fake_fetch(nuxt_page(PEOPLE)))
    monkeypatch.setattr(scrape_roster, "scrape",
                        lambda store: scrape(store, fetch=roster_scrape.fetch_url))
    assert scrape_roster.main(["--dir", str(tmp_path)]) == 0
    assert "Saved 8 roster entries (3 men, 3 other, 2 women)" in capsys.readouterr().out
    monkeypatch.setattr(roster_scrape, "MIN_ENTRIES", 50)
    assert scrape_roster.main(["--dir", str(tmp_path)]) == 1
    assert "roster_page_changed" in capsys.readouterr().err


# ---- unreliable responses ----------------------------------------------------------

def test_a_gzipped_page_is_read_even_if_not_announced(tmp_path, few):
    import gzip
    page = nuxt_page(PEOPLE)
    base = fake_fetch(page)
    fetch = lambda url: gzip.compress(page.encode()) if url == roster_scrape.ROSTER_URL else base(url)
    assert len(scrape(LocalStore(tmp_path), fetch=fetch)["entries"]) == 8


def test_one_bad_response_is_retried(tmp_path, few):
    page = nuxt_page(PEOPLE)
    base = fake_fetch(page)
    answers = [b"<html><head><title>Just a moment...</title></head></html>", page.encode()]
    fetch = lambda url: answers.pop(0) if url == roster_scrape.ROSTER_URL else base(url)
    assert len(scrape(LocalStore(tmp_path), fetch=fetch)["entries"]) == 8
    assert answers == []


def test_a_dropped_connection_is_retried(tmp_path, few):
    page = nuxt_page(PEOPLE)
    base = fake_fetch(page)
    tries = []

    def fetch(url):
        if url == roster_scrape.ROSTER_URL:
            tries.append(url)
            if len(tries) < 3:
                raise OSError("connection reset")
        return base(url)

    assert len(scrape(LocalStore(tmp_path), fetch=fetch)["entries"]) == 8
    assert len(tries) == 3


def test_persistent_bad_responses_say_what_came_back_and_save_it(tmp_path, few):
    store = LocalStore(tmp_path)
    bad = b"<html><head><title>Access denied</title></head><body>no</body></html>"
    with pytest.raises(AdminError) as e:
        scrape(store, fetch=lambda url: bad)
    msg = e.value.message
    assert e.value.code == "roster_page_changed"
    assert "Tried 3 times" in msg
    assert f"attempt 3: got {len(bad)} bytes of HTML, titled 'Access denied'" in msg
    assert "roster/debug/last-failed-page.html" in msg
    assert store.get_bytes(roster_scrape.FAILED_PAGE_KEY) == bad
    assert read_status(store)["error"] == msg  # shown in Picture review


def test_retries_wait_between_attempts(tmp_path):
    waits = []
    with pytest.raises(AdminError):
        roster_scrape.fetch_page(LocalStore(tmp_path), lambda url: b"nope", "u", sleep=waits.append)
    assert waits == [roster_scrape.RETRY_DELAY] * (roster_scrape.PAGE_ATTEMPTS - 1)
