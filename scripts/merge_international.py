#!/usr/bin/env python3
"""Copy ONE year's international winners from config/winners_config.generated.json into config/winners_config.json,
leaving that year's national winners (and every other year) exactly as they are.

    py scripts/merge_international.py --year 2020
"""
import argparse
import json
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", required=True)
    ap.add_argument("--config", type=Path, default=Path("config/winners_config.json"))
    ap.add_argument("--generated", type=Path, default=Path("config/winners_config.generated.json"))
    a = ap.parse_args()
    gen = json.loads(a.generated.read_text(encoding="utf-8"))
    cfg = json.loads(a.config.read_text(encoding="utf-8"))
    intl = (gen.get(a.year) or {}).get("international")
    if not intl:
        raise SystemExit(f"No international winners for {a.year} in {a.generated}. Look at config/winners_report.txt.")
    cfg.setdefault(a.year, {})["international"] = intl
    a.config.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{a.year}: international winners set ({len(intl)} entries):")
    for x in intl:
        print("   ", x)


if __name__ == "__main__":
    main()
