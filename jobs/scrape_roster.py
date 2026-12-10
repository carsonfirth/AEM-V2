"""Download the AEW roster (names + headshots) into a store.

    python jobs/scrape_roster.py --dir local-site      # the local dev server's folder
    python jobs/scrape_roster.py --bucket NAME         # the S3 bucket, by hand (needs an AWS login)

All the work is in aem.roster_scrape; this is only the command line. Exits
non-zero, with the reason, if the download fails (the previous roster is kept).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from aem.errors import AdminError
from aem.roster_scrape import scrape


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--dir", type=Path, help="a LocalStore folder, e.g. local-site")
    where.add_argument("--bucket", help="an S3 bucket name")
    args = p.parse_args(argv)
    if args.dir:
        from aem.storage import LocalStore
        store = LocalStore(args.dir)
    else:
        from aem.storage import S3Store
        store = S3Store(args.bucket)
    try:
        roster = scrape(store)
    except AdminError as e:
        print(f"Roster download failed [{e.code}]: {e.message}", file=sys.stderr)
        return 1
    sections = {}
    for e in roster["entries"]:
        sections[e["section"]] = sections.get(e["section"], 0) + 1
    print(f"Saved {len(roster['entries'])} roster entries "
          f"({', '.join(f'{n} {s}' for s, n in sorted(sections.items()))}) at {roster['scrapedAt']}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
