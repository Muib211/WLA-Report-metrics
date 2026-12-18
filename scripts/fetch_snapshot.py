#!/usr/bin/env python3
"""
fetch_snapshot.py — Build a "State of Wiki Loves Africa" snapshot for one year.

Walks the Commons category tree for a given WLA year, counts real (deduplicated)
submissions per country, measures cumulative human file-page views on Commons, fetches contributor usernames and account-age info,
and pulls real jury-selected winners with license and usage data.

Usage:
    python scripts/fetch_snapshot.py --year 2025                   # FULL CENSUS (default, exact, resumable)
    python scripts/fetch_snapshot.py --year 2025 --sample          # fast approximate run, for testing
    python scripts/fetch_snapshot.py --year 2025 --fresh           # discard resume cache, re-measure everything
    python scripts/fetch_snapshot.py --year 2025 --out-dir docs/data

Output:
    <out-dir>/<year>.json
"""

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import aiohttp

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
PAGEVIEWS_API = (
    "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
    "commons.wikimedia.org/all-access/user/{title}/monthly/{start}/{end}"
)
USER_AGENT = "WikiAfroDemics-WLAReport/1.0 (https://github.com/muib211; muibshefiu@gmail.com)"

# Wikimedia's per-article pageviews API has no data before this date. Requesting an
# earlier start (as every pre-2015 contest year's crawl was doing) is very likely why
# 2014 specifically has failed repeatedly while other years worked — the API may error
# out on an out-of-range request rather than silently clamping it.
PAGEVIEWS_DATA_FLOOR = "20150701"

# Official contest dates (inclusive), supplied by Wiki In Africa. Used to define who
# counts as a newcomer: an account registered from 30 days before the start through
# the end date. Years missing here (e.g. 2018, no contest) fall back to an estimate
# taken from the 5th-95th percentile of upload dates.
CAMPAIGN_DATES = {
    2014: ("2014-10-01", "2014-11-30"),
    2015: ("2015-10-01", "2015-11-30"),
    2016: ("2016-12-01", "2017-01-31"),
    2017: ("2017-10-01", "2017-11-30"),
    2019: ("2019-02-01", "2019-03-01"),
    2020: ("2020-02-15", "2020-04-15"),  # originally to 2020-03-31, extended
    2021: ("2021-02-15", "2021-04-15"),
    2022: ("2022-02-15", "2022-04-15"),
    2023: ("2023-03-01", "2023-04-30"),
    2024: ("2024-03-01", "2024-04-30"),
    2025: ("2025-03-01", "2025-04-30"),
    2026: ("2026-03-01", "2026-04-30"),
}
NEWCOMER_LEAD_DAYS = 30  # accounts opened up to this long before the start also count
# Files first uploaded more than this long after the campaign ended are later additions to the
# contest category (crops, derivatives, re-uploads as a new file), not contest entries: they stay in
# the media counts but their uploader is not credited as a contest contributor.
LATE_UPLOAD_GRACE_DAYS = 60

# Buckets that are not a country. "maintenance for" is a catch-all that can hold nearly every file of a year (2020), so it
# must never be treated as a country: it would swallow the real country of each picture.
SPECIAL_BUCKET_PATTERNS = ["to check", "with unknown country", "unknown country", "country unknown", "unknown", "not sorted", "uncategori", "without categories", "unidentified", "maintenance for", "maintenance of", "photo essay"]
# Cross-cutting lists (not a country, not a bucket): their files are already in a country branch.
IGNORED_INDEX_PATTERNS = ["by country", "by theme", "by year", "by type", "panoramas from", "featured pictures from", "promoted images from", "quality images from", "valued images from"]

HEADERS = {"User-Agent": USER_AGENT}

# A handful of demonym-style branch names Commons uses that a plain word-match
# won't catch (e.g. "Nigerian" isn't literally "Nigeria"). Add more here only
# for this kind of adjective-form naming — everything else (like "... for
# Creatives in Nigeria") is caught automatically by KNOWN_COUNTRIES below.
MANUAL_ALIASES = {
    "Nigerian Communities": "Nigeria",
    "Xerox": "Uganda",  # 2026: Uganda's pictures were put in a category named "... in Xerox"
}

# Every country/territory WLA has seen entries for. Any branch whose cleaned
# name isn't an exact match gets checked against this list (longest name
# first, whole-word match) and auto-merged into whichever real country it
# refers to — so a stray branch merges correctly every year, with no manual
# alias needed.
KNOWN_COUNTRIES = [
    "Algeria", "Angola", "Benin", "Botswana", "Burkina Faso", "Burundi", "Cameroon",
    "Cape Verde", "the Central African Republic", "Central African Republic", "Chad",
    "the Comoros", "Comoros", "the Democratic Republic of the Congo",
    "Democratic Republic of the Congo", "Djibouti", "Egypt", "Equatorial Guinea",
    "Eritrea", "Eswatini", "Ethiopia", "Gabon", "the Gambia", "Gambia", "Ghana",
    "Guinea-Bissau", "Guinea", "Ivory Coast", "Cote d'Ivoire", "Kenya", "Lesotho",
    "Liberia", "Libya", "Madagascar", "Malawi", "Mali", "Mauritania", "Mauritius",
    "Mayotte", "Morocco", "Mozambique", "Namibia", "Niger", "Nigeria",
    "the Republic of the Congo", "Republic of the Congo", "Reunion", "Réunion",
    "Rwanda", "Sao Tome and Principe", "Senegal", "Seychelles", "Sierra Leone",
    "Somalia", "South Africa", "South Sudan", "Sudan", "Tanzania", "Togo",
    "Tunisia", "Uganda", "Western Sahara", "Zambia", "Zimbabwe", "Haiti",
]
KNOWN_COUNTRIES.sort(key=len, reverse=True)


# Pages on these wikis are project spaces / newsletters / test wikis, not articles.
NON_CORE_WIKIS = {
    "metawiki", "outreachwiki", "incubatorwiki", "foundationwiki", "strategywiki", "wikimaniawiki", "wikitechwiki",
    "meta.wikimedia.org", "outreach.wikimedia.org", "incubator.wikimedia.org", "foundation.wikimedia.org",
    "strategy.wikimedia.org", "wikimania.wikimedia.org", "wikitech.wikimedia.org",
}


INCUBATOR_WIKIS = {"incubatorwiki", "incubator.wikimedia.org"}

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


def usage_group(wiki_code) -> str:
    """'article': real article use. 'incubator': new-language test wikis (shown separately, not counted).
    'docs': Meta, Outreach, conference/chapter wikis and similar (not counted)."""
    c = (wiki_code or "").lower()
    if c in INCUBATOR_WIKIS:
        return "incubator"
    if c in NON_CORE_WIKIS:
        return "docs"
    return "article" if _is_article_wiki(c) else "docs"


def summarise_usage(usage_map_detailed: dict, total_files: int) -> dict:
    """Cross-wiki usage totals for a year, kept for all wikis and for article projects only."""
    wiki_counts, group_entries = {}, {"article": 0, "incubator": 0, "docs": 0}
    total_entries = files_used = files_used_article = 0
    for entries in usage_map_detailed.values():
        if not entries:
            continue
        files_used += 1
        in_article = False
        for e in entries:
            wiki_counts[e["wiki"]] = wiki_counts.get(e["wiki"], 0) + 1
            total_entries += 1
            g = usage_group(e["wiki"])
            group_entries[g] += 1
            in_article = in_article or g == "article"
        files_used_article += in_article
    by_wiki = [
        {"wiki": w, "count": c, "group": usage_group(w),
         "percentage": round(c / total_entries * 100, 2) if total_entries else 0}
        for w, c in sorted(wiki_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]
    return {
        "total_usage_entries": total_entries,
        "files_used_count": files_used,
        "files_used_percentage": round(files_used / total_files * 100, 2) if total_files else 0,
        "article_usage_entries": group_entries["article"],
        "incubator_usage_entries": group_entries["incubator"],
        "docs_usage_entries": group_entries["docs"],
        "files_used_article_count": files_used_article,
        "files_used_article_percentage": round(files_used_article / total_files * 100, 2) if total_files else 0,
        "by_wiki": by_wiki,
    }


def is_core_wiki(wiki_code) -> bool:
    """True if a usage on this wiki counts as real article use (see usage_group)."""
    return usage_group(wiki_code) == "article"


def load_winners_config(path, year):
    """The hand-written winners list for one year, or None if there isn't one.

    Format of the file (config/winners_config.json):
      { "2015": {
          "international": [ "Category:...", "File:Example.jpg", {"file": "File:X.jpg", "prize": "1st prize"} ],
          "national": { "Ghana": [ "Category:...", "File:..." ], "Kenya": [ ... ] } } }
    Each entry is a Category (all files under it count) or a single File; an entry may be an
    object with a "category" or "file" key and an optional "prize" label."""
    if not path or not Path(path).exists():
        return None
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[{year}] WARNING: could not read winners config {path}: {e}", file=sys.stderr)
        return None
    return cfg.get(str(year))


def _normalise_winner_entry(entry):
    """Returns (source, prize, recursive). A plain Category string means its DIRECT files only."""
    if isinstance(entry, str):
        source, prize, recursive = entry.strip(), None, False
    else:
        source = (entry.get("category") or entry.get("file") or "").strip()
        prize = entry.get("prize")
        recursive = bool(entry.get("recursive", False))
    if source and not source.startswith(("Category:", "File:")):
        source = "File:" + source
    return source, prize, recursive


async def resolve_configured_winners(client, cfg):
    """Turn the config into [{title, scope, prize_country, prize}].

    A Category entry contributes its DIRECT files only (winners categories often have
    sub-categories holding other material). Use {"category": "...", "recursive": true} to take
    everything below it, or list a sub-category as its own entry.
    Returns (records, sources_with_no_files, [(category, skipped_subcategories)])."""
    records, seen, empty, skipped = [], set(), [], []

    async def add(entries, scope, prize_country):
        for entry in entries or []:
            source, prize, recursive = _normalise_winner_entry(entry)
            if not source:
                continue
            if source.startswith("Category:"):
                if recursive:
                    titles = sorted(await client.walk_files_recursive(source))
                else:
                    titles = sorted(m["title"] for m in await client.category_members(source, "file"))
                    subs = [m["title"] for m in await client.category_members(source, "subcat")]
                    if subs:
                        skipped.append((source, subs))
            else:
                titles = [source]
            if not titles:
                empty.append(source)
            for t in titles:
                key = (t, scope, prize_country)
                if key not in seen:
                    seen.add(key)
                    records.append({"title": t, "scope": scope, "prize_country": prize_country, "prize": prize})

    await add(cfg.get("international"), "international", None)
    for country, entries in (cfg.get("national") or {}).items():
        await add(entries, "national", country)
    return records, empty, skipped


MEDIA_TYPE_EXTS = {
    "image": {"jpg", "jpeg", "png", "gif", "tif", "tiff", "webp", "svg", "bmp", "xcf", "jp2", "heic"},
    "video": {"webm", "ogv", "mp4", "mov", "mpg", "mpeg", "mkv", "avi", "m4v"},
    "audio": {"ogg", "oga", "mp3", "wav", "flac", "opus", "mid", "midi", "m4a", "aac", "spx"},
}


def media_type_of(title: str) -> str:
    """image / video / audio / other, from the file name's ending (Commons uses .ogg for audio and .ogv for video)."""
    ext = title.rsplit(".", 1)[-1].lower() if "." in title else ""
    for kind, exts in MEDIA_TYPE_EXTS.items():
        if ext in exts:
            return kind
    return "other"


def media_type_counts(titles) -> dict:
    counts = {"image": 0, "video": 0, "audio": 0, "other": 0}
    for t in titles:
        counts[media_type_of(t)] += 1
    return counts


def clean_author(raw):
    """Commons stores the author as a small HTML snippet; keep just the readable name."""
    if not raw:
        return ""
    import html as _html
    text = re.sub(r"<[^>]+>", " ", str(raw))
    text = _html.unescape(re.sub(r"\s+", " ", text)).strip()
    return re.sub(r"^(User:|Utilisateur:)\s*", "", text)[:120]


def canonical_country_name(label: str) -> str:
    """Map any cleaned branch name to the real country it refers to, so
    variant branches for the same country always merge together."""
    if label in MANUAL_ALIASES:
        return MANUAL_ALIASES[label]
    for country in KNOWN_COUNTRIES:
        if re.search(r"\b" + re.escape(country) + r"\b", label, re.IGNORECASE):
            return country
    return label  # unrecognized — kept as its own entry rather than silently dropped


def clean_country_name(title: str, year: int) -> str:
    name = title.replace("Category:", "")
    for prefix in [
        f"Images from Wiki Loves Africa {year} in ",
        f"Images from Wiki Loves Africa {year} ",
    ]:
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    return name.strip()


def is_special_bucket(title: str) -> bool:
    low = title.lower()
    return any(p in low for p in SPECIAL_BUCKET_PATTERNS)


def parse_mw_timestamp(s):
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, TypeError):
        return None


def first_upload(infos):
    """The original upload among a file's imageinfo versions: the oldest one with a visible user.

    Returns {"user", "timestamp", "latest_user"} or None. latest_user is kept for checking only."""
    with_user = [i for i in (infos or []) if i.get("user")]
    if not with_user:
        return None
    ordered = sorted(with_user, key=lambda i: i.get("timestamp") or "")
    first, latest = ordered[0], ordered[-1]
    return {"user": first["user"], "timestamp": first.get("timestamp"), "latest_user": latest["user"]}


def split_late_uploads(upload_info, campaign_end, grace_days=LATE_UPLOAD_GRACE_DAYS):
    """Split {title: {"user", "timestamp"}} into (credited, late).

    late = files whose original upload is more than grace_days after campaign_end; their uploaders
    did not take part in that contest. Files without a readable timestamp stay credited."""
    if not campaign_end:
        return dict(upload_info), {}
    limit = campaign_end + timedelta(days=grace_days)
    credited, late = {}, {}
    for title, info in upload_info.items():
        ts = parse_mw_timestamp(info.get("timestamp"))
        (late if ts and ts > limit else credited)[title] = info
    return credited, late


class CommonsClient:
    def __init__(self, session: aiohttp.ClientSession, concurrency: int = 3, cache_path=None):
        self.session = session
        self.sem = asyncio.Semaphore(concurrency)
        # Disk cache so a full census (hours long) can resume after a crash or
        # Ctrl-C instead of starting over. Only successful lookups are cached;
        # real failures are retried on the next pass / next run.
        self.cache_path = cache_path
        self.cache = {}
        if cache_path and cache_path.exists():
            try:
                self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
                print(f"  resumed {len(self.cache)} cached pageview lookups from {cache_path}", file=sys.stderr)
            except Exception:
                self.cache = {}
        self.failed_commons = set()
        # Commons API (non-pageview) requests that failed after every retry. These used to
        # vanish silently as "no data", undercounting contributors/usage/licenses.
        self.api_failures = 0
        self.api_failure_samples = []
        self.pageview_failures = 0  # real request failures, not legitimate zero-view files
        self.commons_failure_samples = []

    def save_cache(self):
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self.cache), encoding="utf-8")

    def _record_pageview_failure(self, phase, reason):
        self.pageview_failures += 1
        sample_list = self.commons_failure_samples
        if len(sample_list) < 15:
            sample_list.append(reason)

    async def get_json(self, params: dict, base: str = COMMONS_API) -> dict:
        params = dict(params)
        params.setdefault("format", "json")
        last_reason = "unknown"
        async with self.sem:
            for attempt in range(6):
                try:
                    # Long title lists (accents, non-Latin scripts) overflow the URL limit (HTTP 414), so send those as POST.
                    use_post = sum(len(str(v)) for v in params.values()) > 1200
                    req = self.session.post(base, data=params, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=30)) if use_post else self.session.get(base, params=params, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=30))
                    async with req as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            if "error" in data:
                                # MediaWiki often returns HTTP 200 even for a bad request —
                                # the real error is buried in the JSON body. Surface it instead
                                # of silently returning nothing, so a broken query is visible.
                                print(f"  API error for params {params}: {data['error']}", file=sys.stderr)
                                self.api_failures += 1
                                if len(self.api_failure_samples) < 10:
                                    self.api_failure_samples.append(f"API error: {data['error']}")
                                return {}
                            return data
                        last_reason = f"HTTP {resp.status}"
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                    last_reason = type(e).__name__
                await asyncio.sleep(min(2 ** attempt, 20))  # 1,2,4,8,16,20s backoff (429s need real waiting)
        self.api_failures += 1
        if len(self.api_failure_samples) < 10:
            self.api_failure_samples.append(f"{last_reason} for action={params.get('action')} prop={params.get('prop') or params.get('list')}")
        return {}

    async def category_members(self, cmtitle: str, cmtype: str) -> list:
        members, cont = [], None
        while True:
            params = {"action": "query", "list": "categorymembers", "cmtitle": cmtitle, "cmtype": cmtype, "cmlimit": "500"}
            if cont:
                params["cmcontinue"] = cont
            data = await self.get_json(params)
            members.extend(data.get("query", {}).get("categorymembers", []))
            cont = data.get("continue", {}).get("cmcontinue")
            if not cont:
                break
        return members

    async def walk_files_recursive(self, root_title: str, _seen_cats=None, _depth=0) -> set:
        if _seen_cats is None:
            _seen_cats = set()
        if root_title in _seen_cats or _depth > 6:
            return set()
        _seen_cats.add(root_title)

        files_task = self.category_members(root_title, "file")
        subcats_task = self.category_members(root_title, "subcat")
        files, subcats = await asyncio.gather(files_task, subcats_task)

        file_titles = {f["title"] for f in files}

        if subcats:
            sub_results = await asyncio.gather(
                *[self.walk_files_recursive(s["title"], _seen_cats, _depth + 1) for s in subcats]
            )
            for s in sub_results:
                file_titles |= s

        return file_titles

    async def uploaders_bulk(self, titles: list) -> dict:
        """Who first uploaded each file and when, batched 50 titles per request.

        Credits the ORIGINAL uploader (oldest file version), not whoever uploaded the
        latest version: a later crop or fix by someone else must not give them a contest
        they never entered (e.g. an account registered in 2020 credited with 2015 files).
        prop=imageinfo with iilimit=max returns every version of each file (newest first),
        and, unlike prop=revisions with rvlimit, it works with many titles per request.
        Files with more versions than fit in one response are completed via iicontinue."""
        async def fetch_batch(batch):
            versions = {}
            params = {"action": "query", "prop": "imageinfo", "iiprop": "user|timestamp",
                      "iilimit": "max", "titles": "|".join(batch)}
            cont = {}
            for _ in range(50):  # safety cap on continuation rounds
                data = await self.get_json({**params, **cont})
                for page in data.get("query", {}).get("pages", {}).values():
                    versions.setdefault(page.get("title"), []).extend(page.get("imageinfo") or [])
                cont = data.get("continue") or {}
                if not cont:
                    break
            out = {}
            for title, infos in versions.items():
                first = first_upload(infos)
                if first:
                    out[title] = first
            return out
        batches = [titles[i:i + 50] for i in range(0, len(titles), 50)]
        merged = {}
        for r in await asyncio.gather(*[fetch_batch(b) for b in batches]):
            merged.update(r)
        return merged

    async def users_registration_bulk(self, usernames: list) -> dict:
        """When each contributor's account was created — used to flag accounts opened shortly before the campaign."""
        async def fetch_batch(batch):
            data = await self.get_json({"action": "query", "list": "users", "ususers": "|".join(batch), "usprop": "registration"})
            out = {}
            for u in data.get("query", {}).get("users", []):
                if u.get("name"):
                    out[u["name"]] = u.get("registration")
            return out
        batches = [usernames[i:i + 50] for i in range(0, len(usernames), 50)]
        merged = {}
        for r in await asyncio.gather(*[fetch_batch(b) for b in batches]):
            merged.update(r)
        return merged

    async def metadata_bulk(self, titles: list) -> dict:
        """Each file's licence and author (Commons' "Artist" field), straight from Commons' own metadata.

        Returns {title: {"license": str, "author": str}}; missing values are left out."""
        async def fetch_batch(batch):
            data = await self.get_json({
                "action": "query", "prop": "imageinfo", "iiprop": "extmetadata",
                "iiextmetadatafilter": "LicenseShortName|Artist", "titles": "|".join(batch),
            })
            out = {}
            for page in data.get("query", {}).get("pages", {}).values():
                info = page.get("imageinfo") or [{}]
                meta = (info[0].get("extmetadata") or {}) if info else {}
                rec = {}
                if (meta.get("LicenseShortName") or {}).get("value"):
                    rec["license"] = meta["LicenseShortName"]["value"]
                author = clean_author((meta.get("Artist") or {}).get("value"))
                if author:
                    rec["author"] = author
                if rec:
                    out[page["title"]] = rec
            return out
        batches = [titles[i:i + 50] for i in range(0, len(titles), 50)]
        merged = {}
        for r in await asyncio.gather(*[fetch_batch(b) for b in batches]):
            merged.update(r)
        return merged

    async def license_bulk(self, titles: list) -> dict:
        """Each file's license (kept for older callers)."""
        meta = await self.metadata_bulk(titles)
        return {t: m["license"] for t, m in meta.items() if m.get("license")}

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

    async def globalusage_bulk(self, titles: list) -> dict:
        async def fetch_batch(batch):
            data = await self.get_json({"action": "query", "prop": "globalusage", "titles": "|".join(batch), "gulimit": "500", "gunamespace": "0"})
            out = {}
            for page in data.get("query", {}).get("pages", {}).values():
                wikis = [g.get("wiki") for g in page.get("globalusage", []) if g.get("wiki")]
                if wikis:
                    out[page["title"]] = wikis
            return out
        batches = [titles[i:i + 50] for i in range(0, len(titles), 50)]
        merged = {}
        for r in await asyncio.gather(*[fetch_batch(b) for b in batches]):
            merged.update(r)
        return merged

    async def globalusage_detailed_bulk(self, titles: list) -> dict:
        """Same as globalusage_bulk but keeps each usage's specific page title, so it can be linked directly."""
        async def fetch_batch(batch):
            data = await self.get_json({"action": "query", "prop": "globalusage", "titles": "|".join(batch), "gulimit": "500", "gunamespace": "0"})
            out = {}
            for page in data.get("query", {}).get("pages", {}).values():
                seen = set()
                entries = []
                for g in page.get("globalusage", []):
                    key = (g.get("wiki"), g.get("title"))
                    if g.get("wiki") and key not in seen:
                        seen.add(key)
                        entries.append({"wiki": g["wiki"], "title": g.get("title")})
                if entries:
                    out[page["title"]] = entries
            return out
        batches = [titles[i:i + 50] for i in range(0, len(titles), 50)]
        merged = {}
        for r in await asyncio.gather(*[fetch_batch(b) for b in batches]):
            merged.update(r)
        return merged

    def dbname_to_domain(self, wiki_code):
        """Converts any wiki dbname (e.g. 'hawiki') to its real domain — works for any language, not just English."""
        if not wiki_code:
            return None
        # Some responses already hand back a full domain (e.g. "sw.wikipedia.org")
        # instead of a short dbname (e.g. "swwiki") — use it directly if so.
        if "." in wiki_code and " " not in wiki_code:
            return wiki_code
        special = {
            "commonswiki": "commons.wikimedia.org", "wikidatawiki": "www.wikidata.org",
            "metawiki": "meta.wikimedia.org", "specieswiki": "species.wikimedia.org",
            "incubatorwiki": "incubator.wikimedia.org", "mediawikiwiki": "www.mediawiki.org",
            "foundationwiki": "foundation.wikimedia.org",
        }
        if wiki_code in special:
            return special[wiki_code]
        suffixes = [
            ("wiktionary", "wiktionary.org"), ("wikibooks", "wikibooks.org"), ("wikinews", "wikinews.org"),
            ("wikiquote", "wikiquote.org"), ("wikisource", "wikisource.org"), ("wikiversity", "wikiversity.org"),
            ("wikivoyage", "wikivoyage.org"), ("wiki", "wikipedia.org"),
        ]
        for suffix, domain in suffixes:
            if wiki_code and wiki_code.endswith(suffix):
                return f"{wiki_code[:-len(suffix)]}.{domain}"
        return None

    async def pageviews(self, file_title: str, year: int) -> int:
        """Cumulative Commons-page views from Jan 1 of `year` through today."""
        encoded = quote(file_title.replace(" ", "_"), safe="")
        end = datetime.now(timezone.utc).strftime("%Y%m%d00")
        start = max(f"{year}010100", PAGEVIEWS_DATA_FLOOR + "00")
        url = PAGEVIEWS_API.format(title=encoded, start=start, end=end)
        ckey = f"u|{file_title}"
        if ckey in self.cache:
            return self.cache[ckey]
        last_reason = "unknown"
        async with self.sem:
            for attempt in range(3):
                try:
                    async with self.session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            total = sum(item.get("views", 0) for item in data.get("items", []))
                            self.cache[ckey] = total
                            self.failed_commons.discard(file_title)
                            return total
                        if resp.status == 404:
                            self.cache[ckey] = 0
                            self.failed_commons.discard(file_title)
                            return 0  # genuinely never viewed — not a failure
                        last_reason = f"HTTP {resp.status}"
                        await asyncio.sleep(1.0 * (attempt + 1))
                except asyncio.TimeoutError:
                    last_reason = "timeout"
                    await asyncio.sleep(1.0 * (attempt + 1))
                except aiohttp.ClientError as e:
                    last_reason = f"{type(e).__name__}: {e}"
                    await asyncio.sleep(1.0 * (attempt + 1))
        self.failed_commons.add(file_title)
        self._record_pageview_failure("commons", last_reason)
        return 0


def _gini(values):
    """0 = everyone uploaded the same amount, 1 = one person uploaded everything."""
    v = sorted(values)
    n, total = len(v), sum(v)
    if n == 0 or total == 0:
        return 0.0
    cum = sum((i + 1) * x for i, x in enumerate(v))
    return round((2 * cum) / (n * total) - (n + 1) / n, 3)


def _spread(counts, newcomers, n_uploads):
    """Summary of how contribution is spread across a group of uploaders."""
    vals = sorted(counts.values(), reverse=True)
    n = len(vals)
    if not n:
        return {"uploaders": 0, "uploads": 0, "newcomers": 0, "newcomer_percentage": 0,
                "mean_per_uploader": 0, "median_per_uploader": 0, "max_per_uploader": 0,
                "top_uploader_share": 0, "single_upload_uploaders": 0, "gini": 0}
    mid = n // 2
    median = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2
    return {
        "uploaders": n,
        "uploads": n_uploads,
        "newcomers": len(newcomers),
        "newcomer_percentage": round(len(newcomers) / n * 100, 1),
        "mean_per_uploader": round(n_uploads / n, 1),
        "median_per_uploader": median,
        "max_per_uploader": vals[0],
        "top_uploader_share": round(vals[0] / n_uploads * 100, 1) if n_uploads else 0,
        "single_upload_uploaders": sum(1 for x in vals if x == 1),
        "gini": _gini(vals),
    }


def build_uploader_stats(country_files, upload_info, newcomer_users, registrations):
    """Per-country (and overall) uploader table plus spread statistics.

    country_files: {country: set(file titles)}; upload_info: {title: {"user", "timestamp"}};
    newcomer_users: set of usernames flagged as newcomers; registrations: {user: mw timestamp}.
    A person who uploaded to several countries appears in each country's table."""
    def reg_date(u):
        d = parse_mw_timestamp(registrations.get(u))
        return d.date().isoformat() if d else None

    def summarise(files):
        counts = {}
        for f in files:
            u = (upload_info.get(f) or {}).get("user")
            if u:
                counts[u] = counts.get(u, 0) + 1
        new = {u for u in counts if u in newcomer_users}
        stats = _spread(counts, new, sum(counts.values()))
        users = [{"user": u, "uploads": c, "newcomer": u in newcomer_users, "registered": reg_date(u)}
                 for u, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        return stats, users

    countries = []
    for name, files in sorted(country_files.items(), key=lambda kv: len(kv[1]), reverse=True):
        if not files:
            continue
        stats, users = summarise(files)
        countries.append({"name": name, **stats, "users": users})
    all_files = set().union(*country_files.values()) if country_files else set()
    g_stats, g_users = summarise(all_files)
    return {"overall": {**g_stats, "users": g_users}, "countries": countries}


async def build_snapshot(year: int, sample_cap, full_census: bool, out_dir: Path, concurrency: int = 3, fresh: bool = False, winners_config=None):
    root = f"Category:Images from Wiki Loves Africa {year}"
    started = time.time()

    async with aiohttp.ClientSession() as session:
        cache_path = out_dir / ".cache" / f"{year}_pageviews.json"
        if fresh and cache_path.exists():
            cache_path.unlink()
        client = CommonsClient(session, concurrency=concurrency, cache_path=cache_path)

        print(f"[{year}] discovering subcategories of {root}...", file=sys.stderr)
        top_subcats = await client.category_members(root, "subcat")
        if not top_subcats:
            print(f"[{year}] no subcategories found — category may not exist for this year.", file=sys.stderr)
            return None

        # Cross-check figure, matching the exact definition used in this project's own
        # verified Quarry queries (cl_to = root category, page_namespace = 6, direct
        # membership only — not the recursive per-country walk this script otherwise
        # uses). Kept as a separate field rather than replacing the country-based total,
        # since only the country walk carries per-country attribution.
        root_direct_files = await client.category_members(root, "file")
        root_direct_file_count = len(root_direct_files)
        print(f"[{year}] {root_direct_file_count} files directly in the flat root category (cross-check figure)", file=sys.stderr)

        before_count = len(top_subcats)
        top_subcats = [s for s in top_subcats if not any(p in s["title"].lower() for p in IGNORED_INDEX_PATTERNS)]
        if len(top_subcats) < before_count:
            print(f"[{year}] ignored {before_count - len(top_subcats)} navigation/index categor(ies), e.g. '... by country'", file=sys.stderr)

        country_branches = [s for s in top_subcats if not is_special_bucket(s["title"])]
        special_branches = [s for s in top_subcats if is_special_bucket(s["title"])]

        print(f"[{year}] {len(country_branches)} country branches, {len(special_branches)} special buckets. Walking file trees...", file=sys.stderr)

        country_files: dict = {}
        branch_titles: dict = {}  # cleaned branch name -> the real Commons category titles behind it
        for branch in country_branches:
            name = clean_country_name(branch["title"], year)
            files = await client.walk_files_recursive(branch["title"])
            country_files[name] = country_files.get(name, set()) | files
            branch_titles.setdefault(name, []).append(branch["title"])
            print(f"  {name}: {len(files)} files", file=sys.stderr)

        pending_files = set()
        for branch in special_branches:
            pending_files |= await client.walk_files_recursive(branch["title"])

        # Auto-merge variant branch names into the real country they refer to.
        merged_country_files: dict = {}
        country_categories: dict = {}  # canonical country -> sorted Commons category titles
        for name, files in country_files.items():
            canonical = canonical_country_name(name)
            if canonical != name:
                print(f"  merged '{name}' into '{canonical}'", file=sys.stderr)
            merged_country_files[canonical] = merged_country_files.get(canonical, set()) | files
            country_categories.setdefault(canonical, set()).update(branch_titles.get(name, []))
        country_files = merged_country_files

        all_unique_files = set().union(*country_files.values()) if country_files else set()
        overlap_with_pending = all_unique_files & pending_files
        if overlap_with_pending:
            print(f"[{year}] {len(overlap_with_pending)} files are tagged with a country AND still in the pending bucket (real unsorted count is smaller)", file=sys.stderr)
        total = len(all_unique_files)

        countries_sorted = sorted(
            ((name, files) for name, files in country_files.items() if len(files) > 0),
            key=lambda kv: len(kv[1]), reverse=True
        )

        print(f"[{year}] fetching contributor usernames and upload timestamps for {len(all_unique_files)} files...", file=sys.stderr)
        upload_info = await client.uploaders_bulk(sorted(all_unique_files))
        reuploaded = [v for v in upload_info.values() if v.get("latest_user") and v["latest_user"] != v.get("user")]
        if reuploaded:
            # Credit goes to the original uploader; these files have a newer version by someone else.
            by_user = {}
            for v in reuploaded:
                by_user[v["latest_user"]] = by_user.get(v["latest_user"], 0) + 1
            top = ", ".join(f"{u} ({n})" for u, n in sorted(by_user.items(), key=lambda kv: -kv[1])[:5])
            print(f"[{year}] {len(reuploaded)} files have a newer version by another user; credited to the original uploader. "
                  f"Re-uploaders not credited: {top}", file=sys.stderr)

        # Estimate campaign start AND end from real upload timestamps (skip a few
        # of the very earliest/latest in case of stray outlier uploads), so this
        # works automatically for any year without hardcoded dates.
        timestamps = sorted(t for t in (parse_mw_timestamp(v.get("timestamp")) for v in upload_info.values()) if t)
        campaign_start = None
        campaign_end = None
        campaign_source = None
        new_account_count = 0
        new_account_percentage = 0
        flagged_set = set()
        registrations = {}
        official = CAMPAIGN_DATES.get(year)
        if official:
            campaign_start = datetime.strptime(official[0], "%Y-%m-%d")
            campaign_end = datetime.strptime(official[1], "%Y-%m-%d") + timedelta(days=1) - timedelta(seconds=1)
            campaign_source = "official"
        elif timestamps:
            # No official dates: use the 5th-95th percentile of upload dates so a few
            # stragglers (files re-categorised or re-uploaded years later) can't
            # stretch the window across a decade.
            campaign_start = timestamps[int(len(timestamps) * 0.05)]
            campaign_end = timestamps[min(len(timestamps) - 1, int(len(timestamps) * 0.95))]
            campaign_source = "estimated"
        # Credit only files uploaded during (or shortly after) the contest.
        upload_info, late_uploads = split_late_uploads(upload_info, campaign_end)
        if late_uploads:
            by_user = {}
            for v in late_uploads.values():
                by_user[v["user"]] = by_user.get(v["user"], 0) + 1
            top = ", ".join(f"{u} ({n})" for u, n in sorted(by_user.items(), key=lambda kv: -kv[1])[:8])
            print(f"[{year}] {len(late_uploads)} files were first uploaded more than {LATE_UPLOAD_GRACE_DAYS} days after the contest "
                  f"(later additions to the category); counted as media, uploader not credited: {top}", file=sys.stderr)
        contributors = sorted({v["user"] for v in upload_info.values() if v.get("user")})
        if campaign_start:
            cutoff_start = campaign_start - timedelta(days=NEWCOMER_LEAD_DAYS)
            print(f"[{year}] campaign window: {campaign_start.date()} to {campaign_end.date()} ({campaign_source})", file=sys.stderr)

            print(f"[{year}] checking account registration dates for {len(contributors)} contributors...", file=sys.stderr)
            registrations = await client.users_registration_bulk(contributors)
            flagged = []
            for user, reg in registrations.items():
                reg_dt = parse_mw_timestamp(reg)
                if reg_dt and cutoff_start <= reg_dt <= campaign_end:
                    flagged.append(user)
            flagged_set = set(flagged)
            new_account_count = len(flagged)
            new_account_percentage = round(new_account_count / len(contributors) * 100, 2) if contributors else 0
            print(f"[{year}] {new_account_count} contributors ({new_account_percentage}%) opened their account within ~1 month before or during the campaign", file=sys.stderr)

        print(f"[{year}] fetching cross-wiki usage for {len(all_unique_files)} files...", file=sys.stderr)
        usage_map_detailed = await client.globalusage_detailed_bulk(sorted(all_unique_files))
        usage_summary = summarise_usage(usage_map_detailed, total)
        total_usage_entries = usage_summary["total_usage_entries"]
        files_used_count = usage_summary["files_used_count"]
        usage_by_wiki = usage_summary["by_wiki"]
        files_used_percentage = usage_summary["files_used_percentage"]
        print(f"[{year}] {len(contributors)} contributors, {files_used_count} files used across {len(usage_by_wiki)} wikis ({total_usage_entries} total usages)", file=sys.stderr)

        # Winners. If the hand-written config lists this year, use it (international prizes vs.
        # national community prizes). Otherwise fall back to guessing Commons' own winners category.
        file_to_country = {}
        for name, files in country_files.items():
            for f in files:
                file_to_country[f] = name

        winner_records = []
        winners_category_used = None
        cfg = load_winners_config(winners_config, year)
        if cfg is not None:
            winner_records, empty_sources, skipped_subcats = await resolve_configured_winners(client, cfg)
            winners_category_used = str(winners_config)
            for src, subs in skipped_subcats:
                print(f"[{year}] NOTE: '{src}' has {len(subs)} sub-categor{'y' if len(subs) == 1 else 'ies'} NOT included: "
                      f"{'; '.join(x.replace('Category:', '') for x in subs)}. List one as its own entry to include it, "
                      f"or use recursive: true.", file=sys.stderr)
            for src in empty_sources:
                print(f"[{year}] WARNING: winners config entry '{src}' holds no files (typo, or category empty).", file=sys.stderr)
        else:
            winners_category_candidates = [
                f"Category:Wiki Loves Africa {year} winning pictures",
                f"Category:Wiki Loves Africa {year} Winners",
                f"Category:Wiki Loves Africa {year} winners",
            ]
            for cat in winners_category_candidates:
                members = await client.category_members(cat, "file")
                if members:
                    winner_records = [{"title": m["title"], "scope": None, "prize_country": None, "prize": None} for m in members]
                    winners_category_used = cat
                    break

        winner_titles = sorted({r["title"] for r in winner_records})
        winners = []
        if winner_titles:
            n_intl = sum(1 for r in winner_records if r["scope"] == "international")
            n_nat = sum(1 for r in winner_records if r["scope"] == "national")
            print(f"[{year}] {len(winner_records)} winner entries from {winners_category_used} "
                  f"({n_intl} international, {n_nat} national), fetching details...", file=sys.stderr)
            w_uploaders = await client.uploaders_bulk(winner_titles)
            w_usage = await client.globalusage_detailed_bulk(winner_titles)
            w_thumbs = await client.thumbnails_bulk(winner_titles, width=500)
            w_meta = await client.metadata_bulk(winner_titles)
            for r in winner_records:
                t = r["title"]
                usage_entries = w_usage.get(t, [])
                core_usage = [e for e in usage_entries if is_core_wiki(e.get("wiki"))]
                winners.append({
                    "title": t,
                    "scope": r["scope"],
                    "prize_country": r["prize_country"],
                    "prize": r["prize"],
                    "uploader": (w_uploaders.get(t) or {}).get("user"),
                    "country": file_to_country.get(t),
                    "year": year,
                    "license": (w_meta.get(t) or {}).get("license", "Unknown"),
                    "author": (w_meta.get(t) or {}).get("author") or (w_uploaders.get(t) or {}).get("user"),
                    "thumb": w_thumbs.get(t, ""),
                    "usage": usage_entries,
                    "core_usage_count": len(core_usage),
                })
        else:
            print(f"[{year}] no winners found (no config entry for this year and no known winners category) — skipping winners.", file=sys.stderr)

        # Build the ranking pool for "top viewed" — full census means every file.
        pool = []
        for name, files in countries_sorted:
            files_list = sorted(files)
            take = files_list if full_census else files_list[: (sample_cap or 20)]
            for f in take:
                pool.append((f, name))

        print(f"[{year}] measuring Commons-page views for {len(pool)} files ({'full census' if full_census else f'sampled, cap={sample_cap}'})...", file=sys.stderr)

        results = []
        CHUNK = 200

        async def measure(titles):
            """Measure a batch, never waiting forever: a stalled batch is abandoned after 3 minutes and retried later."""
            try:
                return await asyncio.wait_for(asyncio.gather(*[client.pageviews(t, year) for t in titles]), timeout=180)
            except asyncio.TimeoutError:
                # Lookups that finished are already in the cache; the rest are marked failed so the
                # retry rounds below (or the next run) pick them up instead of counting them as 0.
                missing = [t for t in titles if f"u|{t}" not in client.cache]
                client.failed_commons.update(missing)
                print(f"  (a batch was slow: {len(missing)} of {len(titles)} lookups left for the retry rounds)", file=sys.stderr)
                return [client.cache.get(f"u|{t}", 0) for t in titles]

        # Each file only needs measuring once, even when it sits in several country lists.
        unique_titles = sorted({t for t, _ in pool})
        if len(unique_titles) < len(pool):
            print(f"[{year}] {len(unique_titles)} distinct files to measure ({len(pool) - len(unique_titles)} repeats skipped)", file=sys.stderr)
        for i in range(0, len(unique_titles), CHUNK):
            await measure(unique_titles[i:i + CHUNK])
            client.save_cache()
            print(f"  ...{min(i + CHUNK, len(unique_titles))}/{len(unique_titles)}", file=sys.stderr)

        # Every distinct file was measured above, so this only reads the cache (no network, no waiting).
        for title, country in pool:
            results.append({"title": title, "country": country, "views": client.cache.get(f"u|{title}", 0)})

        # Retry passes: anything that genuinely failed (not zero views) gets
        # up to 3 more rounds, with a cool-down in between, before we give up.
        by_title: dict = {}
        for r in results:
            by_title.setdefault(r["title"], []).append(r)
        for round_no in range(1, 6):
            if not client.failed_commons:
                break
            retry = sorted(client.failed_commons)
            print(f"[{year}] retry round {round_no}: {len(retry)} Commons pageview lookup(s) failed — cooling down 30s then retrying...", file=sys.stderr)
            await asyncio.sleep(30)
            client.failed_commons.clear()  # pageviews() / measure() add back whatever fails again
            for i in range(0, len(retry), CHUNK):
                part = retry[i:i + CHUNK]
                vals = await measure(part)
                for t, v in zip(part, vals):
                    if f"u|{t}" in client.cache:
                        for r in by_title.get(t, []):
                            r["views"] = client.cache[f"u|{t}"]
                client.save_cache()
                print(f"  ...retry {min(i + CHUNK, len(retry))}/{len(retry)}", file=sys.stderr)

        if client.failed_commons:
            print(f"[{year}] WARNING: {len(client.failed_commons)} Commons pageview lookup(s) still failing after retries — they are counted as 0, so totals are slightly undercounted. Re-run the same command to resume and retry only these (successful lookups are cached). Sample reasons: {client.commons_failure_samples}", file=sys.stderr)
        else:
            print(f"[{year}] all Commons pageview lookups succeeded.", file=sys.stderr)

        seen_titles = set()
        deduped_results = []
        for r in results:
            if r["title"] not in seen_titles:
                seen_titles.add(r["title"])
                deduped_results.append(r)
        if len(deduped_results) < len(results):
            print(f"[{year}] removed {len(results) - len(deduped_results)} duplicate file(s) before ranking", file=sys.stderr)

        # "Views" = human visits to the file's own Commons page, i.e. the same
        # figure the Pageviews tool reports for the file. Traffic of the ARTICLES
        # that embed the image is deliberately NOT added in: a photo placed on a
        # busy page (e.g. a wiki Main Page) would be credited with that whole
        # page's traffic, inflating its views by orders of magnitude.
        for r in deduped_results:
            r["commons_views"] = r["views"]
            r["total_views"] = r["views"]
            r["used_on_count"] = len(usage_map_detailed.get(r["title"], []))

        ranked = sorted(deduped_results, key=lambda r: r["total_views"], reverse=True)
        top_ranked = ranked[:20]

        # A genuinely independent ranking, not a filter of the "Most Seen" list —
        # only files with real reuse are even in the running, so a highly-viewed
        # but never-reused file can't crowd out a less-viewed but genuinely used one.
        useful_pool = [r for r in deduped_results if r.get("used_on_count", 0) > 0]
        ranked_useful = sorted(useful_pool, key=lambda r: r["total_views"], reverse=True)
        top_useful = ranked_useful[:20]

        # Videos and audio get their own rankings (they would never reach the overall top 20 among thousands of photos).
        top_media = {kind: [r for r in ranked if media_type_of(r["title"]) == kind][:12] for kind in ("video", "audio")}
        top_media = {k: v for k, v in top_media.items() if v}

        thumb_titles = list({r["title"] for r in top_ranked} | {r["title"] for r in top_useful} | {r["title"] for v in top_media.values() for r in v})
        thumbs = await client.thumbnails_bulk(thumb_titles)
        top_meta = await client.metadata_bulk(thumb_titles)
        for r in top_ranked + top_useful + [r for v in top_media.values() for r in v]:
            r["thumb"] = thumbs.get(r["title"], "")
            m = top_meta.get(r["title"]) or {}
            if m.get("author"):
                r["author"] = m["author"]
            if m.get("license"):
                r["license"] = m["license"]
        sample_total_views = sum(r["total_views"] for r in deduped_results)

        snapshot = {
            "year": year,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_submissions": total,
            "root_category_direct_file_count": root_direct_file_count,
            "sample_method": "full_census" if full_census else "sampled",
            "sample_size": len(pool),
            "media_types": media_type_counts(all_unique_files),
            "countries": [{"name": name, "count": len(files), "types": media_type_counts(files), "categories": sorted(country_categories.get(name, []))} for name, files in countries_sorted],
            "pending_uncategorized": len(pending_files - all_unique_files),
            "top_viewed": top_ranked,
            "top_media": top_media,
            "top_viewed_useful": top_useful,
            "sample_total_views": sample_total_views,
            "contributors_count": len(contributors),
            "contributors": contributors,
            "late_uploads_not_credited": len(late_uploads),
            "campaign_start_estimate": campaign_start.isoformat() if campaign_start else None,
            "campaign_start": campaign_start.date().isoformat() if campaign_start else None,
            "campaign_end": campaign_end.date().isoformat() if campaign_end else None,
            "campaign_window_source": campaign_source,
            "new_account_before_campaign_count": new_account_count,
            "new_account_before_campaign_percentage": new_account_percentage,
            "usage": usage_summary,
            "uploader_stats": build_uploader_stats(country_files, upload_info, flagged_set, registrations),
            "winners": winners,
            "winners_source_category": winners_category_used,
            # Always stored: refresh_views.py re-measures views from this list without re-crawling Commons.
            "sample_pool": [{"title": r["title"], "country": r["country"]} for r in results],
            "pageview_lookups_failed": len(client.failed_commons),
            "api_requests_failed": client.api_failures,
            "views_definition": "Human (agent=user) visits to each file's own Commons page, from max(Jan 1 of year, 2015-07-01) to the run date. Article traffic is not included.",
            "elapsed_seconds": round(time.time() - started, 1),
        }

        if client.api_failures:
            print(f"[{year}] WARNING: {client.api_failures} Commons API request(s) failed after all retries — "
                  f"contributors, usage, licenses or thumbnails may be UNDERCOUNTED in this snapshot. "
                  f"Re-run the same command and compare; do not trust this year until api_requests_failed is 0. "
                  f"Samples: {client.api_failure_samples}", file=sys.stderr)
        else:
            print(f"[{year}] all Commons API requests succeeded.", file=sys.stderr)

        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{year}.json"
        out_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[{year}] wrote {out_path} ({total} submissions, {len(countries_sorted)} participating countries, {len(contributors)} contributors, {len(winners)} winners, {sample_total_views} total views)", file=sys.stderr)
        return snapshot


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--sample", action="store_true",
                    help="Fast, approximate run: only measure views for the first --sample-cap files per country. "
                         "Default is a FULL CENSUS (every file measured).")
    ap.add_argument("--sample-cap", type=int, default=25, help="Files per country when --sample is used")
    ap.add_argument("--full-census", action="store_true", help="Kept for backwards compatibility; full census is now the default")
    ap.add_argument("--concurrency", type=int, default=3, help="Parallel API requests (raise carefully; too high triggers rate limits)")
    ap.add_argument("--fresh", action="store_true", help="Ignore and delete the resume cache, re-measuring every file")
    ap.add_argument("--out-dir", type=Path, default=Path("docs/data"))
    ap.add_argument("--winners-config", type=Path, default=Path("config/winners_config.json"),
                    help="Hand-written list of international and national winners (see load_winners_config)")
    args = ap.parse_args()

    full_census = not args.sample
    asyncio.run(build_snapshot(args.year, args.sample_cap, full_census, args.out_dir, args.concurrency, args.fresh, args.winners_config))


if __name__ == "__main__":
    main()