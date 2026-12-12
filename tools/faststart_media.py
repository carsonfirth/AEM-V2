"""Make every stored clip fast-start (index first), then point the site at them.

    python tools/faststart_media.py rewrite --bucket NAME --function NAME [--profile PROFILE]
    python tools/faststart_media.py apply   --bucket NAME --function NAME [--profile PROFILE] [--dry-run]

``rewrite`` runs the work inside AWS: it invokes the API function once per
slice of the media folder (16 slices, in parallel). Each writes fast-start
copies under new names and records old -> new (see src/aem/maintenance.py).
Safe to run again: clips already fast-start are skipped.

``apply`` reads those records, replaces the old clip names in the site data
(one conditional save, like an editor change, plus an audit entry), then runs
a full rebuild so every page uses the new files. The old files stay in the
bucket; to undo, restore the previous data/site.json version and rebuild.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aem.maintenance import FASTSTART_MAP_PREFIX, remap_media  # noqa: E402
from aem.storage import S3Store, _parse_site, _site_bytes  # noqa: E402

SLICES = [f"media/{c}" for c in "0123456789abcdef"]


def clients(profile: str | None):
    import boto3
    from botocore.config import Config

    session = boto3.Session(profile_name=profile, region_name="us-east-2")
    lam = session.client("lambda", config=Config(read_timeout=330, retries={"max_attempts": 0}))
    s3 = session.client("s3", endpoint_url="https://s3.us-east-2.amazonaws.com")
    return lam, s3


def invoke(lam, function: str, payload: dict) -> dict:
    resp = lam.invoke(FunctionName=function, Payload=json.dumps(payload).encode())
    body = json.loads(resp["Payload"].read() or b"null")
    if resp.get("FunctionError"):
        raise RuntimeError(f"{payload}: {body}")
    return body


def rewrite(args) -> None:
    lam, _ = clients(args.profile)
    # 3 at a time: the account runs at most 10 functions at once, and the live
    # editor API must keep room (it shares that limit).
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda p: invoke(lam, args.function,
                                                 {"aemTask": "faststart-media", "prefix": p}), SLICES))
    for r in results:
        print(f"{r['prefix']}: checked {r['checked']}, rewritten {r['rewritten']}, errors {len(r['errors'])}")
        for k, e in r["errors"].items():
            print(f"    {k}: {e}")
    print(f"TOTAL checked {sum(r['checked'] for r in results)}, "
          f"rewritten {sum(r['rewritten'] for r in results)}, "
          f"errors {sum(len(r['errors']) for r in results)}")


def apply(args) -> None:
    lam, s3 = clients(args.profile)
    store = S3Store(args.bucket, client=s3)
    mapping: dict[str, str] = {}
    for key in store.list_keys(FASTSTART_MAP_PREFIX):
        mapping.update(json.loads(store.get_bytes(key))["mapping"])
    site, version = store.load_site()
    data, replaced = remap_media(json.loads(_site_bytes(site)), mapping)
    new_site = _parse_site(json.dumps(data).encode("utf-8"))
    print(f"{len(mapping)} clips have fast-start copies; {replaced} references in the site data will change.")
    if args.dry_run or not replaced:
        print("Nothing saved." if not replaced else "Dry run: nothing saved.")
        return
    new_version = store.save_site(new_site, version)  # conditional: fails if someone saved meanwhile
    now = datetime.now(timezone.utc)
    store.append_audit({"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "by": args.by,
                        "action": "tools/faststart_media.py apply",
                        "summary": f"Switched {replaced} move videos to fast-start copies "
                                   "(same video, index first: fewer requests, faster start)",
                        "result": {"version": new_version, "clips": len(mapping)}}, now)
    print(f"Saved (version {new_version}). Rebuilding every page…")
    print(invoke(lam, args.function, {"aemTask": "rebuild", "by": args.by}))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["rewrite", "apply"])
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--function", required=True, help="the API function's name")
    ap.add_argument("--profile")
    ap.add_argument("--by", default="tools/faststart_media.py")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    (rewrite if args.step == "rewrite" else apply)(args)


if __name__ == "__main__":
    main()
