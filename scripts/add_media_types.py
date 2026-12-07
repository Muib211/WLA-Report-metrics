#!/usr/bin/env python3
"""Add the split into images / videos / audio / other to the years already in data/<year>.json,
without re-running a whole year (no page views, no contributors: it only lists the files in each country's
Commons categories).

    py scripts/add_media_types.py --data-dir docs/data
    py scripts/build_trends.py --data-dir docs/data

It needs the category titles saved by add_country_categories.py, so run that first if you have not.
New runs of fetch_snapshot.py write the same fields themselves.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_snapshot import CommonsClient, media_type_counts, media_type_of  # noqa: E402


async def types_for_year(data: dict, concurrency: int, cache_path) -> dict:
    year = int(data["year"])
    async with aiohttp.ClientSession() as session:
        client = CommonsClient(session, concurrency=concurrency, cache_path=cache_path)
        union, per_country, first_country = set(), {}, {}
        for c in data.get("countries", []):
            cats = c.get("categories") or []
            if not cats:
                continue
            sets = await asyncio.gather(*[client.walk_files_recursive(t) for t in cats])
            files = set().union(*sets) if sets else set()
            per_country[c["name"]] = files
            for t in files:
                first_country.setdefault(t, c["name"])
            union |= files
            print(f"  {c['name']}: {len(files)} files", file=sys.stderr)

        # the most-viewed videos and audio recordings (few files, so cheap to measure)
        top_media = {}
        for kind in ("video", "audio"):
            titles = sorted(t for t in union if media_type_of(t) == kind)
            if not titles:
                continue
            views = await asyncio.gather(*[client.pageviews(t, year) for t in titles])
            ranked = sorted(zip(titles, views), key=lambda tv: tv[1], reverse=True)[:12]
            keep = [t for t, _ in ranked]
            usage = await client.globalusage_detailed_bulk(keep)
            thumbs = await client.thumbnails_bulk(keep)
            meta = await client.metadata_bulk(keep)
            items = []
            for t, v in ranked:
                m = meta.get(t) or {}
                item = {"title": t, "country": first_country.get(t, ""), "views": v, "commons_views": v, "total_views": v,
                        "used_on_count": len(usage.get(t, [])), "thumb": thumbs.get(t, "")}
                if m.get("author"):
                    item["author"] = m["author"]
                if m.get("license"):
                    item["license"] = m["license"]
                items.append(item)
            top_media[kind] = items
        client.save_cache()
        return {"countries": per_country, "all": union, "top_media": top_media}


def patch_file(path: Path, concurrency: int = 4, write: bool = True) -> tuple:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not any(c.get("categories") for c in data.get("countries", [])):
        raise SystemExit(f"{path.name}: no category titles saved. Run add_country_categories.py first.")
    cache = path.parent / ".cache" / f"{int(data['year'])}_pageviews.json"
    got = asyncio.run(types_for_year(data, concurrency, cache))
    for c in data["countries"]:
        files = got["countries"].get(c["name"])
        if files is not None:
            c["types"] = media_type_counts(files)
    data["media_types"] = media_type_counts(got["all"])
    data["top_media"] = got["top_media"]
    if write:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return int(data["year"]), data["media_types"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default="docs/data")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--only", help="a single year, e.g. 2020")
    args = ap.parse_args()
    files = sorted(Path(args.data_dir).glob("[0-9][0-9][0-9][0-9].json"))
    if args.only:
        files = [f for f in files if f.stem == args.only]
    if not files:
        sys.exit("no <year>.json files found")
    for f in files:
        year, t = patch_file(f, args.concurrency)
        print(f"[{year}] images {t['image']}, videos {t['video']}, audio {t['audio']}, other {t['other']}")


if __name__ == "__main__":
    main()