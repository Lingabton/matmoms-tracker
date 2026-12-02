"""Audit historical price observations for wrong-product matches.

Non-destructive: writes flags to the `observation_audit` table and never
touches price_observations. The export is unaffected unless it chooses to
exclude flagged rows.

Why not just replay best_match()? Payloads were trimmed (Willys kept only the
item name), and the current matcher also rejects some correct matches
("Arla Standardmjölk 1.5L" -> Willys "Mjölk 3%"). So we flag only clear-cut
mismatches, each with an explainable rule:

  variant  eko / laktosfri / fat-% disagree between product and item
  brand    item brand data present and no overlap with the product's brand
  nolink   no word (or compound part, >=4 chars) shared between the product
           name and the item name, e.g. "Citroner 3-pack" -> "Skivat Bacon"

Usage:  python scripts/audit_matches.py [--sample N]
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from matmoms.scrapers.base import _normalize_brand  # noqa: E402
from matmoms.scrapers.runner import CHAIN_EXCLUSIVE_BRANDS  # noqa: E402

DB = ROOT / "matmoms.db"
STORE_BRANDS = set(CHAIN_EXCLUSIVE_BRANDS)
EKO = ("eko", "ekologisk", "ekologiska")
STOP = {"original", "classic", "styck", "klass", "färsk", "färska", "pack", "naturell"}


def words(s: str) -> list[str]:
    return re.findall(r"[a-zåäöéü]+", s.lower())


def pcts(s: str) -> set[str]:
    return {x.replace(",", ".") for x in re.findall(r"(\d+(?:[.,]\d+)?)\s*%", s.lower())}


def target_brand(name: str, brand: str | None) -> str:
    b = _normalize_brand(brand or "")
    if b and b in STORE_BRANDS and not name.lower().startswith(b + " "):
        return ""  # generic produce under a store label
    return b


def audit(product_name: str, product_brand: str | None, item: dict) -> tuple[str, str] | None:
    pname = product_name.lower()
    iname = (item.get("name") or "").lower()
    ibrand_raw = item.get("brand") or item.get("manufacturerName") or item.get("manufacturer") or ""
    ibrand = _normalize_brand(ibrand_raw)
    if not iname:
        return None

    # variant
    p_eko = any(w in words(pname) for w in EKO)
    i_eko = any(w in words(iname) + words(ibrand) for w in EKO)
    if p_eko != i_eko:
        return "variant", f"eko {p_eko}->{i_eko}"
    if ("laktosfri" in pname) != ("laktosfri" in iname):
        return "variant", "laktosfri"
    tp, ip = pcts(pname), pcts(iname)
    if tp and ip and not (tp & ip):
        return "variant", f"pct {sorted(tp)}->{sorted(ip)}"

    # brand (only when the item carries brand data)
    tb = target_brand(product_name, product_brand)
    if tb and ibrand:
        tbw = {w for w in tb.split() if len(w) > 2}
        ibw = {w for w in ibrand.split() if len(w) > 2}
        ok = bool(tbw & ibw) or any(w in pname for w in ibw) or any(w in iname for w in tbw)
        if tbw and ibw and not ok:
            return "brand", f"{tb!r}->{ibrand!r}"

    # lexical link (compound-aware substring match on >=4-char words)
    tbw = set(tb.split()) if tb else set()
    pw = {w for w in words(pname) if len(w) >= 4 and w not in tbw and w not in STOP}
    iw = {w for w in words(iname) if len(w) >= 4 and w not in STOP}
    if pw and iw:
        linked = any(a in b or b in a for a in pw for b in iw)
        if not linked:
            return "nolink", f"{sorted(pw)} vs {sorted(iw)}"
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=0, help="print N random flags per chain")
    args = ap.parse_args()

    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS observation_audit (
        observation_id INTEGER PRIMARY KEY REFERENCES price_observations(id),
        rule TEXT NOT NULL, detail TEXT, audited_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("DELETE FROM observation_audit")

    rows = con.execute("""
        SELECT o.id, s.chain_id, substr(o.observed_at,1,7), p.canonical_name, p.brand, o.raw_payload
        FROM price_observations o
        JOIN stores s ON s.id = o.store_id
        JOIN products p ON p.id = o.product_id
        WHERE o.raw_payload LIKE '%api_item%'""")

    totals = defaultdict(int)
    flagged = defaultdict(int)
    by_rule = defaultdict(int)
    examples = defaultdict(list)
    out = []
    for oid, chain, month, pname, pbrand, payload in rows:
        totals[(chain, month)] += 1
        try:
            item = json.loads(payload).get("api_item") or {}
        except (json.JSONDecodeError, AttributeError):
            continue
        res = audit(pname, pbrand, item)
        if res:
            rule, detail = res
            flagged[(chain, month)] += 1
            by_rule[(chain, rule)] += 1
            out.append((oid, rule, detail))
            examples[chain].append(f"[{rule}] {pname}  ->  {item.get('name')}  ({detail})")

    con.executemany("INSERT INTO observation_audit(observation_id, rule, detail) VALUES (?,?,?)", out)
    con.commit()

    print(f"{'chain':8} {'month':8} {'obs':>7} {'flagged':>8} {'pct':>6}")
    for key in sorted(totals):
        n, f = totals[key], flagged[key]
        print(f"{key[0]:8} {key[1]:8} {n:7d} {f:8d} {100*f/n:5.1f}%")
    print()
    for key in sorted(by_rule):
        print(f"{key[0]:8} {key[1]:8} {by_rule[key]:7d}")
    print(f"\nTotal flagged: {len(out)} of {sum(totals.values())}")

    if args.sample:
        random.seed(0)
        for chain, ex in examples.items():
            # dedupe so the sample shows distinct product/item pairs
            uniq = sorted(set(ex))
            print(f"\n== {chain}: {len(uniq)} distinct flagged pairs, sample:")
            for line in random.sample(uniq, min(args.sample, len(uniq))):
                print("  " + line)


if __name__ == "__main__":
    main()
