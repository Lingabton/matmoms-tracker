"""Robust VAT pass-through estimate (method v2).

Why: the original figure is a plain mean of per-item ratios
(Δprice / (price·5.36%)). With a 5.36% expected drop, a normal 10% price
move swings one item by ±185 points, so the mean is outlier-driven
(Willys: mean −68% vs median +40% on the same data). It also compared
baseline and "latest" observations that were sometimes different products,
and 8 months later the change is mostly ordinary food inflation.

Method v2, per product×store pair:
  * observations: non-campaign, not soft-deleted (is_available=1), not
    flagged by scripts/audit_matches.py (observation_audit)
  * window price = median of the pair's observations in the window
  * same item: the modal item (EAN, else API item name) must be identical
    in baseline and comparison window
  * Δ = ln(p1/p0); pairs with |Δ| > 0.4 dropped (almost always a mismatch)

  pass-through = mean(Δ) / ln(1.06/1.12) × 100
  95% CI: bootstrap resampling products (clusters), 1000 reps

Windows:
  baseline   2026-03-30 .. 2026-03-31
  shortRun   2026-04-01 .. 2026-04-14   ← headline: inflation negligible
  longRun    last 14 days of data       ← NOT inflation-adjusted; report as
                                          "price change since March"

Usage: python scripts/passthrough_robust.py [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sqlite3
import statistics as st
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "matmoms.db"

EXPECTED_LOG = math.log(1.06 / 1.12)  # ≈ -0.0551
TRIM = 0.4
BASELINE = ("2026-03-30", "2026-03-31")
SHORT_RUN = ("2026-04-01", "2026-04-14")
BOOT_REPS = 1000


def _windows(con) -> dict[str, tuple[str, str]]:
    last = con.execute("SELECT max(date(observed_at)) FROM price_observations").fetchone()[0]
    start = (date.fromisoformat(last) - timedelta(days=13)).isoformat()
    return {"baseline": BASELINE, "shortRun": SHORT_RUN, "longRun": (start, last)}


def _categories(con) -> dict[int, str]:
    return dict(con.execute(
        "SELECT p.id, p.category_id FROM products p"))


def _load(con, lo: str, hi: str) -> dict[tuple, tuple[float, str, str]]:
    """(product_id, store_id) -> (median price, modal item key, chain)."""
    has_audit = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_audit'"
    ).fetchone()
    excl = "AND o.id NOT IN (SELECT observation_id FROM observation_audit)" if has_audit else ""
    rows = con.execute(f"""
        SELECT o.product_id, o.store_id, s.chain_id, o.price,
               lower(coalesce(json_extract(o.raw_payload,'$.api_item.ean'),
                              json_extract(o.raw_payload,'$.api_item.name'), ''))
        FROM price_observations o JOIN stores s ON s.id = o.store_id
        WHERE o.price IS NOT NULL AND o.price > 0 AND o.price <= 500
          AND o.is_available = 1 AND o.is_campaign = 0
          AND date(o.observed_at) BETWEEN ? AND ? {excl}""", (lo, hi)).fetchall()
    prices, items, chain = defaultdict(list), defaultdict(Counter), {}
    for pid, sid, ch, price, key in rows:
        prices[(pid, sid)].append(price)
        items[(pid, sid)][key] += 1
        chain[(pid, sid)] = ch
    return {k: (st.median(v), items[k].most_common(1)[0][0], chain[k]) for k, v in prices.items()}


def _estimate(pairs: list[tuple[int, float]], seed: int = 0) -> dict:
    """pairs: (product_id, Δlog). Returns pass-through with cluster-bootstrap CI."""
    if not pairs:
        return {"n": 0}
    deltas = [d for _, d in pairs]
    pt = lambda ds: st.mean(ds) / EXPECTED_LOG * 100
    by_prod = defaultdict(list)
    for pid, d in pairs:
        by_prod[pid].append(d)
    prods = list(by_prod)
    rng = random.Random(seed)
    boots = []
    for _ in range(BOOT_REPS):
        sample = [d for p in rng.choices(prods, k=len(prods)) for d in by_prod[p]]
        boots.append(pt(sample))
    boots.sort()
    return {
        "passthrough": round(pt(deltas), 1),
        "ci95": [round(boots[int(0.025 * BOOT_REPS)], 1), round(boots[int(0.975 * BOOT_REPS) - 1], 1)],
        "medianPriceChangePct": round((math.exp(st.median(deltas)) - 1) * 100, 2),
        "meanPriceChangePct": round((math.exp(st.mean(deltas)) - 1) * 100, 2),
        "n": len(pairs),
        "products": len(prods),
    }


def compute(con) -> dict:
    w = _windows(con)
    base = _load(con, *w["baseline"])
    cats = _categories(con)
    out = {
        "method": "v2",
        "expectedDropPct": round((1 - 1.06 / 1.12) * 100, 2),
        "windows": {k: {"from": a, "to": b} for k, (a, b) in w.items()},
    }
    for name in ("shortRun", "longRun"):
        cur = _load(con, *w[name])
        pairs_by_chain = defaultdict(list)
        pairs_by_cat = defaultdict(list)
        stats = Counter()
        for key, (p0, item0, ch) in base.items():
            if key not in cur:
                stats["no_comparison"] += 1
                continue
            p1, item1, _ = cur[key]
            if item0 != item1:
                stats["item_changed"] += 1
                continue
            d = math.log(p1 / p0)
            if abs(d) > TRIM:
                stats["trimmed"] += 1
                continue
            pairs_by_chain[ch].append((key[0], d))
            pairs_by_chain["all"].append((key[0], d))
            pairs_by_cat[cats.get(key[0], "")].append((key[0], d))
        out[name] = {ch: _estimate(p) for ch, p in sorted(pairs_by_chain.items())}
        out[name]["_byCategory"] = {
            c: _estimate(p) for c, p in sorted(pairs_by_cat.items()) if len(p) >= 20
        }
        out[name]["_excluded"] = dict(stats)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="write result to this path")
    args = ap.parse_args()
    con = sqlite3.connect(DB)
    res = compute(con)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if args.json:
        Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
