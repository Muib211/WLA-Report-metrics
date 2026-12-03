#!/usr/bin/env python3
"""
audit_winners.py — List every Commons category that looks like a Wiki Loves Africa
"winners" category, year by year, so they can be checked and normalised.

Why: the winners tab only reads one category per year (the first of three guessed
names). To show national AND international winners, we first need to know what
categories actually exist, how they are named, and how many files each holds.

What it does for each year:
  1. Looks through the year's category tree (two levels deep) and runs a few Commons
     searches for category names mentioning winners, prizes, jury, national, etc.
  2. Reads each category's real file / sub-category counts.
  3. Takes up to 3 sample file names from each likely winners category.
  4. Guesses a scope (national / international) and a country from the name.

Outputs (in --out-dir, default data/):
  winners_category_audit.csv     open in Excel; fill the blank "scope" and "country" columns
  winners_categories.json        the same, as a config template for the dashboard script

Fill "scope" with one of: international, national, ignore.

Usage:
    python scripts/audit_winners.py
    python scripts/audit_winners.py --years 2014 2015 2016
    python scripts/audit_winners.py --out-dir docs/data

Standard library only: no packages to install.
"""

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "WikiAfroDemics-WLAReport/1.0 (https://github.com/muib211; muibshefiu@gmail.com)"
DEFAULT_YEARS = list(range(2014, 2027))

# A category counts as a likely winners category if its name contains any of these.
NAME_KEYWORDS = [
    "winn", "laureat", "award", "prize", "jury", "selected", "finalist", "shortlist",
    "best", "top ", "national", "international", "featured", "honour", "honor", "runner",
]
SEARCH_TERMS = ["winners", "winning", "laureates", "jury", "prize", "award",
                "national", "international", "finalists", "selected"]

COUNTRIES = [
    "Algeria", "Angola", "Benin", "Botswana", "Burkina Faso", "Burundi", "Cameroon", "Cape Verde",
    "Central African Republic", "Chad", "Comoros", "Democratic Republic of the Congo", "Djibouti",
    "Egypt", "Equatorial Guinea", "Eritrea", "Eswatini", "Ethiopia", "Gabon", "Gambia", "Ghana",
    "Guinea-Bissau", "Guinea", "Ivory Coast", "Cote d'Ivoire", "Kenya", "Lesotho", "Liberia", "Libya",
    "Madagascar", "Malawi", "Mali", "Mauritania", "Mauritius", "Mayotte", "Morocco", "Mozambique",
    "Namibia", "Niger", "Nigeria", "Republic of the Congo", "Reunion", "Réunion", "Rwanda",
    "Sao Tome and Principe", "Senegal", "Seychelles", "Sierra Leone", "Somalia", "South Africa",
    "South Sudan", "Sudan", "Tanzania", "Togo", "Tunisia", "Uganda", "Western Sahara", "Zambia",
    "Zimbabwe", "Haiti",
]
COUNTRIES.sort(key=len, reverse=True)  # longest first, so "South Sudan" wins over "Sudan"


def api(params: dict) -> dict:
    """One Commons API call, with patient retries (429s need real waiting)."""
    params = dict(params)
    params.setdefault("format", "json")
    url = COMMONS_API + "?" + urlencode(params)
    last = "unknown"
    for attempt in range(6):
        try:
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if "error" in data:
                print(f"  API error for {params}: {data['error']}", file=sys.stderr)
                return {}
            return data
        except HTTPError as e:
            last = f"HTTP {e.code}"
        except (URLError, TimeoutError, json.JSONDecodeError) as e:
            last = type(e).__name__
        time.sleep(min(2 ** attempt, 20))
    print(f"  request failed after retries ({last}): {params.get('action')} {params.get('list') or params.get('prop')}", file=sys.stderr)
    return {}


def subcategories(cat: str) -> list:
    out, cont = [], None
    while True:
        params = {"action": "query", "list": "categorymembers", "cmtitle": cat, "cmtype": "subcat", "cmlimit": "500"}
        if cont:
            params["cmcontinue"] = cont
        data = api(params)
        out.extend(m["title"] for m in data.get("query", {}).get("categorymembers", []))
        cont = data.get("continue", {}).get("cmcontinue")
        if not cont:
            return out


def category_tree(seed: str, depth: int = 2) -> set:
    """The seed's sub-categories, `depth` levels down. The seed itself is not included."""
    found, frontier = set(), [seed]
    for _ in range(depth):
        nxt = []
        for cat in frontier:
            for sub in subcategories(cat):
                if sub not in found:
                    found.add(sub)
                    nxt.append(sub)
        frontier = nxt
    return found


def search_categories(year: int) -> set:
    found = set()
    for term in SEARCH_TERMS:
        data = api({"action": "query", "list": "search", "srnamespace": "14", "srlimit": "50",
                    "srsearch": f'"Wiki Loves Africa {year}" {term}'})
        for hit in data.get("query", {}).get("search", []):
            found.add(hit["title"])
    return found


def category_info(titles: list) -> dict:
    """{title: {"files": n, "subcats": n, "exists": bool}} in batches of 50."""
    out = {}
    for i in range(0, len(titles), 50):
        batch = titles[i:i + 50]
        data = api({"action": "query", "prop": "categoryinfo", "titles": "|".join(batch)})
        for page in data.get("query", {}).get("pages", {}).values():
            info = page.get("categoryinfo") or {}
            out[page["title"]] = {"files": info.get("files", 0), "subcats": info.get("subcats", 0),
                                  "exists": "missing" not in page}
    return out


def sample_files(cat: str, n: int = 3) -> list:
    data = api({"action": "query", "list": "categorymembers", "cmtitle": cat, "cmtype": "file", "cmlimit": str(n)})
    return [m["title"] for m in data.get("query", {}).get("categorymembers", [])]


def is_candidate(title: str) -> bool:
    low = title.lower()
    return any(k in low for k in NAME_KEYWORDS)


def guess_scope(title: str) -> str:
    low = title.lower()
    if "international" in low:
        return "international"
    if "national" in low or guess_country(title):
        return "national"
    return ""


def guess_country(title: str) -> str:
    for c in COUNTRIES:
        if re.search(r"\b" + re.escape(c) + r"\b", title, re.IGNORECASE):
            return c
    return ""


def relevant(title: str, year: int) -> bool:
    low = title.lower()
    return "wiki loves africa" in low and str(year) in low


def audit_year(year: int) -> list:
    print(f"[{year}] looking through the category tree and searching Commons...", file=sys.stderr)
    via = {}
    for seed in (f"Category:Wiki Loves Africa {year}", f"Category:Images from Wiki Loves Africa {year}"):
        for t in category_tree(seed):
            via.setdefault(t, "category tree")
    for t in search_categories(year):
        if relevant(t, year):
            via.setdefault(t, "search")
    # Winners categories sometimes sit directly under the contest category with the year
    # in the name only; the candidate names below make sure we always try these.
    for guess in (f"Category:Wiki Loves Africa {year} winning pictures", f"Category:Wiki Loves Africa {year} Winners",
                  f"Category:Wiki Loves Africa {year} winners"):
        via.setdefault(guess, "known pattern")

    info = category_info(sorted(via))
    rows = []
    for title in sorted(via):
        i = info.get(title, {"files": 0, "subcats": 0, "exists": False})
        if not i["exists"]:
            continue
        cand = is_candidate(title)
        samples = sample_files(title) if cand and i["files"] else []
        rows.append({
            "year": year, "category": title, "files": i["files"], "subcats": i["subcats"],
            "found_via": via[title], "likely_winners": "yes" if cand else "",
            "scope_guess": guess_scope(title) if cand else "", "country_guess": guess_country(title) if cand else "",
            "sample_files": " | ".join(s.replace("File:", "") for s in samples),
            "scope": "", "country": "", "notes": "",
        })
    rows.sort(key=lambda r: (r["likely_winners"] != "yes", r["category"]))
    n = sum(1 for r in rows if r["likely_winners"] == "yes")
    print(f"[{year}] {len(rows)} categories examined, {n} look like winners categories.", file=sys.stderr)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", type=int, nargs="+", default=DEFAULT_YEARS)
    ap.add_argument("--out-dir", type=Path, default=Path("data"))
    args = ap.parse_args()

    all_rows = []
    for y in args.years:
        all_rows.extend(audit_year(y))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    fields = ["year", "category", "files", "subcats", "found_via", "likely_winners", "scope_guess",
              "country_guess", "sample_files", "scope", "country", "notes"]
    csv_path = args.out_dir / "winners_category_audit.csv"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel reads accents
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(all_rows)

    template = {}
    for r in all_rows:
        if r["likely_winners"] == "yes" and (r["files"] or r["subcats"]):
            template.setdefault(str(r["year"]), []).append(
                {"category": r["category"], "scope": r["scope_guess"], "country": r["country_guess"],
                 "files": r["files"]})
    json_path = args.out_dir / "winners_categories.json"
    json_path.write_text(json.dumps(template, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {csv_path} and {json_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
