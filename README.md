# All Elite Moves

**[allelitemoves.com](https://allelitemoves.com)** is a reference library of professional wrestling moves performed in All Elite Wrestling (AEW). Each wrestler has a page of short video clips sorted into categories: finishers, signature moves, submissions, tag team moves and more.

> **Non-commercial project.** All Elite Moves is a fan-made, non-commercial project for educational and reference purposes only. It has no ads and makes no money. All media is owned by All Elite Wrestling. This project is not affiliated with or endorsed by AEW.

## How the site works

- **Static pages.** Every page is plain HTML generated ahead of time, so the site is fast and cheap to host. Visiting a page never calls a server-side API.
- **One data file.** Wrestlers, their moves, categories and tag teams live in a single data file. The pages are rendered from it with [Jinja2](https://jinja.palletsprojects.com/) templates.
- **Lazy-loaded videos.** Clips start loading only as they scroll into view, which keeps bandwidth down.
- **Search.** The search box filters wrestlers on the home page and moves on a wrestler's page; the Moves page searches every wrestler's moves at once.
- **Tag teams.** A tag-team clip is stored once for the team and shown on every member's page.
- **Move names.** In older clips the move name is part of the video. In newer clips the name is shown as text over the video.
- **Editing.** A small private editor lets the maintainers add wrestlers and moves. Each change regenerates only the pages it affects.

## Repository layout

| Path | Contents |
|---|---|
| `src/aem/` | Data model, edit operations, page rendering, and the editor's backend |
| `src/aem/templates/` | HTML templates |
| `static/` | Stylesheet, scripts and graphics |
| `tools/` | One-time tool that converted the original site to this version |
| `tests/` | Automated tests |

The `men/` and `women/` video folders are left over from the first version of the site and will be removed; videos are now stored separately from the code.

## Running the tests

```sh
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     # on macOS/Linux: .venv/bin/pip
.venv/Scripts/pip install -e .                       # makes `python -m aem` work
.venv/Scripts/python -m playwright install chromium   # for the browser tests
.venv/Scripts/python -m pytest
```

## Credits and contact

All Elite Moves is created and maintained by Carson Firth and cajunrabbit. For inquiries, see the contact details in the footer of [allelitemoves.com](https://allelitemoves.com).
