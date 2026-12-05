#!/usr/bin/env python3
"""Add the author (Commons "Artist" field) and licence to the winners and top-viewed pictures already stored
in data/<year>.json, so you do not have to re-run a whole year.

    py scripts/add_authors.py --data-dir docs/data
    py scripts/build_trends.py --data-dir docs/data

New runs of fetch_snapshot.py write the same fields themselves. One small request per 50 pictures.
"""
import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_snapshot import clean_author  # noqa: E402

API = "https://commons.wikimedia.org/w/api.php"
UA = "WLA-impact-dashboard/1.0 (author helper; contact: Wiki In Africa)"


def fetch_metadata(titles: list) -> dict:
    out = {}
    for i in range(0, len(titles), 50):
        batch = titles[i:i + 50]
        params = {"action": "query", "prop": "imageinfo", "iiprop": "extmetadata", "format": "json",
                  "iiextmetadatafilter": "LicenseShortName|Artist", "titles": "|".join(batch)}
        req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
        for page in data.get("query", {}).get("pages", {}).values():
            meta = ((page.get("imageinfo") or [{}])[0].get("extmetadata")) or {}
            rec = {}
            if (meta.get("LicenseShortName") or {}).get("value"):
                rec["license"] = meta["LicenseShortName"]["value"]
            author = clean_author((meta.get("Artist") or {}).get("value"))
            if author:
                rec["author"] = author
            if rec:
                out[page["title"]] = rec
    return out


def patch_file(path: Path, fetch=fetch_metadata, write=True) -> tuple:
    data = json.loads(path.read_text(encoding="utf-8"))
    groups = [data.get(k) or [] for k in ("winners", "top_viewed", "top_viewed_useful")]
    titles = sorted({e["title"] for g in groups for e in g if e.get("title")})
    meta = fetch(titles) if titles else {}
    done = 0
    for g in groups:
        for e in g:
            m = meta.get(e.get("title")) or {}
            if m.get("author"):
                e["author"] = m["author"]
                done += 1
            if m.get("license") and (not e.get("license") or e.get("license") == "Unknown"):
                e["license"] = m["license"]
    if write:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return int(data["year"]), len(titles), done


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default="docs/data")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    files = sorted(Path(args.data_dir).glob("[0-9][0-9][0-9][0-9].json"))
    if not files:
        sys.exit(f"no <year>.json files in {args.data_dir}")
    for f in files:
        try:
            year, n, done = patch_file(f, write=not args.dry_run)
        except Exception as e:
            print(f"[{f.stem}] skipped: {e}", file=sys.stderr)
            continue
        print(f"[{year}] {n} pictures looked up, {done} author entries set{' (dry run)' if args.dry_run else ''}")


if __name__ == "__main__":
    main()
