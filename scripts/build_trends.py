#!/usr/bin/env python3
"""
build_trends.py — Aggregate every data/<year>.json snapshot into data/trends.json.

Adds cross-year analysis that individual year snapshots can't compute alone:
cumulative country/usage totals, contributor retention (how many years each
contributor has been active), and new-vs-returning contributor counts per year.

Usage:
    python scripts/build_trends.py
    python scripts/build_trends.py --data-dir docs/data
"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path


NON_ARTICLE = {"metawiki", "outreachwiki", "foundationwiki", "strategywiki", "wikimaniawiki", "wikitechwiki",
               "meta.wikimedia.org", "outreach.wikimedia.org", "foundation.wikimedia.org",
               "strategy.wikimedia.org", "wikimania.wikimedia.org", "wikitech.wikimedia.org"}
INCUBATOR = {"incubatorwiki", "incubator.wikimedia.org"}

# Maintenance bots that touch contest files (e.g. SteinsplitterBot) are not contributors to honour.
BOT_RE = re.compile(r"(Bot|[ _-]bot)$")
LOYAL_MIN_CONTESTS = 3  # roll of honour: everyone with at least this many contests (the dashboard picks the top tiers)


_ARTICLE_DOMAIN_RE = re.compile(r"^[a-z0-9-]+\.(wikipedia|wiktionary|wikibooks|wikinews|wikiquote|wikisource|wikiversity|wikivoyage)\.org$")
_ARTICLE_SPECIAL = {"commons.wikimedia.org", "www.wikidata.org", "species.wikimedia.org", "www.mediawiki.org",
                    "commonswiki", "wikidatawiki", "specieswiki", "mediawikiwiki"}
_ARTICLE_DB_SUFFIXES = ("wiki", "wiktionary", "wikibooks", "wikinews", "wikiquote", "wikisource", "wikiversity", "wikivoyage")


def _is_article_wiki(c: str) -> bool:
    """Only a language edition of a Wikimedia content project, or Commons/Wikidata/Wikispecies/
    MediaWiki, is article use. Conference wikis (wikimania2016...), chapter wikis (ru.wikimedia.org),
    Meta, Outreach and the like are not."""
    if c in _ARTICLE_SPECIAL:
        return True
    if "." in c:
        return bool(_ARTICLE_DOMAIN_RE.match(c))
    return c.endswith(_ARTICLE_DB_SUFFIXES)


def usage_group(wiki_code):
    """article / incubator / docs — same rule as fetch_snapshot.py, so older snapshots without a
    "group" field on each wiki can still be split."""
    c = (wiki_code or "").lower()
    if c in INCUBATOR:
        return "incubator"
    if c in NON_ARTICLE:
        return "docs"
    return "article" if _is_article_wiki(c) else "docs"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    args = ap.parse_args()

    snapshots = []
    for path in sorted(args.data_dir.glob("[0-9][0-9][0-9][0-9].json")):
        snapshots.append(json.loads(path.read_text(encoding="utf-8")))
    snapshots.sort(key=lambda s: s["year"])

    years = []
    all_contributors = set()
    grand_wiki_counts = {}
    grand_total_usage_entries = 0
    grand_group_entries = {"article": 0, "incubator": 0, "docs": 0}
    grand_wiki_group = {}
    grand_country_counts = {}
    grand_country_cats = {}
    grand_country_types = {}
    grand_media = {"video": [], "audio": []}
    years_active = {}  # username -> count of years they contributed
    years_of = {}  # username -> list of contest years they took part in
    seen_before = set()  # running set of everyone who's contributed in a prior year
    retention_by_year = []  # per contest: first-time / returning (2nd-4th) / loyal (5th+)

    for snap in snapshots:
        usage = snap.get("usage", {})
        contributors_this_year = set(snap.get("contributors", []))

        new_this_year = contributors_this_year - seen_before
        returning_this_year = contributors_this_year & seen_before
        total_this_year = len(contributors_this_year)

        years.append({
            "year": snap["year"],
            "total_submissions": snap["total_submissions"],
            **({"media_types": snap["media_types"]} if snap.get("media_types") else {}),
            "countries_count": len(snap.get("countries", [])),
            "top_country": snap["countries"][0]["name"] if snap.get("countries") else None,
            "top_country_count": snap["countries"][0]["count"] if snap.get("countries") else 0,
            "sample_method": snap.get("sample_method"),
            "sample_total_views": snap.get("sample_total_views", 0),
            "top_viewed_max_views": snap["top_viewed"][0].get("total_views", snap["top_viewed"][0].get("views", 0)) if snap.get("top_viewed") else 0,
            "contributors_count": snap.get("contributors_count", 0),
            "usage_total": usage.get("total_usage_entries", 0),
            "article_usage_total": (sum(e["count"] for e in usage.get("by_wiki", []) if usage_group(e["wiki"]) == "article")),
            "files_used_article_percentage": usage.get("files_used_article_percentage"),
            "files_used_percentage": usage.get("files_used_percentage", 0),
            "new_account_before_campaign_count": snap.get("new_account_before_campaign_count", 0),
            "new_account_before_campaign_percentage": snap.get("new_account_before_campaign_percentage", 0),
            "new_contributors_count": len(new_this_year),
            "new_contributors_percentage": round(len(new_this_year) / total_this_year * 100, 1) if total_this_year else 0,
            "returning_contributors_count": len(returning_this_year),
            "returning_contributors_percentage": round(len(returning_this_year) / total_this_year * 100, 1) if total_this_year else 0,
            "winners_count": len(snap.get("winners", [])),
            "median_per_uploader": (snap.get("uploader_stats") or {}).get("overall", {}).get("median_per_uploader"),
            "gini": (snap.get("uploader_stats") or {}).get("overall", {}).get("gini"),
            "top_uploader_share": (snap.get("uploader_stats") or {}).get("overall", {}).get("top_uploader_share"),
            "generated_at": snap.get("generated_at"),
            "views_refreshed_at": snap.get("views_refreshed_at"),
        })

        first_time = returning = loyal = 0
        for c in contributors_this_year:
            n = years_active.get(c, 0) + 1  # which contest this is for them
            if n == 1:
                first_time += 1
            elif n <= 4:
                returning += 1
            else:
                loyal += 1
        by_n = {}
        for c in contributors_this_year:
            n = years_active.get(c, 0) + 1
            by_n[n] = by_n.get(n, 0) + 1
        band = lambda lo, hi: sum(v for k, v in by_n.items() if lo <= k <= hi)
        retention_by_year.append({
            "year": snap["year"], "first_time": first_time, "returning": returning, "loyal": loyal,
            # finer split: which contest this is for each person (counting this one)
            "bands": {"1": band(1, 1), "2": band(2, 2), "3-4": band(3, 4), "5-7": band(5, 7), "8+": band(8, 10 ** 6)},
            "most_contests": max(by_n) if by_n else 0,
        })

        for c in contributors_this_year:
            years_active[c] = years_active.get(c, 0) + 1
            years_of.setdefault(c, []).append(snap["year"])
        seen_before |= contributors_this_year
        all_contributors.update(contributors_this_year)

        for entry in usage.get("by_wiki", []):
            grand_wiki_counts[entry["wiki"]] = grand_wiki_counts.get(entry["wiki"], 0) + entry["count"]
            grand_total_usage_entries += entry["count"]
            g = usage_group(entry["wiki"])  # always recomputed, so old snapshots never carry a stale label
            grand_wiki_group[entry["wiki"]] = g
            grand_group_entries[g] += entry["count"]

        for kind, items in (snap.get("top_media") or {}).items():
            for it in items:
                grand_media.setdefault(kind, []).append({**it, "year": snap["year"]})

        for c in snap.get("countries", []):
            grand_country_counts[c["name"]] = grand_country_counts.get(c["name"], 0) + c["count"]
            if c.get("types"):
                t = grand_country_types.setdefault(c["name"], {"image": 0, "video": 0, "audio": 0, "other": 0})
                for k, v in c["types"].items():
                    t[k] = t.get(k, 0) + v
            if c.get("categories"):
                grand_country_cats.setdefault(c["name"], []).append({"year": snap["year"], "categories": c["categories"]})

    grand_total_sample_views = sum(y["sample_total_views"] for y in years)

    grand_usage_by_wiki = [
        {"wiki": w, "count": c, "group": usage_group(w),
         "percentage": round(c / grand_total_usage_entries * 100, 2) if grand_total_usage_entries else 0}
        for w, c in sorted(grand_wiki_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    grand_countries = [
        {"name": name, "count": count, **({"types": grand_country_types[name]} if name in grand_country_types else {}), **({"categories": grand_country_cats[name]} if name in grand_country_cats else {})}
        for name, count in sorted(grand_country_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    # Retention: how many contributors have been active for at least N years.
    total_contributors = len(years_active)
    max_years = max(years_active.values()) if years_active else 0
    retention = []
    for k in range(1, max_years + 1):
        count_at_least_k = sum(1 for v in years_active.values() if v >= k)
        retention.append({
            "min_years": k,
            "count": count_at_least_k,
            "percentage": round(count_at_least_k / total_contributors * 100, 1) if total_contributors else 0,
        })

    # How many contests each person has taken part in (every snapshot so far). Bots left out, as in the roll of honour.
    people_active = {u: v for u, v in years_active.items() if not BOT_RE.search(u)}
    participation_distribution = []
    for k in range(1, (max(people_active.values()) if people_active else 0) + 1):
        participation_distribution.append({"contests": k, "count": sum(1 for v in people_active.values() if v == k)})

    # Roll of honour: the people who joined the most contests, with the years they took part.
    loyal_contributors = sorted(
        ({"user": u, "contests": len(ys), "years": ys} for u, ys in years_of.items()
         if len(ys) >= LOYAL_MIN_CONTESTS and not BOT_RE.search(u)),
        key=lambda r: (-r["contests"], r["user"].casefold()))

    # Cumulative "top viewed" — merge every year's own top 20 (already the
    # highest-viewed files that year), tag each with its year, and re-rank
    # the combined pool. Built entirely from what each year's snapshot
    # already fetched — no need to re-crawl anything for this view.
    grand_top_viewed_pool = []
    grand_top_viewed_useful_pool = []
    for snap in snapshots:
        for item in snap.get("top_viewed", []):
            entry = dict(item)
            entry["year"] = snap["year"]
            grand_top_viewed_pool.append(entry)
        for item in snap.get("top_viewed_useful", []):
            entry = dict(item)
            entry["year"] = snap["year"]
            grand_top_viewed_useful_pool.append(entry)
    grand_top_viewed_pool.sort(key=lambda r: r.get("total_views", 0), reverse=True)
    grand_top_viewed = grand_top_viewed_pool[:20]
    grand_top_viewed_useful_pool.sort(key=lambda r: r.get("total_views", 0), reverse=True)
    grand_top_viewed_useful = grand_top_viewed_useful_pool[:20]

    # Every jury-selected winner across every year, already tagged with its
    # own year in each snapshot.
    grand_winners = []
    for snap in snapshots:
        grand_winners.extend(snap.get("winners", []))

    out = {
        "years": years,
        "grand_total_sample_views": grand_total_sample_views,
        "grand_total_unique_contributors": len(all_contributors),
        "grand_total_usage_entries": grand_total_usage_entries,
        "grand_article_usage_entries": grand_group_entries["article"],
        "grand_incubator_usage_entries": grand_group_entries["incubator"],
        "grand_docs_usage_entries": grand_group_entries["docs"],
        "grand_usage_by_wiki": grand_usage_by_wiki,
        "grand_countries": grand_countries,
        "grand_top_media": {k: sorted(v, key=lambda r: r.get("total_views", 0), reverse=True)[:12] for k, v in grand_media.items() if v},
        "contributor_retention": retention,
        "retention_by_year": retention_by_year,
        "participation_distribution": participation_distribution,
        "contest_years": [snap["year"] for snap in snapshots],
        "loyal_contributors": loyal_contributors,
        "grand_top_viewed": grand_top_viewed,
        "grand_top_viewed_useful": grand_top_viewed_useful,
        "grand_winners": grand_winners,
        "note": (
            "sample_total_views figures use full totals for full-census years and sums over a sample "
            "otherwise — check each year's sample_method. Views combine Commons-page visits with real "
            "reuse pageviews on other Wikimedia projects. contributors_count and "
            "grand_total_unique_contributors are exact. Usage figures come from Commons' GlobalUsage "
            "data. Retention and new-vs-returning figures only reflect years with a snapshot generated "
            "so far."
        ),
    }
    out_path = args.data_dir / "trends.json"
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {out_path} with {len(years)} year(s), {len(all_contributors)} unique contributors, {grand_total_usage_entries} total usages")


if __name__ == "__main__":
    main()