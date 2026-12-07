#!/usr/bin/env python3
"""Add one winning file (picture, video or audio) to a contest year's INTERNATIONAL winners in config/winners_config.json.

    py scripts/add_winner.py --year 2020 --file "Le Transport Lagunaire à Abidjan (STL) réalisé par Bouba Kams.webm" --prize "Best quality video"
"""
import argparse
import json
from pathlib import Path

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--year", required=True)
ap.add_argument("--file", required=True, help="Commons file name, with or without the 'File:' prefix")
ap.add_argument("--prize", default=None)
ap.add_argument("--config", type=Path, default=Path("config/winners_config.json"))
a = ap.parse_args()
title = "File:" + a.file.replace("File:", "", 1).replace("_", " ").strip()
cfg = json.loads(a.config.read_text(encoding="utf-8"))
block = cfg.setdefault(a.year, {})
intl = block.setdefault("international", [])
if any((e if isinstance(e, str) else e.get("file", "")) == title for e in intl):
    raise SystemExit(f"{title} is already in {a.year}'s international winners.")
intl.append({"file": title, "prize": a.prize} if a.prize else title)
a.config.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"{a.year}: added {title}" + (f" ({a.prize})" if a.prize else "") + f" -> {len(intl)} international entries")
