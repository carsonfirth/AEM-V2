"""Display tests for V2 move-name labels (the text drawn over a video).

A wrestler page full of awkward V2 names is rendered by the real renderer,
served by the dev server, and measured in headless Chromium at desktop and
phone widths. Every label must:

- stay inside its video, with a margin at the sides; at the bottom the
  font's full text box (taller than any descender) may reach the edge, as
  the V1 captions do, but not pass it;
- not overflow its own box sideways;
- be sized within the fit rules in static/site.js: the name between 4.5% and
  10.5% of the video's width, the bracket line always clearly smaller;
- keep its lines apart (the bracket line may tuck into the space under the
  name, as in V1, but its lowercase letters stay below the name's baseline),
  and cover no more than the bottom third of the video;
- use the self-hosted Noto Sans Bold.

Needs Playwright (see test_admin_ui.py); skipped when it isn't installed.
"""

import threading

import pytest

pytest.importorskip("playwright")

from aem.devserver import Server, build_app, make_handler  # noqa: E402
from aem.labels import LABEL_WIDTH_CQW, MIN_SIZE_CQW, line_width_em, parse_move_text  # noqa: E402
from aem.model import Move, Site, Wrestler  # noqa: E402
from aem.storage import _site_bytes  # noqa: E402

LONGEST = "Double Underhook Piledriver from the Top Rope onto the Steel Stairs (Ringside!!)"
WIDEST = "MMMMMM WWWWWW MMMMMM WWWWWW MMMMMM WWWWWW MMMMMM WWWWWW MMMMMM WWWWWW MMMMMM WWW"


def _at_limit() -> str:
    """A line as long as the editor allows on its own line (just under the limit)."""
    limit, line = LABEL_WIDTH_CQW / MIN_SIZE_CQW, ""
    for ch in "Dual Basement Dropkicks Elite Trigger Superkick Boom" * 2:
        if line_width_em(line + ch) > limit:
            break
        line += ch
    return line.strip()


AT_LIMIT = _at_limit()

# name -> what it exercises
NAMES = {
    "Spear": "short: one line at full size",
    "Spear (to floor)": "short with a bracket line",
    "V-Trigger (to trashcan)": "V1-style bracket line",
    "Apron One Winged Angel (to floor)": "shrinks to stay on one line",
    "Avalanche Spanish Fly from the top rope to the outside": "wraps onto two lines",
    "Avalanche Spanish Fly from the top rope (through two tables)": "two lines plus bracket line",
    "Canadian Destroyer (on the apron after a springboard from the barricade)": "long bracket line",
    LONGEST: "the 80-character limit, with brackets",
    WIDEST: "80 characters of the widest letters",
    "Superkickpartysuperkickpartysuperkickpartysuperkickparty": "one unbreakable word",
    "Spear (2x) to floor": "brackets mid-name stay inline",
    "(2x)": "only brackets: not split",
    "Doctor Bomb #2 'Topé' (über élite)": "accents and punctuation",
    "Gogogo Pyjamas Jumping Quickly": "many descenders",
    "Fireman's Carry Powerslam (through table)": "the y of Carry hangs over a tall letter below",
    "Panama Sunrise (to floor)": "nothing hangs over the bracket line",
    "Camel Clutch +\nDual Basement Dropkicks": "line break chosen in the editor",
    "Undisputed Elite Trigger\n+ The Boom": "chosen break, long first line",
    "Hanging\nGuillotine\nChoke (on the apron)": "three chosen lines and a bracket line",
    "Go\n" + AT_LIMIT: "a chosen line as long as the editor allows",
}
assert len(LONGEST) == 80 and len(WIDEST) == 80

VIEWPORTS = {
    "desktop": {"width": 1280, "height": 900},
    "phone": {"width": 390, "height": 844},
    "small-phone": {"width": 320, "height": 640},
}

MARGIN = 2  # px the text box must stay inside the video's sides and bottom


@pytest.fixture
def label_page(tmp_path):
    """Serve a site whose one wrestler has a V2 move for every name above."""
    site = Site.empty()
    finishers = next(c.id for c in site.categories if c.name == "Finishers")
    moves = [Move(f"m_{i}", *parse_move_text(typed)[:1], finishers, 2, f"media/{i:064x}.mp4",
                  line_breaks=parse_move_text(typed)[1])
             for i, typed in enumerate(NAMES)]
    site.wrestlers = [Wrestler(id="w_lt", name="Label Tester", gender="men", moves=moves)]
    data = tmp_path / "site.json"
    data.write_bytes(_site_bytes(site))
    app = build_app(tmp_path / "bucket", data)
    httpd = Server(("127.0.0.1", 0), make_handler(app, []))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/men/Label%20Tester/"
    httpd.shutdown()


# Measures every label: its box, the text's own rects, line counts and sizes.
MEASURE = """() => [...document.querySelectorAll('.move-label')].map(label => {
    const box = label.parentNode.getBoundingClientRect();
    const textRects = el => { const r = document.createRange(); r.selectNodeContents(el);
                              return [...r.getClientRects()].filter(x => x.width > 0); };
    const all = textRects(label);
    const line = el => {
        if (!el) return null;
        const cs = getComputedStyle(el);
        const lh = parseFloat(cs.lineHeight);
        const rect = el.getBoundingClientRect();
        return { size: parseFloat(cs.fontSize), lines: Math.round(rect.height / lh),
                 top: rect.top, bottom: rect.bottom,
                 overflowX: el.scrollWidth - el.clientWidth, family: cs.fontFamily };
    };
    return {
        name: label.textContent,
        manual: !!label.querySelector('.move-main.manual'),
        fitted: label.hasAttribute('data-fit'),
        width: box.width,
        box: { left: box.left, right: box.right, top: box.top, bottom: box.bottom },
        text: { left: Math.min(...all.map(r => r.left)), right: Math.max(...all.map(r => r.right)),
                top: Math.min(...all.map(r => r.top)), bottom: Math.max(...all.map(r => r.bottom)) },
        labelOverflowX: label.scrollWidth - label.clientWidth,
        main: line(label.querySelector('.move-main')),
        sub: line(label.querySelector('.move-sub')),
    };
})"""


def measure(page):
    page.wait_for_function("document.querySelectorAll('.move-label[data-fit]').length"
                           " === document.querySelectorAll('.move-label').length")
    return page.evaluate(MEASURE)


def check_label(m):
    """Every rule a label must meet. Returns a list of problems (empty = fine)."""
    problems = []
    name, box, text, w = m["name"], m["box"], m["text"], m["width"]
    if not m["fitted"]:
        problems.append("never fitted")
    if text["left"] < box["left"] + MARGIN:
        problems.append(f"text sticks out {box['left'] + MARGIN - text['left']:.1f}px on the left")
    if text["right"] > box["right"] - MARGIN:
        problems.append(f"text sticks out {text['right'] - box['right'] + MARGIN:.1f}px on the right")
    if text["bottom"] > box["bottom"] + 1:  # the text box, ~2px below the lowest ink
        problems.append(f"text sticks out {text['bottom'] - box['bottom']:.1f}px at the bottom")
    if m["labelOverflowX"] > 0 or m["main"]["overflowX"] > 0 or (m["sub"] and m["sub"]["overflowX"] > 0):
        problems.append("a line is wider than the label")
    if text["bottom"] - text["top"] > 0.36 * w:
        problems.append(f"covers {100 * (text['bottom'] - text['top']) / w:.0f}% of the video's height")

    main, sub = m["main"], m["sub"]
    cq = w / 100
    if not 4.5 * cq - 0.2 <= main["size"] <= 10.5 * cq + 0.2:
        problems.append(f"name size {main['size'] / cq:.2f}cqw is outside 4.5-10.5")
    if m["manual"]:
        if main["lines"] > 3:
            problems.append(f"chosen line breaks give {main['lines']} lines")
    elif main["lines"] > 2 and main["size"] > 4.5 * cq + 0.2:
        problems.append(f"name is {main['lines']} lines but could still shrink")
    if main["lines"] > 4:
        problems.append(f"name is {main['lines']} lines")
    if "Noto Sans" not in main["family"]:
        problems.append(f"font is {main['family']}")
    if sub:
        if sub["size"] > 0.55 * main["size"] + 0.2:
            problems.append(f"bracket line ({sub['size']:.1f}px) not smaller than name ({main['size']:.1f}px)")
        if sub["size"] < 3 * cq - 0.2:
            problems.append(f"bracket line {sub['size'] / cq:.2f}cqw is below 3")
        if sub["lines"] > 3:
            problems.append(f"bracket line is {sub['lines']} lines")
        # The tuck: at most 0.35 of the bracket line's size. Its x-height
        # starts 0.355em below its box top, and the name's baseline is above
        # the name's box bottom, so lowercase can't reach the name.
        if sub["top"] < main["bottom"] - 0.35 * sub["size"] - 0.5:
            problems.append("bracket line overlaps the name")
    return [f"{name!r}: {p}" for p in problems]


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_labels_fit_inside_their_videos(label_page, browser, viewport):
    context = browser.new_context(viewport=VIEWPORTS[viewport])
    page = context.new_page()
    page.goto(label_page)
    labels = measure(page)
    assert len(labels) == len(NAMES)  # every V2 move has a label
    problems = [p for m in labels for p in check_label(m)]
    context.close()
    assert not problems, "\n".join(problems)


def test_noto_sans_is_loaded_from_the_site(label_page, page):
    font_requests = []
    page.on("request", lambda r: font_requests.append(r.url) if ".woff2" in r.url else None)
    page.goto(label_page)
    measure(page)
    assert page.evaluate("""document.fonts.check('700 20px "Noto Sans"')""")
    assert font_requests and all("/fonts/noto-sans-700-" in u for u in font_requests)
    assert all(u.startswith(label_page.split("/men/")[0]) for u in font_requests)  # no font service


def by_name(labels):
    return {m["name"]: m for m in labels}


def test_short_names_stay_full_size_on_one_line(label_page, page):
    page.goto(label_page)
    labels = by_name(measure(page))
    spear = labels["Spear"]
    assert spear["main"]["lines"] == 1
    assert spear["main"]["size"] == pytest.approx(10.5 * spear["width"] / 100, abs=0.2)
    assert labels["Apron One Winged Angel(to floor)"]["main"]["lines"] == 1  # shrinks, doesn't wrap
    assert labels["Avalanche Spanish Fly from the top rope to the outside"]["main"]["lines"] == 2


def test_chosen_line_breaks_are_kept_and_sized_to_fit(label_page, page):
    page.goto(label_page)
    labels = by_name(measure(page))
    for typed in [n for n in NAMES if "\n" in n]:
        main_text = typed.split(" (")[0]
        m = next(v for k, v in labels.items() if k.startswith(main_text))
        assert m["manual"] and m["main"]["lines"] == main_text.count("\n") + 1, typed
    cq = labels["Camel Clutch +\nDual Basement Dropkicks"]["width"] / 100
    # As big as a wrapped name could ever be (7.5cqw), or bigger: chosen lines aren't capped.
    assert labels["Camel Clutch +\nDual Basement Dropkicks"]["main"]["size"] >= 7.5 * cq - 0.3
    at_limit = next(v for k, v in labels.items() if k.startswith("Go\n"))
    assert MIN_SIZE_CQW * cq - 0.3 <= at_limit["main"]["size"] <= (MIN_SIZE_CQW + 0.25) * cq + 0.3


def test_brackets_get_their_own_smaller_line(label_page, page):
    page.goto(label_page)
    labels = by_name(measure(page))
    v = labels["V-Trigger(to trashcan)"]
    assert v["sub"] is not None and v["sub"]["size"] < v["main"]["size"]
    assert labels["Spear (2x) to floor"]["sub"] is None  # mid-name brackets stay inline
    assert labels["(2x)"]["sub"] is None  # nothing before the brackets: not split


# Ink boxes of each letter, as the smart tuck in site.js measures them.
TAILS = """(name) => {
    const label = [...document.querySelectorAll('.move-label')].find(l => l.textContent.startsWith(name));
    const ctx = document.createElement('canvas').getContext('2d');
    const ink = el => { const t = el.firstChild, size = parseFloat(getComputedStyle(el).fontSize), out = [];
        ctx.font = '700 ' + size + 'px "Noto Sans"'; const r = document.createRange();
        for (let i = 0; i < t.length; i++) { if (/\\s/.test(t.data[i])) continue;
            r.setStart(t, i); r.setEnd(t, i + 1); const b = r.getClientRects()[0], m = ctx.measureText(t.data[i]);
            const base = b.top + m.fontBoundingBoxAscent;
            out.push({ l: b.left - m.actualBoundingBoxLeft, r: b.left + m.actualBoundingBoxRight,
                       t: base - m.actualBoundingBoxAscent, b: base + m.actualBoundingBoxDescent,
                       hangs: m.actualBoundingBoxDescent > 0.1 * size }); }
        return out; };
    const a = ink(label.querySelector('.move-main')), c = ink(label.querySelector('.move-sub'));
    let touch = false;
    for (const g of a) for (const h of c) if (g.hangs && g.r > h.l && h.r > g.l && g.b > h.t) touch = true;
    return { touch, pushed: !!label.querySelector('.move-sub').style.marginTop };
}"""


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_hanging_letters_never_touch_the_bracket_line(label_page, browser, viewport):
    """The bracket line is tucked up as in V1; where a g/j/p/q/y would touch
    a letter below, only that label's bracket line drops to clear it."""
    context = browser.new_context(viewport=VIEWPORTS[viewport])
    page = context.new_page()
    page.goto(label_page)
    measure(page)
    fire = page.evaluate(TAILS, "Fireman's Carry Powerslam")
    assert fire == {"touch": False, "pushed": True}
    assert page.evaluate(TAILS, "Panama Sunrise") == {"touch": False, "pushed": False}
    context.close()


def test_fit_holds_when_the_window_is_resized(label_page, browser):
    """Sizes are in cqw, so a label fitted at desktop width still fits on a phone."""
    context = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = context.new_page()
    page.goto(label_page)
    measure(page)
    page.set_viewport_size(VIEWPORTS["small-phone"])
    page.wait_for_timeout(100)
    problems = [p for m in page.evaluate(MEASURE) for p in check_label(m)]
    context.close()
    assert not problems, "\n".join(problems)


def test_labels_hidden_by_search_are_fitted_when_shown(label_page, page):
    """A label hidden when fitting runs has no width to measure; it must be
    fitted once search shows it again."""
    page.goto(label_page)
    measure(page)
    page.evaluate("""() => document.querySelectorAll('.move-label').forEach(l => {
        l.removeAttribute('data-fit');
        l.querySelectorAll('span').forEach(s => s.removeAttribute('style'));
    })""")
    page.fill("#searchInput", "spear")  # hides most moves
    page.evaluate("window.aemFitMoveLabels()")  # fits only the visible ones
    assert page.locator(".move-label:not([data-fit])").count() > 0
    page.fill("#searchInput", "")  # shows them all again
    problems = [p for m in measure(page) for p in check_label(m)]
    assert not problems, "\n".join(problems)
