"""Command line for local work: ``python -m aem <command>``.

    render   Render every page from a site.json into a folder, plus the static
             assets, so the site can be previewed locally:

                 python -m aem render --data migration-out/site.json --out build
                 python -m http.server --directory build 8000

             Videos only play if the media files are in build/media/ too
             (tools/migrate_v1.py --link-media build puts them there).

    check    Load a site.json and report basic counts (validates the file).

    serve    Run the whole system locally (pages, admin editor, API) without
             AWS; see src/aem/devserver.py:

                 python -m aem serve --data migration-out/site.json \\
                     --manifest migration-out/media-manifest.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .model import Site
from .render import RenderConfig, render_pages

REPO = Path(__file__).resolve().parents[2]


def _load(path: Path) -> Site:
    return Site.from_dict(json.loads(path.read_text("utf-8")))


def cmd_render(args: argparse.Namespace) -> int:
    site = _load(args.data)
    cfg = RenderConfig(site_url=args.site_url, ga_id=None if args.no_ga else RenderConfig.ga_id,
                       admin_prefix=args.admin_prefix,
                       admin_settings={"apiBase": "/api", "local": True})
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    pages = render_pages(site, cfg)
    for page in pages:
        target = out / page.key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(page.body)
    # Static assets: copied to the site root; admin assets under the prefix.
    shutil.copytree(REPO / "static", out, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("admin"))
    if args.admin_prefix and (REPO / "static" / "admin").is_dir():
        shutil.copytree(REPO / "static" / "admin", out / args.admin_prefix / "admin",
                        dirs_exist_ok=True)
    print(f"Rendered {len(pages)} pages into {out}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    site = _load(args.data)
    print(f"{len(site.wrestlers)} wrestlers, {len(site.teams)} teams, "
          f"{len(site.categories)} categories, {len(site.removed)} removed")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .devserver import serve

    serve(args.data, args.dir, args.port, args.media, args.reset, args.manifest)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m aem", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("render", help="render the whole site into a folder")
    r.add_argument("--data", type=Path, required=True)
    r.add_argument("--out", type=Path, default=Path("build"))
    r.add_argument("--site-url", default="https://allelitemoves.com")
    r.add_argument("--admin-prefix", default=None, help="also render admin copies here")
    r.add_argument("--no-ga", action="store_true", help="leave out Google Analytics")
    r.set_defaults(func=cmd_render)
    c = sub.add_parser("check", help="validate a site.json")
    c.add_argument("--data", type=Path, required=True)
    c.set_defaults(func=cmd_check)
    s = sub.add_parser("serve", help="run the site, admin editor and API locally")
    s.add_argument("--data", type=Path, help="site.json to start from (first run or --reset)")
    s.add_argument("--dir", type=Path, default=Path("local-site"), help="local 'bucket' folder")
    s.add_argument("--media", type=Path, action="append", default=[],
                   help="extra folder with media/<hash> files (repeatable)")
    s.add_argument("--manifest", type=Path, help="media-manifest.json from the migration "
                   "(plays the original V1 files)")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--reset", action="store_true", help="start over from --data")
    s.set_defaults(func=cmd_serve)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
