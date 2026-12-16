#!/usr/bin/env python3
"""Add the real Commons category titles to the countries already stored in data/<year>.json.

Why: the dashboard map links each country to the Commons category holding its pictures. Snapshots made
before this feature do not carry those titles. This script asks Commons for the sub-categories of
"Category:Images from Wiki Loves Africa <year>" (one small request per year, no file crawl) and writes a
"categories" list on each country. Nothing else in the files changes.

    py scripts/add_country_categories.py --data-dir docs/data
    py scripts/add_country_categories.py --data-dir docs/data --only 2025
    py scripts/build_trends.py --data-dir docs/data

New runs of fetch_snapshot.py write the same field themselves, so this is only needed once for old files.
"""
import argparse
import json
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_snapshot import (IGNORED_INDEX_PATTERNS, canonical_country_name, clean_country_name,  # noqa: E402
                            is_special_bucket)
from add_authors import get_json  # noqa: E402  (identified User-Agent, retries on HTTP 429)

API = "https://commons.wikimedia.org/w/api.php"


def fetch_subcategories(root: str) -> list:
    titles, cont = [], None
    while True:
        params = {"action": "query", "list": "categorymembers", "cmtitle": root, "cmtype": "subcat",
                  "cmlimit": "500", "format": "json"}
        if cont:
            params["cmcontinue"] = cont
        data = get_json(API + "?" + urllib.parse.urlencode(params))
        time.sleep(1)
        titles += [m["title"] for m in data.get("query", {}).get("categorymembers", [])]
        cont = data.get("continue", {}).get("cmcontinue")
        if not cont:
            return titles


def categories_by_country(year: int, subcats: list) -> dict:
    out = {}
    for title in subcats:
        if any(p in title.lower() for p in IGNORED_INDEX_PATTERNS) or is_special_bucket(title):
            continue
        country = canonical_country_name(clean_country_name(title, year))
        out.setdefault(country, set()).add(title)
    return {k: sorted(v) for k, v in out.items()}


def patch_file(path: Path, fetch=fetch_subcategories, write=True) -> tuple:
    data = json.loads(path.read_text(encoding="utf-8"))
    year = int(data["year"])
    by_country = categories_by_country(year, fetch(f"Category:Images from Wiki Loves Africa {year}"))
    matched, missing = 0, []
    for c in data.get("countries", []):
        cats = by_country.get(c["name"])
        if cats:
            c["categories"] = cats
            matched += 1
        else:
            missing.append(c["name"])
    if write:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return year, matched, missing


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default="docs/data")
    ap.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    ap.add_argument("--only", type=int, nargs="+", help="only these years, e.g. --only 2025")
    args = ap.parse_args()
    files = sorted(p for p in Path(args.data_dir).glob("[0-9][0-9][0-9][0-9].json"))
    if args.only:
        files = [f for f in files if int(f.stem) in args.only]
    if not files:
        sys.exit(f"no <year>.json files in {args.data_dir}")
    for f in files:
        try:
            year, matched, missing = patch_file(f, write=not args.dry_run)
        except Exception as e:  # network or parse problem: report and carry on with the other years
            print(f"[{f.stem}] skipped: {e}", file=sys.stderr)
            continue
        note = f" | no category found for: {', '.join(missing)}" if missing else ""
        print(f"[{year}] {matched} countries linked{note}{' (dry run)' if args.dry_run else ''}")


if __name__ == "__main__":
    main()
