#!/usr/bin/env python3
"""
refresh_views.py — Re-check views for an existing snapshot, cheaply.

Does NOT re-crawl the Commons category tree (that part doesn't change). Reads
the file list already stored in a snapshot's "sample_pool", re-checks human
file-page views on Commons for those same files, and rewrites "top_viewed" / "sample_total_views" — leaving
"countries" and "total_submissions" untouched.

Usage:
    python scripts/refresh_views.py --year 2024 --data-dir docs/data
    python scripts/refresh_views.py --all --data-dir docs/data
    python scripts/refresh_views.py --all --skip-year 2025 --data-dir docs/data
"""

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import aiohttp

PAGEVIEWS_API = (
    "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
    "commons.wikimedia.org/all-access/user/{title}/monthly/{start}/{end}"
)
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "WikiAfroDemics-WLAReport/1.0 (https://github.com/muib211; muibshefiu@gmail.com)"
HEADERS = {"User-Agent": USER_AGENT}
PAGEVIEWS_DATA_FLOOR = "20150701"  # the per-article pageviews API has no earlier data
MAX_FAIL_FRACTION = 0.02  # refuse to overwrite a snapshot if more than 2% of lookups fail


class Client:
    def __init__(self, session, concurrency=6):
        self.session = session
        self.sem = asyncio.Semaphore(concurrency)

    async def get_json(self, params):
        params = dict(params)
        params.setdefault("format", "json")
        async with self.sem:
            try:
                async with self.session.get(COMMONS_API, params=params, headers=HEADERS, timeout=30) as resp:
                    if resp.status == 200:
                        return await resp.json()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
        return {}

    async def pageviews(self, file_title: str, year: int):
        """Human visits to the file's own Commons page. Returns None on a real failure
        (so it is never silently confused with zero views)."""
        encoded = quote(file_title.replace(" ", "_"), safe="")
        end = datetime.now(timezone.utc).strftime("%Y%m%d00")
        start = max(f"{year}010100", PAGEVIEWS_DATA_FLOOR + "00")
        url = PAGEVIEWS_API.format(title=encoded, start=start, end=end)
        async with self.sem:
            for attempt in range(3):
                try:
                    async with self.session.get(url, headers=HEADERS, timeout=20) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            return sum(item.get("views", 0) for item in data.get("items", []))
                        if resp.status == 404:
                            return 0  # genuinely never viewed
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(1.0 * (attempt + 1))
        return None

    async def globalusage_detailed_bulk(self, titles: list) -> dict:
        async def fetch_batch(batch):
            data = await self.get_json({"action": "query", "prop": "globalusage", "titles": "|".join(batch), "gulimit": "500", "gunamespace": "0"})
            out = {}
            for page in data.get("query", {}).get("pages", {}).values():
                entries = [{"wiki": g.get("wiki"), "title": g.get("title")} for g in page.get("globalusage", []) if g.get("wiki")]
                if entries:
                    out[page["title"]] = entries
            return out
        batches = [titles[i:i + 50] for i in range(0, len(titles), 50)]
        merged = {}
        for r in await asyncio.gather(*[fetch_batch(b) for b in batches]):
            merged.update(r)
        return merged

    async def thumbnails_bulk(self, titles: list, width: int = 400) -> dict:
        results = {}
        for i in range(0, len(titles), 50):
            batch = titles[i:i + 50]
            data = await self.get_json({"action": "query", "prop": "imageinfo", "iiprop": "url", "iiurlwidth": str(width), "titles": "|".join(batch)})
            for page in data.get("query", {}).get("pages", {}).values():
                info = (page.get("imageinfo") or [{}])[0]
                url = info.get("thumburl") or info.get("url")
                if url:
                    results[page["title"]] = url
        return results


async def refresh_one(path: Path, client: Client):
    snap = json.loads(path.read_text(encoding="utf-8"))
    year = snap["year"]
    pool = snap.get("sample_pool")
    if not pool:
        print(f"[{year}] no sample_pool stored in {path.name} — skipping. Re-run fetch_snapshot.py for this year to enable refreshes.", file=sys.stderr)
        return

    print(f"[{year}] refreshing file-page views (human traffic) for {len(pool)} files...", file=sys.stderr)
    titles = [item["title"] for item in pool]
    commons_views = list(await asyncio.gather(*[client.pageviews(t, year) for t in titles]))

    # One retry pass for real failures, after a cool-down.
    failed_idx = [i for i, v in enumerate(commons_views) if v is None]
    for round_no in range(1, 4):
        if not failed_idx:
            break
        print(f"[{year}] retry round {round_no}: {len(failed_idx)} lookup(s) failed — cooling down 30s...", file=sys.stderr)
        await asyncio.sleep(30)
        vals = await asyncio.gather(*[client.pageviews(titles[i], year) for i in failed_idx])
        for i, v in zip(failed_idx, vals):
            commons_views[i] = v
        failed_idx = [i for i, v in enumerate(commons_views) if v is None]

    fail_fraction = len(failed_idx) / len(titles) if titles else 0
    if fail_fraction > MAX_FAIL_FRACTION:
        print(f"[{year}] ABORTED: {len(failed_idx)}/{len(titles)} lookups still failing ({fail_fraction:.1%}). "
              f"Existing snapshot left untouched — try again later.", file=sys.stderr)
        return
    if failed_idx:
        print(f"[{year}] note: {len(failed_idx)} lookup(s) still failing, counted as 0.", file=sys.stderr)
    commons_views = [v or 0 for v in commons_views]

    usage_map = await client.globalusage_detailed_bulk(titles)

    results = []
    for item, cv in zip(pool, commons_views):
        results.append({
            "title": item["title"], "country": item["country"],
            "commons_views": cv, "total_views": cv,
            "used_on_count": len(usage_map.get(item["title"], [])),
        })

    deduped = []
    seen_titles = set()
    for r in results:
        if r["title"] not in seen_titles:
            seen_titles.add(r["title"])
            deduped.append(r)

    ranked = sorted(deduped, key=lambda r: r["total_views"], reverse=True)
    top_ranked = ranked[:20]

    useful_pool = [r for r in deduped if r.get("used_on_count", 0) > 0]
    ranked_useful = sorted(useful_pool, key=lambda r: r["total_views"], reverse=True)
    top_useful = ranked_useful[:20]

    thumb_titles = list({r["title"] for r in top_ranked} | {r["title"] for r in top_useful})
    thumbs = await client.thumbnails_bulk(thumb_titles)
    for r in top_ranked:
        r["thumb"] = thumbs.get(r["title"], "")
    for r in top_useful:
        r["thumb"] = thumbs.get(r["title"], "")

    snap["top_viewed"] = top_ranked
    snap["top_viewed_useful"] = top_useful
    snap["sample_total_views"] = sum(r["total_views"] for r in deduped)
    snap["views_definition"] = "Human (agent=user) visits to each file's own Commons page, from max(Jan 1 of year, 2015-07-01) to the run date. Article traffic is not included."
    snap["views_refreshed_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[{year}] updated — sample_total_views now {snap['sample_total_views']}", file=sys.stderr)


async def main_async(args):
    data_dir = args.data_dir
    if args.all:
        paths = sorted(data_dir.glob("[0-9][0-9][0-9][0-9].json"))
        if args.skip_year:
            paths = [p for p in paths if p.stem != str(args.skip_year)]
    else:
        paths = [data_dir / f"{args.year}.json"]

    async with aiohttp.ClientSession() as session:
        client = Client(session)
        for p in paths:
            if not p.exists():
                print(f"skipping {p} — not found", file=sys.stderr)
                continue
            await refresh_one(p, client)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--year", type=int)
    group.add_argument("--all", action="store_true")
    ap.add_argument("--skip-year", type=int)
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()