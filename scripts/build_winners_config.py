#!/usr/bin/env python3
"""
build_winners_config.py - Build config/winners_config.json from Commons itself.

For every year it:
  * INTERNATIONAL: uses Category:Wiki Loves Africa <year> winning pictures (or "Winners" / "winners")
    if that category exists and holds files directly. Years without it get no international entry.
  * NATIONAL: reads the wikitext of "Commons:Wiki Loves Africa <year>/National winners", takes each
    country heading as the country, and every File: on that page under the heading as that
    country's winners. Years without such a page get no national entries.

It never overwrites your hand-written config. It writes config/winners_config.generated.json and a
readable report (config/winners_report.txt). Check them, then copy what you want into
config/winners_config.json (or run with --merge to add years that are not in it yet).

Usage:
    py scripts/build_winners_config.py
    py scripts/build_winners_config.py --years 2022 2023
    py scripts/build_winners_config.py --merge
    py scripts/build_winners_config.py --years 2026 --replace   # overwrite one year's block

Standard library only.
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode
from urllib.request import Request, urlopen

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "WikiAfroDemics-WLAReport/1.0 (https://github.com/muib211; muibshefiu@gmail.com)"
DEFAULT_YEARS = list(range(2014, 2027))

INTERNATIONAL_CATEGORY_PATTERNS = [
    "Category:Wiki Loves Africa {year} winning pictures",
    "Category:Wiki Loves Africa {year} winners",
    "Category:Wiki Loves Africa {year} Winners",
    "Category:Wiki Loves Africa {year} winning images",
    "Category:Wiki Loves Africa {year} winning photos",
    "Category:Winners of Wiki Loves Africa {year}",
    "Category:Wiki Loves Africa {year} international winners",
]
INTERNATIONAL_PAGE_PATTERNS = [
    "Commons:Wiki Loves Africa {year}/Winners",
    "Commons:Wiki Loves Africa {year}/International winners",
]
NATIONAL_PAGE_PATTERNS = [
    "Commons:Wiki Loves Africa {year}/National winners",
    "Commons:Wiki Loves Africa {year}/National Winners",
    "Commons:Wiki Loves Africa {year}/National winners and runners up",
]

FILE_RE = re.compile(
    r"(?:File|Image|Fichier):([^|\]\n<>{}\[]+?\.(?:jpe?g|png|gif|tiff?|webp|webm|ogv|ogg|oga|opus|mp3|wav|flac|mp4|mov|mpe?g|mkv|pdf))",
    re.IGNORECASE,
)
HEADING_RE = re.compile(r"^(={2,5})\s*(.+?)\s*\1\s*$", re.MULTILINE)
SKIP_HEADINGS = {"see also", "notes", "note", "references", "external links", "contents", "links",
                 "winners", "national winners", "results", "introduction", "about", "gallery",
                 "jury", "prizes", "prize", "runners up", "runner-up", "runners-up", "honourable mentions"}


def api(params):
    params = dict(params)
    params.setdefault("format", "json")
    url = COMMONS_API + "?" + urlencode(params)
    last = "unknown"
    for attempt in range(6):
        try:
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as e:
            last = f"HTTP {e.code}"
        except (URLError, TimeoutError, json.JSONDecodeError) as e:
            last = type(e).__name__
        time.sleep(min(2 ** attempt, 20))
    print(f"  request failed after retries ({last})", file=sys.stderr)
    return None


def category_files(cat):
    """Direct files of a category, or None if the request failed."""
    out, cont = [], None
    while True:
        params = {"action": "query", "list": "categorymembers", "cmtitle": cat, "cmtype": "file", "cmlimit": "500"}
        if cont:
            params["cmcontinue"] = cont
        data = api(params)
        if data is None:
            return None
        out.extend(m["title"] for m in data.get("query", {}).get("categorymembers", []))
        cont = data.get("continue", {}).get("cmcontinue")
        if not cont:
            return out


def page_wikitext(title):
    """Wikitext of a page (redirects followed), or None if it does not exist / failed."""
    data = api({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                "redirects": "1", "titles": title, "formatversion": "2"})
    if not data:
        return None
    pages = data.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return None
    revs = pages[0].get("revisions") or []
    if not revs:
        return None
    return revs[0].get("slots", {}).get("main", {}).get("content")


COUNTRIES = [
    "Algeria", "Angola", "Benin", "Botswana", "Burkina Faso", "Burundi", "Cameroon", "Cape Verde",
    "Central African Republic", "Chad", "Comoros", "Democratic Republic of the Congo", "Djibouti",
    "Egypt", "Equatorial Guinea", "Eritrea", "Eswatini", "Ethiopia", "Gabon", "Gambia", "Ghana",
    "Guinea-Bissau", "Guinea", "Ivory Coast", "Kenya", "Lesotho", "Liberia", "Libya",
    "Madagascar", "Malawi", "Mali", "Mauritania", "Mauritius", "Mayotte", "Morocco", "Mozambique",
    "Namibia", "Niger", "Nigeria", "Republic of the Congo", "Reunion", "Rwanda",
    "Sao Tome and Principe", "Senegal", "Seychelles", "Sierra Leone", "Somalia", "South Africa",
    "South Sudan", "Sudan", "Tanzania", "Togo", "Tunisia", "Uganda", "Western Sahara", "Zambia",
    "Zimbabwe", "Haiti", "Brazil",
]
# spellings seen on the Commons pages -> the country they mean
COUNTRY_ALIASES = {
    "guinée": "Guinea", "sénégal": "Senegal", "centrafrique": "Central African Republic",
    "central africa republic": "Central African Republic", "central african rep": "Central African Republic",
    "dr congo": "Democratic Republic of the Congo", "drc": "Democratic Republic of the Congo",
    "democratic republic of congo": "Democratic Republic of the Congo",
    "republic of congo": "Republic of the Congo", "congo brazzaville": "Republic of the Congo",
    "côte d'ivoire": "Ivory Coast", "cote d'ivoire": "Ivory Coast", "côte d’ivoire": "Ivory Coast",
    "bostwana": "Botswana", "botswanna": "Botswana", "democratic republic of the congo": "Democratic Republic of the Congo",
    "réunion": "Reunion", "cabo verde": "Cape Verde", "swaziland": "Eswatini",
}
# words that mean "this is a community / region, not a country" - kept under its own name
COMMUNITY_WORDS = re.compile(r"igbo|igala|tyap|fulfulde|delta|senior|creatives|heritage|northern|riverine|market|"
                             r"hausa|yoruba|user group heritage", re.IGNORECASE)
# sub-headings under a country that are NOT winners / ARE the winners
EXCLUDE_SECTION = re.compile(r"other|honou?rable|runner|mention|shortlist|finalist|high[- ]quality|selected|jury|"
                             r"participa|all entries|remaining", re.IGNORECASE)
INCLUDE_SECTION = re.compile(r"winner|best|prize|place|top|first|1st|laureat", re.IGNORECASE)


# one label per community, however the pages spell it (Igbo / Igbo Wikimedians / Wikimedia Igbo ...)
COMMUNITY_LABELS = [
    (re.compile(r"igbo", re.I), "Igbo Community"),
    (re.compile(r"igala", re.I), "Igala Community"),
    (re.compile(r"tyap", re.I), "Tyap Community"),
    (re.compile(r"fulfulde", re.I), "Fulfulde Community"),
    (re.compile(r"yoruba", re.I), "Yoruba Community"),
    (re.compile(r"hausa", re.I), "Hausa Community"),
    (re.compile(r"niger\s+delta\s+heritage", re.I), "Niger Delta Heritage Collective"),
    (re.compile(r"niger\s+delta", re.I), "Niger Delta Community"),
    (re.compile(r"senior", re.I), "Wiki For Senior Citizens Network"),
    (re.compile(r"open\s+creatives", re.I), "Open Creatives Africa"),
    (re.compile(r"market\s+and\s+riverine|kogi|benue", re.I), "Kogi and Benue State"),
]


def clean_heading(text):
    t = re.sub(r"\[\[(?:File|Image|Fichier):[^\]]*\]\]", " ", text, flags=re.IGNORECASE)   # flag icons
    t = re.sub(r"\{\{\s*(?:flag(?:icon)?|flagcountry)\s*\|\s*([^}|]+)[^}]*\}\}", r"\1", t, flags=re.IGNORECASE)
    t = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]", r"\1", t)       # [[a|b]] -> b
    t = re.sub(r"\{\{[^}]*\}\}", "", t)                              # other templates
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"\b\d+\s*px\b", " ", t, flags=re.IGNORECASE)         # "20px" left from flag images
    t = t.replace("\'\'\'", "").replace("\'\'", "")
    t = re.sub(r"wiki\s+loves\s+africa\s*(?:20\d\d)?", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:winners?\s+from|winners?\s+of|winners?\s+in|in|from)\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\bwikimedian?s?\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip(" :-\u2013\u2014.")
    return t.strip()


def canonical_country(name):
    """(canonical_name, is_known). A real country maps to its standard name (Guinée -> Guinea);
    communities and anything unrecognised keep their cleaned name and are flagged in the report."""
    low = name.lower()
    for rx, label in COMMUNITY_LABELS:
        if rx.search(name):
            return label, True
    if not COMMUNITY_WORDS.search(name):
        for alias, country in COUNTRY_ALIASES.items():
            if alias in low:
                return country, True
        for c in sorted(COUNTRIES, key=len, reverse=True):
            if re.search(r"\b" + re.escape(c) + r"\b", name, re.IGNORECASE):
                return c, True
    return name, False


MEDIA_EXT_RE = re.compile(r"\.(?:jpe?g|png|gif|tiff?|webp|webm|ogv|ogg|oga|opus|mp3|wav|flac|mp4|mov|mpe?g|mkv|pdf)\s*$", re.IGNORECASE)
TOP_N = 3          # national prizes: 1st, 2nd, 3rd


_INVISIBLE_RE = re.compile("[\u200b\u200c\u200d\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00a0]")


def _normal_title(name):
    name = _INVISIBLE_RE.sub(" ", name)                   # left-to-right marks etc. pasted into page text
    name = re.split(r"\[\[|\{\{", name)[0].strip()        # 'x.jpg[[File:x.jpg' -> 'x.jpg'
    while re.match(r"^(?:File|Image|Fichier)\s*:\s*", name, flags=re.IGNORECASE):   # 'File:File:x.jpg'
        name = re.sub(r"^(?:File|Image|Fichier)\s*:\s*", "", name, flags=re.IGNORECASE)
    if re.search(r"%[0-9A-Fa-f]{2}", name):          # 'Crabe %C3%A0 Bonoua' is 'Crabe à Bonoua'
        name = unquote(name)
    return "File:" + re.sub(r"\s+", " ", name.replace("_", " ")).strip()


_BOLD_NUM_RE = re.compile(r"'''\s*0?(\d{1,2})\s*'''")
_GREEN_RE = re.compile(r"\[\[(?:File|Image):\s*(\d{1,2})\s*green\.svg", re.IGNORECASE)
_ORDINAL_RE = re.compile(r"^[\s'\":\-]*(?:ex[\s\-]*aequo[\s'\":\-]*)?(\d{1,2})\s*(?:st|nd|rd|th|er|ere|ère|ème|eme|e)\b",
                         re.IGNORECASE)


def rank_of(caption):
    """The place a gallery caption gives its picture: 1, 2, 3 ...; 0 for a special prize ('Best ...');
    None if the caption has no ranking. Understands medal icons, '1st' / '2nd' / '1er' / '2eme',
    '1st place', a bold number ('01') and green number icons (File:3 green.svg)."""
    m = _GREEN_RE.search(caption)
    if m:
        return int(m.group(1))
    low = caption.lower()
    m = re.search(r"\b(gold|silver|bronze)\s+medal", low)       # also copes with 'Silver  medal_icon.svg'
    if m:
        return {"gold": 1, "silver": 2, "bronze": 3}[m.group(1)]
    # special prizes: jury's favourite (heart icon), video winner (green video icon)
    if re.search(r"wikiheart|coup\s+de\s+c(?:o|\u0153|oe)ur|jury'?s?\s+favou?rite|green\s+icon\s*-\s*video", low):
        return 0
    m = _BOLD_NUM_RE.search(caption)
    if m:
        return int(m.group(1))
    plain = re.sub(r"\[\[(?:File|Image):[^\]]*\]\]", " ", caption, flags=re.IGNORECASE)
    m = _ORDINAL_RE.match(plain)
    if m:
        return int(m.group(1))
    if re.match(r"^[\s'\":\-]*best\b", plain, re.IGNORECASE):
        return 0
    return None


def pick_winners(section, notes=None, label=""):
    """Winning files of one country's section.

    Gallery lines are read with or without a 'File:' prefix. Where pictures are ranked, the winners are
    places 1-3 (plus special prizes such as 'Best Artwork'); 4th place and below are not winners.
    Where nothing is ranked and there are more than 3 pictures, the first 3 in page order are taken
    (galleries are listed best-first) and a note is added so it can be checked."""
    entries, seen, in_gallery = [], set(), False
    for line in section.splitlines():
        low = line.lower()
        if "<gallery" in low:
            in_gallery = True
            line = re.sub(r"<gallery[^>]*>", "", line, flags=re.IGNORECASE)
        closes = "</gallery" in low
        if closes:
            line = re.sub(r"</gallery\s*>", "", line, flags=re.IGNORECASE)
        if in_gallery:
            head, sep, caption = line.partition("|")
            head = _INVISIBLE_RE.sub(" ", head).strip()
            if head and not head.startswith(("[", "{", "<", "=", "'")) and MEDIA_EXT_RE.search(re.split(r"\[\[|\{\{", head)[0].strip()):
                title = _normal_title(head)
                if not is_icon_name(title) and title not in seen:
                    seen.add(title)
                    entries.append((title, rank_of(caption) if sep else None))
        else:
            for m in FILE_RE.finditer(line):
                title = _normal_title(m.group(1))
                if not is_icon_name(title) and title not in seen:
                    seen.add(title)
                    entries.append((title, None))
        if closes:
            in_gallery = False
    if any(r is not None for _, r in entries):
        return [t for t, r in entries if r is not None and (r == 0 or 1 <= r <= TOP_N)]
    if len(entries) > TOP_N:
        if notes is not None:
            notes.append(f"{label}: {len(entries)} unranked pictures - took the first {TOP_N} in page order; please check")
        return [t for t, _ in entries[:TOP_N]]
    return [t for t, _ in entries]


def parse_national(wikitext, notes=None):
    """{country: [File:..., ...]}.

    Headings give the country. A sub-heading like "Here are the three best winners" belongs to the
    country above it; one like "Other high-quality images" is skipped (those are not winners)."""
    result = {}
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.DOTALL)         # e.g. '=== Botswana === <!--T:2-->'
    wikitext = re.sub(r"</?translate>|<languages\s*/>", "", wikitext)
    heads = list(HEADING_RE.finditer(wikitext))
    current = None
    for i, h in enumerate(heads):
        raw = clean_heading(h.group(2))
        end = heads[i + 1].start() if i + 1 < len(heads) else len(wikitext)
        section = wikitext[h.end():end]
        if not raw or raw.lower() in SKIP_HEADINGS:
            continue
        if EXCLUDE_SECTION.search(raw) and not canonical_country(raw)[1]:
            continue                                  # honourable mentions etc.: not winners
        if INCLUDE_SECTION.search(raw) and not canonical_country(raw)[1] and current:
            target = current                          # "the three best winners": counts for the country above
        else:
            target, _ = canonical_country(raw)
            current = target
        files = pick_winners(section, notes, raw)
        if files:
            lst = result.setdefault(target, [])
            for f in files:
                if f not in lst:
                    lst.append(f)
    return result


# Page furniture that is not a winning picture: vector icons are always dropped (the regex above has no
# svg), and so are small raster icons / medals / numbers used to rank the entries.
ICON_WORDS = {"icon", "medal", "badge", "logo", "number", "rank", "trophy", "award", "star", "ribbon", "gold", "silver",
              "bronze", "1st", "2nd", "3rd", "first", "second", "third", "symbol", "button", "arrow", "check", "ok",
              "place", "prize", "winner", "of", "the", "a", "no", "nr", "n"}


def is_icon_name(title):
    """True for page furniture such as 'Gold medal icon.png', 'Number 1.png', 'Flag of Ghana.png'.
    A name is only dropped if EVERY word is an icon word or a number, so real photos with 'star' or
    'gold' in a longer title are kept."""
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", title.replace("File:", "")).lower()
    if re.search(r"\bicon\b", stem):                 # 'Green icon - Video.ZGH.png' and similar
        return True
    if stem.startswith("flag of "):
        return True
    words = [w for w in re.split(r"[\s_\-.,()]+", stem) if w]
    stop = {"of", "the", "a", "no", "nr", "n"}
    return (bool(words) and all(w in ICON_WORDS or w.isdigit() for w in words)
            and any(w not in stop for w in words))



def parse_international_page(wikitext, notes=None):
    """International winners from a 'Commons:Wiki Loves Africa <year>/Winners' page: the pictures in the
    sections that are neither a country (national prizes) nor 'highly commended' / honourable mentions.
    Ranked galleries give places 1-3 plus special prizes; unranked ones give the first 3 in page order."""
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.DOTALL)
    wikitext = re.sub(r"</?translate>|<languages\s*/>", "", wikitext)
    heads = list(HEADING_RE.finditer(wikitext))
    chunks = [("intro", wikitext[:heads[0].start()] if heads else wikitext)]
    for i, h in enumerate(heads):
        raw = clean_heading(h.group(2))
        end = heads[i + 1].start() if i + 1 < len(heads) else len(wikitext)
        if not raw or raw.lower() in {"see also", "notes", "note", "references", "external links", "contents", "links"}:
            continue
        if canonical_country(raw)[1] or re.search(r"(?<!inter)\bnational\b", raw, re.IGNORECASE):
            continue                                              # national prizes belong to the national config
        if re.search(r"highly|commended|honou?rable|runner|mention|shortlist|finalist|other|selected", raw, re.IGNORECASE):
            continue
        chunks.append((raw, wikitext[h.end():end]))
    out = []
    for label, section in chunks:
        for f in pick_winners(section, notes, label):
            if f not in out:
                out.append(f)
    return out


def build_year(year, report, save_dir=None):
    block = {}
    # international
    intl = None
    for pat in INTERNATIONAL_CATEGORY_PATTERNS:
        cat = pat.format(year=year)
        files = category_files(cat)
        if files:
            intl = cat
            report.append(f"[{year}] international: {cat} ({len(files)} files directly in it)")
            break
    if intl:
        block["international"] = [intl]
    else:
        for pat in INTERNATIONAL_PAGE_PATTERNS:
            title = pat.format(year=year)
            text = page_wikitext(title)
            if not text:
                continue
            notes = []
            files = parse_international_page(text, notes)
            if save_dir:
                (save_dir / f"wikitext_{year}_international.txt").write_text(text, encoding="utf-8")
            if files:
                block["international"] = files
                report.append(f"[{year}] international: read {title} -> {len(files)} files (CHECK these: the page layout varies)")
                for f in files:
                    report.append(f"        {f}")
                for n in notes:
                    report.append(f"        NOTE {n}")
                break
        if "international" not in block:
            report.append(f"[{year}] international: no winners category or Winners page found - skipped")
    # national
    national = {}
    for pat in NATIONAL_PAGE_PATTERNS:
        title = pat.format(year=year)
        text = page_wikitext(title)
        if text:
            notes = []
            national = parse_national(text, notes)
            if save_dir:
                (save_dir / f"wikitext_{year}.txt").write_text(text, encoding="utf-8")
            n_files = sum(len(v) for v in national.values())
            report.append(f"[{year}] national: {title} -> {len(national)} countries, {n_files} files")
            for n in notes:
                report.append(f"        NOTE {n}")
            for c, fl in national.items():
                flag = "" if canonical_country(c)[1] else "   <-- not a recognised country: check"
                report.append(f"        {c}: {len(fl)}{flag}")
            break
    else:
        report.append(f"[{year}] national: no 'National winners' page found - skipped")
    if national:
        block["national"] = national
    return block


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", type=int, nargs="+", default=DEFAULT_YEARS)
    ap.add_argument("--config-dir", type=Path, default=Path("config"))
    ap.add_argument("--save-wikitext", action="store_true",
                    help="also save each national page's raw text to config/wikitext_<year>.txt (to inspect odd layouts)")
    ap.add_argument("--merge", action="store_true",
                    help="also add years that are not yet in config/winners_config.json (existing years are never changed)")
    ap.add_argument("--replace", action="store_true",
                    help="write the --years given into config/winners_config.json, overwriting those years' blocks "
                         "(use for a new year that was pre-filled by an older parser; other years are left untouched)")
    args = ap.parse_args()

    args.config_dir.mkdir(parents=True, exist_ok=True)
    generated, report = {}, []
    for y in args.years:
        block = build_year(y, report, args.config_dir if args.save_wikitext else None)
        if block:
            generated[str(y)] = block

    gen_path = args.config_dir / "winners_config.generated.json"
    gen_path.write_text(json.dumps(generated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    rep_path = args.config_dir / "winners_report.txt"
    rep_path.write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report))
    print(f"\nwrote {gen_path} and {rep_path}", file=sys.stderr)

    if args.merge:
        cfg_path = args.config_dir / "winners_config.json"
        current = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
        added = [y for y in generated if y not in current]
        for y in added:
            current[y] = generated[y]
        cfg_path.write_text(json.dumps(dict(sorted(current.items())), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"merged years {added or 'none'} into {cfg_path} (years already there were left untouched)", file=sys.stderr)

    if args.replace:
        cfg_path = args.config_dir / "winners_config.json"
        current = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
        for y in generated:
            current[y] = generated[y]
        cfg_path.write_text(json.dumps(dict(sorted(current.items())), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"replaced years {list(generated) or 'none'} in {cfg_path} (other years left untouched)", file=sys.stderr)


if __name__ == "__main__":
    main()