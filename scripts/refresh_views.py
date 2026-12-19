#!/usr/bin/env python3
"""
refresh_views.py: refresh ONLY the page-view and file-usage figures of existing year snapshots.

Does not walk the Commons categories again. It reads the file list already stored in each
year's "sample_pool", re-measures each file's human Commons file-page views and cross-wiki usage
(same method as fetch_snapshot.py), and rewrites only these fields:

    views: sample_total_views, top_viewed, top_viewed_useful, top_media,
           views_refreshed_at, pageview_lookups_failed
    usage: usage (files used, wikis, total usages), each winner's "usage" and
           "core_usage_count", usage_refreshed_at

Everything else (countries, contributors, the list of winners, campaign dates, generated_at)
is left exactly as it was.

Safety:
  * A run that cannot measure more than --max-fail (default 0.1%) of the files leaves the year
    file untouched and exits with code 2.
  * Views are cumulative, so a new total below 98% of the stored one is treated as a bad run
    (the year file is left untouched, exit code 2). The same applies if total usages fall by
    more than 25% (usage can shrink a little when images are removed, never by that much).
  * Lookups are cached per year and per month in --cache-dir, so a rerun resumes.

Usage:
    py scripts/refresh_views.py --year 2024
    py scripts/refresh_views.py --all
    py scripts/refresh_views.py --all --concurrency 6 --cache-dir .refresh-cache
"""

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_snapshot import CommonsClient, is_core_wiki, media_type_of, summarise_usage  # noqa: E402

CHUNK = 200
TOP_N = 20
TOP_MEDIA_N = 12
MIN_TOTAL_RATIO = 0.98  # views only grow; a big drop means the run went wrong
MIN_USAGE_RATIO = 0.75  # usage can shrink a little, not by a quarter in a month


async def measure_all(client, titles, year):
    """Every title's views, using and filling the client's cache. Returns {title: views or None}."""

    async def measure(part):
        try:
            await asyncio.wait_for(asyncio.gather(*[client.pageviews(t, year) for t in part]), timeout=180)
        except asyncio.TimeoutError:
            missing = [t for t in part if f"u|{t}" not in client.cache]
            client.failed_commons.update(missing)
            print(f"  (a batch was slow: {len(missing)} of {len(part)} lookups left for the retry rounds)", file=sys.stderr)

    todo = [t for t in titles if f"u|{t}" not in client.cache]
    if len(todo) < len(titles):
        print(f"[{year}] {len(titles) - len(todo)} lookups already cached this month, {len(todo)} to go", file=sys.stderr)
    for i in range(0, len(todo), CHUNK):
        await measure(todo[i:i + CHUNK])
        client.save_cache()
        done = min(i + CHUNK, len(todo))
        if done % 2000 == 0 or done == len(todo):
            print(f"  ...{done}/{len(todo)}", file=sys.stderr)

    for round_no in range(1, 6):
        retry = sorted(t for t in client.failed_commons if f"u|{t}" not in client.cache)
        client.failed_commons.clear()
        if not retry:
            break
        print(f"[{year}] retry round {round_no}: {len(retry)} lookup(s) failed, cooling down 30s...", file=sys.stderr)
        await asyncio.sleep(30)
        for i in range(0, len(retry), CHUNK):
            await measure(retry[i:i + CHUNK])
            client.save_cache()

    return {t: client.cache.get(f"u|{t}") for t in titles}


def rank(snap, views, used_on):
    """Recompute the view-derived fields from fresh per-file views. Pure function (no network)."""
    seen, rows = set(), []
    for item in snap["sample_pool"]:
        t = item["title"]
        if t in seen:
            continue
        seen.add(t)
        v = views.get(t) or 0
        rows.append({"title": t, "country": item.get("country"), "views": v, "commons_views": v,
                     "total_views": v, "used_on_count": used_on.get(t, 0)})
    ranked = sorted(rows, key=lambda r: r["total_views"], reverse=True)
    top = ranked[:TOP_N]
    top_useful = [r for r in ranked if r["used_on_count"] > 0][:TOP_N]
    top_media = {k: [r for r in ranked if media_type_of(r["title"]) == k][:TOP_MEDIA_N] for k in ("video", "audio")}
    top_media = {k: v for k, v in top_media.items() if v}
    return {
        "sample_total_views": sum(r["total_views"] for r in rows),
        "top_viewed": top,
        "top_viewed_useful": top_useful,
        "top_media": top_media,
    }


def known_details(snap):
    """thumb/author/license already stored for files in the old top lists and winners."""
    out = {}
    lists = [snap.get("top_viewed") or [], snap.get("top_viewed_useful") or [], snap.get("winners") or []]
    lists += list((snap.get("top_media") or {}).values())
    for lst in lists:
        for r in lst:
            d = out.setdefault(r["title"], {})
            for k in ("thumb", "author", "license"):
                if r.get(k) and not d.get(k):
                    d[k] = r[k]
    return out


async def refresh_one(path: Path, session, args) -> bool:
    snap = json.loads(path.read_text(encoding="utf-8"))
    year = snap["year"]
    pool = snap.get("sample_pool")
    if not pool:
        print(f"[{year}] no sample_pool in {path.name}, skipping (run fetch_snapshot.py for this year once).", file=sys.stderr)
        return True

    month = datetime.now(timezone.utc).strftime("%Y-%m")
    cache_path = args.cache_dir / f"{year}_{month}.json"
    client = CommonsClient(session, concurrency=args.concurrency, cache_path=cache_path)
    titles = sorted({i["title"] for i in pool})
    print(f"[{year}] refreshing file-page views for {len(titles)} files...", file=sys.stderr)
    views = await measure_all(client, titles, year)

    failed = [t for t, v in views.items() if v is None]
    if len(failed) > args.max_fail * len(titles):
        print(f"[{year}] NOT UPDATED: {len(failed)}/{len(titles)} lookups still failing. Rerun to resume "
              f"(successful lookups are cached). Sample reasons: {client.commons_failure_samples}", file=sys.stderr)
        return False

    usage = await client.globalusage_detailed_bulk(titles)
    winner_titles = sorted({w["title"] for w in snap.get("winners") or []})
    w_usage = await client.globalusage_detailed_bulk(winner_titles) if winner_titles else {}
    if client.api_failures:
        print(f"[{year}] NOT UPDATED: {client.api_failures} Commons usage request(s) failed. Rerun.", file=sys.stderr)
        return False
    fresh = rank(snap, views, {t: len(e) for t, e in usage.items()})

    old_total = snap.get("sample_total_views") or 0
    if fresh["sample_total_views"] < old_total * MIN_TOTAL_RATIO:
        print(f"[{year}] NOT UPDATED: new total {fresh['sample_total_views']} is below the stored {old_total}. "
              f"Views only grow, so this run looks wrong.", file=sys.stderr)
        return False

    usage_summary = summarise_usage(usage, snap.get("total_submissions") or len(titles))
    old_usage = (snap.get("usage") or {}).get("total_usage_entries") or 0
    if usage_summary["total_usage_entries"] < old_usage * MIN_USAGE_RATIO:
        print(f"[{year}] NOT UPDATED: total usages fell from {old_usage} to {usage_summary['total_usage_entries']}. "
              f"That is too big a drop for one month, so this run looks wrong.", file=sys.stderr)
        return False

    # Thumbnails, authors and licences: reuse what is stored, fetch only for files new to a top list.
    known = known_details(snap)
    top_rows = fresh["top_viewed"] + fresh["top_viewed_useful"] + [r for v in fresh["top_media"].values() for r in v]
    need = sorted({r["title"] for r in top_rows if r["title"] not in known})
    thumbs = await client.thumbnails_bulk(need) if need else {}
    meta = await client.metadata_bulk(need) if need else {}
    for r in top_rows:
        k = known.get(r["title"]) or {}
        m = meta.get(r["title"]) or {}
        r["thumb"] = k.get("thumb") or thumbs.get(r["title"], "")
        if k.get("author") or m.get("author"):
            r["author"] = k.get("author") or m["author"]
        if k.get("license") or m.get("license"):
            r["license"] = k.get("license") or m["license"]

    snap.update(fresh)
    snap["usage"] = {**(snap.get("usage") or {}), **usage_summary}
    for w in snap.get("winners") or []:
        entries = w_usage.get(w["title"], [])
        w["usage"] = entries
        w["core_usage_count"] = len([e for e in entries if is_core_wiki(e.get("wiki"))])
    now = datetime.now(timezone.utc).isoformat()
    snap["pageview_lookups_failed"] = len(failed)
    snap["views_refreshed_at"] = now
    snap["usage_refreshed_at"] = now
    path.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[{year}] updated: views {old_total} -> {fresh['sample_total_views']}, "
          f"usages {old_usage} -> {usage_summary['total_usage_entries']} "
          f"({len(failed)} lookup(s) failed, counted as 0)", file=sys.stderr)
    return True


async def main_async(args) -> int:
    if args.all:
        paths = sorted(args.data_dir.glob("[0-9][0-9][0-9][0-9].json"))
    else:
        paths = [args.data_dir / f"{y}.json" for y in args.year]
    ok = True
    async with aiohttp.ClientSession() as session:
        for p in paths:
            if not p.exists():
                print(f"skipping {p}: not found", file=sys.stderr)
                continue
            ok = await refresh_one(p, session, args) and ok
    return 0 if ok else 2


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--year", type=int, nargs="+", help="One or more years")
    group.add_argument("--all", action="store_true", help="Every docs/data/<year>.json")
    ap.add_argument("--data-dir", type=Path, default=Path("docs/data"))
    ap.add_argument("--cache-dir", type=Path, default=Path(".refresh-cache"))
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--max-fail", type=float, default=0.001, help="Largest share of failed lookups still accepted")
    args = ap.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
