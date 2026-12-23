#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow"]
# ///
"""Recognisable plants: what each one looks like, what it is confused with, and where it is actually recorded.

The ranges are not hand-drawn: `data/geoprior/plants_050.npz` holds, per plant and 0.5-degree cell, a suitability computed from GBIF
occurrence records (share of all vascular-plant records there, smoothed over neighbours and over cells with the same climate and
realm, so an area few botanists visited is not read as "absent"). `prior.py --plant <id>` turns it into a clue.

What the data cannot say: GBIF mostly holds wild and naturalised plants. A planted street or garden tree is under-recorded, so a
plant NEVER excludes a place (each entry keeps a floor, higher for commonly planted ones).

  list      every id, with name and how common planting is            (--search <words>, English or Spanish)
  show      how to recognise one, its confusions, top countries
  near      which recognisable plants are recorded around a place: what the photo should or could show (falsification conditions)
  contrast  two places or countries: which plants separate them, strongest first

Examples:
  plants.py list --search palm
  plants.py show canary-pine
  plants.py near 28.2,-16.6
  plants.py contrast RU KZ
  plants.py contrast 41.6,-1.9 43.6,2.2
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

try:
    import numpy as np
except ImportError:         # board.py runs without it and only needs the catalog, the text search and the country table
    np = None

import _grids

DATA = Path(__file__).resolve().parent.parent / "data"
CATALOG = DATA / "plants.json"
GRID = DATA / "geoprior" / "plants_050.npz"
COUNTRIES = DATA / "plants_countries.json"
# Probability that the plant is there although the records say no (planted, misidentified, unrecorded): the clue's floor
FLOOR = {"native": 0.03, "mixed": 0.06, "planted": 0.12}
# Board clues are scanned for plant names only when their kind is about the landscape: "Mango" on a shop sign is not a tree
KINDS = {"vegetation", "flora", "plant", "plants", "crop", "crops", "landscape", "phenology", "tree", "trees", "nature", "biome"}
_NEG = re.compile(r"\b(no|not|without|never|neither|nor|sin|ning[uú]n[ao]?|tampoco|absent|lacks?)\b[^.;,]{0,25}$", re.I)

_cat: list[dict] | None = None
_grid: dict | None = None


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def catalog() -> list[dict]:
    global _cat
    if _cat is None:
        _cat = json.loads(CATALOG.read_text(encoding="utf-8"))["plants"]
    return _cat


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", fold(s)).strip("-")


def get(pid: str) -> dict:
    """Entry by id, name or alias; exits with suggestions when nothing matches."""
    k = _key(pid)
    for p in catalog():
        if k == p["id"] or k == _key(p["name"]) or k in map(_key, p["aliases"]):
            return p
    near = [p["id"] for p in catalog() if any(w and w in search_text(p) for w in k.split("-"))]
    sys.exit(f"Unknown plant '{pid}'." + (f" Close: {', '.join(near[:8])}." if near else "") + " See `plants.py list`.")


def search_text(p: dict) -> str:
    return fold(" ".join([p["id"], p["name"], *p["aliases"], *p["taxa"], p["look_for"]]))


def grid() -> dict:
    global _grid
    if _grid is None:
        if not _grids.exists(GRID):
            sys.exit(f"Plant grid missing ({GRID}): run `uv run tools/build_plants.py`")
        with _grids.load(GRID) as z:
            _grid = {k: z[k] for k in z.files}
        _grid["index"] = {i: n for n, i in enumerate(_grid["ids"].tolist())}
    return _grid


def _at(gd) -> np.ndarray:
    """Position in the 0.5-degree cell list of every 0.25-degree geoprior cell."""
    g = grid()
    want = (gd.row.astype(np.int32) // 2) * 720 + gd.col.astype(np.int32) // 2
    return np.searchsorted(g["cell"], want)


def suitability(gd, pid: str) -> np.ndarray:
    """0..1 on the geoprior cells: how expected the plant is there, relative to its best areas."""
    g = grid()
    return g["suit"][g["index"][get(pid)["id"]]][_at(gd)].astype(np.float64) / 255.0


def records(gd, pid: str) -> np.ndarray:
    """Approximate number of GBIF records of the plant in the 0.5-degree cell that contains each geoprior cell."""
    g = grid()
    return np.expm1(g["logn"][g["index"][get(pid)["id"]]][_at(gd)].astype(np.float64) / 16.0)


def parse(spec: str) -> list[dict]:
    """'a|b' = one or the other (you can't tell which)."""
    return [get(x) for x in spec.split("|") if x.strip()]


def compat(gd, spec: str) -> tuple[np.ndarray, float, list[dict]]:
    """(compatibility in [floor, 1] per geoprior cell, floor, entries) for one observation."""
    ps = parse(spec)
    if not ps:
        sys.exit("Empty --plant")
    eps = max(FLOOR[p["spread"]] for p in ps)
    raw = np.max([suitability(gd, p["id"]) for p in ps], axis=0)
    return eps + (1.0 - eps) * raw / max(float(raw.max()), 1e-9), eps, ps


def country_lr(pid: str) -> tuple[dict[str, float], float]:
    """({ISO code: likelihood ratio}, ratio of every other country): how much more expected the plant is on a random piece of that
    country than on a random piece of world land. Precomputed by tools/build_nature_layers.py from the same grid."""
    t = json.loads(COUNTRIES.read_text(encoding="utf-8"))["plants"][get(pid)["id"]]
    return t["lr"], t["other"]


def negated(text: str, at: int) -> bool:
    """Whether the words just before position `at` deny it ('no palm trees', 'sin olivos')."""
    return bool(_NEG.search(text[:at]))


def find_in_text(text: str) -> tuple[list[str], str]:
    """(plant ids named in free English or Spanish text, the text without those names). Negated mentions ("no olive trees") and
    colours ("olive green") are not plants."""
    t = fold(text)
    out: list[str] = []
    names = [(fold(a), p["id"]) for p in catalog() for a in [p["name"], p["id"].replace("-", " "), *p["aliases"]]]
    for a, pid in sorted(names, key=lambda x: -len(x[0])):      # longest first: "canary pine" before "pine"
        for m in re.finditer(rf"\b{re.escape(a)}(?:e?s)?\b(?![\s-]*(?:green|colou?r|verde|juice|house|shop))", t):
            if not negated(t, m.start()):
                t = t[:m.start()] + "_" * (m.end() - m.start()) + t[m.end():]
                if pid not in out:
                    out.append(pid)
    return out, t


# ---------------------------------------------------------------- places

def area_of(gd, place: str) -> tuple[np.ndarray, str]:
    """'lat,lon' (cells within ~75 km) or a country (code or name) -> weights over geoprior cells, label."""
    import patterns
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", place)
    if m:
        la, lo = float(m[1]), float(m[2])
        if abs(la) > 90 or abs(lo) > 180:
            sys.exit(f"Not a latitude,longitude: {place}")
        d = np.hypot(gd.lat - la, (((gd.lon - lo + 180) % 360) - 180) * np.cos(np.radians(la))) * 111.2
        w = np.where(d <= 75, gd.area_km2, 0.0)
        label = f"{la:g},{lo:g} (75 km)"
    else:
        cc = patterns.country_code(place)
        if not cc or cc not in gd.meta["countries"]:
            sys.exit(f"Not a country or 'lat,lon': {place}")
        w = np.where(gd.country_id == gd.meta["countries"].index(cc), gd.area_km2, 0.0)
        label = patterns.country_name(cc)
    if w.sum() <= 0:
        sys.exit(f"No land cell for {place}")
    return w / w.sum(), label


def contrast(gd, wa: np.ndarray, wb: np.ndarray) -> list[dict]:
    """Plants ordered by how strongly seeing them favours the first area (weights over geoprior cells) over the second.
    Same likelihood as the --plant clue: expected compatibility over the area."""
    rows = []
    for p in catalog():
        n = records(gd, p["id"])
        if max(n[wa > 0].max(), n[wb > 0].max()) < 1:       # recorded in neither: only the climate model would tell them apart
            continue
        s, _, _ = compat(gd, p["id"])
        rows.append({"id": p["id"], "name": p["name"], "ratio": float(wa @ s) / float(wb @ s), "look_for": p["look_for"],
                     "confused_with": p["confused_with"]})
    return sorted(rows, key=lambda r: -abs(np.log(r["ratio"])))


def near(gd, place: str, top: int = 15) -> tuple[str, list[dict]]:
    w, label = area_of(gd, place)
    rows = []
    for p in catalog():
        s, _, _ = compat(gd, p["id"])
        n = records(gd, p["id"])[w > 0]
        if n.max() >= 1:
            here, world = float(w @ s), float((gd.area_km2 / gd.area_km2.sum()) @ s)
            rows.append({"id": p["id"], "name": p["name"], "expected": here, "lift": here / world, "look_for": p["look_for"]})
    rows.sort(key=lambda r: -r["expected"] * np.log(max(r["lift"], 1.0001)))
    return label, rows[:top]


# ---------------------------------------------------------------- CLI

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("list")
    q.add_argument("--search")
    q = sub.add_parser("show")
    q.add_argument("id", nargs="+")
    q = sub.add_parser("near")
    q.add_argument("place", help="lat,lon or a country")
    q.add_argument("--top", type=int, default=15)
    q = sub.add_parser("contrast")
    q.add_argument("a")
    q.add_argument("b")
    q.add_argument("--top", type=int, default=8, help="plants per side")
    args = ap.parse_args([" " + a if re.match(r"^-\d", a) else a for a in sys.argv[1:]])

    if args.cmd == "list":
        words = fold(args.search or "").split()
        hits = [p for p in catalog() if all(w in search_text(p) for w in words)]
        for p in hits:
            print(f"{p['id']:<26} [{p['spread']}] {p['look_for']}")
        print(f"{len(hits)} plants" if hits else "Nothing matches.")
        return
    import prior
    gd = prior.load_geoprior()
    if args.cmd == "show":
        import patterns
        for pid in args.id:
            p = get(pid)
            s, eps, _ = compat(gd, p["id"])
            by = np.bincount(gd.country_id, weights=gd.area_km2 * (s - eps), minlength=len(gd.meta["countries"]))
            by[0] = 0
            top = [f"{patterns.country_name(gd.meta['countries'][i])} {by[i] / by.sum():.0%}" for i in np.argsort(-by)[:8] if by[i] > 0]
            print(f"{p['id']}: {p['name']} ({', '.join(p['taxa'])}) [{p['spread']}]\n  Look for: {p['look_for']}\n"
                  f"  Confused with: {p['confused_with']}\n  Where (share of its suitable area): {', '.join(top)}")
    elif args.cmd == "near":
        label, rows = near(gd, args.place.strip(), args.top)
        print(f"Recognisable plants recorded around {label}, most telling first (seeing none of them excludes nothing):")
        for r in rows:
            print(f"  {r['id']:<26} ×{r['lift']:<5.2g} {r['look_for']}")
    else:
        (wa, la), (wb, lb) = area_of(gd, args.a.strip()), area_of(gd, args.b.strip())
        ranked = contrast(gd, wa, wb)
        for side, sign in ((la, 1), (lb, -1)):
            print(f"Seeing one of these favours {side}:")
            rows = [r for r in ranked if np.log(r["ratio"]) * sign > np.log(1.3)][:args.top]
            for r in rows:
                print(f"  ×{max(r['ratio'], 1 / r['ratio']):<4.2g} {r['id']:<26} {r['look_for']}  (not: {r['confused_with']})")
            if not rows:
                print("  nothing in the catalog separates them this way")
        print("Not seeing a plant is not evidence.")


if __name__ == "__main__":
    main()
