#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "pillow-heif", "numpy", "torch", "transformers", "opencv-python-headless", "socksio", "pysocks", "requests"]
# ///
"""Match what the photo shows from the ground with the plan seen from the sky (OpenStreetMap), then test the matches one by one.

  match   describe what is visible and in which direction; every possible camera position and heading in the area (or around given
          candidates) is scored by whether OSM has those things at those relative bearings and distances. Writes trials.json
  test    take the matches in order and check each one against Street View until one matches or all have been tried. Every trial leaves a
          sheet: photo, best street view, OSM plan and satellite image with the camera wedge, and the street all around
  verdict record what you saw on a sheet: T3 reject --why "…" | T3 confirm --feature "…" (at least three)
  status  what has been tried, what is pending, what comes next

What you see, one --see per thing: kind@direction[:distance]
  direction   degrees from the image center (-20 = left of center), a pixel column (x=300), or left / center / right / any
  distance    metres, min-max (optional; each kind has a default)
  kinds       `groundsky.py kinds` lists them: church, tower, crossing, bus_stop, tree, water, rail, building, open (no building there), shop=<name> …
  road@0      the street runs straight away from the camera; road@90 it runs across; road@30 it leaves to the right

The layout score is in bits: +1 means twice as likely at that spot as at a random spot of the area. Things OSM has nowhere in the area get no
weight ("not mapped"), and street furniture that is missing at one spot counts little against it. The `mirror` score is the
same scene flipped left to right: when it is as high as the score, the arrangement says nothing there, only the kinds do.

Examples:
  groundsky.py match --area 41.4036,2.1744,400 --photo photo.jpg --fov 67 --see church@-10:40-200 --see water@right --see road@0 --out trials.json
  groundsky.py match --candidates cands.json --radius 80 --photo photo.jpg --see crossing@x=820:4-15 --see bus_stop@left --out trials.json
  groundsky.py test --trials trials.json --out-dir trials/
  groundsky.py verdict T2 reject --why "four storeys, the photo has two" --trials trials.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from _net import PROXY_HELP  # noqa: E402
import geo  # noqa: E402

BIN = 5                       # degrees per heading step
NB = 360 // BIN
ROADS = "motorway trunk primary secondary tertiary unclassified residential living_street service pedestrian road".split()
WALK = ROADS[1:] + "footway path cycleway steps track".split()
# kind → (tag alternatives {key: values or None}, default distance range in m, tall enough to be seen over buildings)
KINDS: dict[str, tuple[list[dict], tuple[float, float], bool]] = {
    "church": ([{"amenity": ["place_of_worship"]}, {"building": ["church", "cathedral", "chapel", "mosque", "temple", "synagogue"]}], (5, 250), True),
    "tower": ([{"man_made": ["tower", "communications_tower", "water_tower", "chimney", "lighthouse"]}, {"building": ["tower"]}, {"historic": ["tower"]}], (10, 800), True),
    "monument": ([{"historic": ["monument", "memorial"]}, {"tourism": ["artwork"]}, {"man_made": ["obelisk"]}], (3, 120), False),
    "castle": ([{"historic": ["castle", "fort", "city_gate", "citywalls"]}], (10, 500), True),
    "crossing": ([{"highway": ["crossing"]}, {"footway": ["crossing"]}], (2, 40), False),
    "signals": ([{"highway": ["traffic_signals"]}, {"crossing": ["traffic_signals"]}], (2, 70), False),
    "bus_stop": ([{"highway": ["bus_stop"]}, {"public_transport": ["platform"]}, {"amenity": ["bus_station"]}], (2, 60), False),
    "tree": ([{"natural": ["tree", "tree_row"]}], (2, 60), False),
    "park": ([{"leisure": ["park", "garden"]}, {"landuse": ["grass", "forest"]}, {"natural": ["wood"]}], (2, 120), False),
    "water": ([{"natural": ["water", "coastline", "bay"]}, {"waterway": ["river", "canal", "riverbank", "stream"]}], (2, 300), False),
    "beach": ([{"natural": ["beach", "sand"]}], (2, 200), False),
    "fountain": ([{"amenity": ["fountain"]}], (2, 100), False),
    "bridge": ([{"bridge": None}, {"man_made": ["bridge"]}], (3, 400), False),
    "rail": ([{"railway": ["rail", "light_rail", "narrow_gauge"]}], (2, 150), False),
    "tram": ([{"railway": ["tram", "tram_stop"]}], (1, 50), False),
    "station": ([{"railway": ["station", "halt", "subway_entrance"]}, {"building": ["train_station"]}], (3, 200), False),
    "parking": ([{"amenity": ["parking"]}], (2, 100), False),
    "pitch": ([{"leisure": ["pitch", "track", "stadium", "playground"]}], (3, 200), False),
    "fuel": ([{"amenity": ["fuel"]}], (3, 120), False),
    "bench": ([{"amenity": ["bench"]}], (1, 40), False),
    "lamp": ([{"highway": ["street_lamp"]}], (1, 50), False),
    "bollard": ([{"barrier": ["bollard"]}], (1, 25), False),
    "wall": ([{"barrier": ["wall", "fence", "retaining_wall", "hedge"]}], (1, 60), False),
    "steps": ([{"highway": ["steps"]}], (1, 60), False),
    "post_box": ([{"amenity": ["post_box"]}], (1, 40), False),
    "hydrant": ([{"emergency": ["fire_hydrant"]}], (1, 40), False),
    "kiosk": ([{"shop": ["kiosk", "newsagent"]}, {"building": ["kiosk"]}], (2, 60), False),
    "market": ([{"amenity": ["marketplace"]}], (3, 120), False),
    "pylon": ([{"power": ["tower"]}], (10, 800), True),
    "power_pole": ([{"power": ["pole"]}], (2, 80), False),
    "turbine": ([{"generator:source": ["wind"]}], (50, 4000), True),
    "roundabout": ([{"junction": ["roundabout", "circular"]}], (2, 80), False),
    "sett": ([{"surface": ["sett", "cobblestone", "unhewn_cobblestone"]}], (0, 20), False),
    "paving": ([{"surface": ["paving_stones", "bricks"]}], (0, 20), False),
}
# how often a thing that really is there is also in OSM at that direction and distance: street furniture often isn't mapped,
# so its absence says little; walls and streets nearly always are
RELIABLE = {"building": .9, "open": .9, "road": .95, "junction": .85, "water": .85, "rail": .85, "tram": .8, "bridge": .75, "park": .7, "church": .8,
            "station": .7, "crossing": .6, "signals": .6, "bus_stop": .6, "roundabout": .8, "castle": .8, "beach": .8, "pitch": .7, "fuel": .7}
RELIABLE_OTHER = .5
GEOMETRIC = {"building": (2, 60), "open": (0, 40), "road": (0, 0), "junction": (3, 60)}   # computed from geometry, not one tag


# ---------------------------------------------------------------- scene

def parse_see(s: str, fov: float, width: int | None) -> dict:
    m = re.fullmatch(r"([a-z_]+)(?:=([^@]+))?@([^:]+)(?::(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?))?", s.strip())
    if not m:
        sys.exit(f"--see {s!r}: write kind@direction[:min-max], e.g. church@-10:40-200")
    kind, name, where, lo, hi = m.groups()
    if kind != "shop" and kind not in KINDS and kind not in GEOMETRIC:
        sys.exit(f"--see {s!r}: unknown kind '{kind}'; `groundsky.py kinds` lists them")
    if kind == "shop" and not name:
        sys.exit("--see shop needs the name read on the sign: shop=<name>@direction")
    it = {"see": s.strip(), "kind": kind, "name": name}
    if where in ("left", "right", "center", "any"):
        it["bearing"] = {"left": -fov / 3, "right": fov / 3}.get(where, 0.0)
        it["tol"] = {"center": fov / 6, "any": fov / 2}.get(where, fov / 5)
        it["sided"] = where in ("left", "right")
    elif where.startswith("x="):
        if not width:
            sys.exit(f"--see {s!r}: a pixel column needs --photo or --width")
        it["bearing"] = geo.angle_from_center(float(where[2:]), width / 2, width, fov)
        it["tol"] = 8.0
        it["sided"] = abs(it["bearing"]) > 8
    else:
        try:
            it["bearing"] = float(where)
        except ValueError:
            sys.exit(f"--see {s!r}: direction must be degrees, x=<px>, left, center, right or any")
        it["tol"] = 15.0 if kind == "road" else 8.0
        it["sided"] = 8 < abs(it["bearing"]) and not (kind == "road" and abs(it["bearing"]) == 90)
    default = GEOMETRIC.get(kind) or (KINDS[kind][1] if kind in KINDS else (2, 80))
    it["dist"] = [float(lo), float(hi)] if lo else list(default)
    if it["dist"][1] < it["dist"][0]:
        sys.exit(f"--see {s!r}: distance is min-max")
    return it


def tag_match(tags: dict, item: dict) -> bool:
    if item["kind"] == "shop":
        import unicodedata

        def fold(t):
            return "".join(c for c in unicodedata.normalize("NFKD", t.casefold()) if not unicodedata.combining(c))
        want = re.findall(r"\w+", fold(item["name"]))
        have = set(re.findall(r"\w+", fold(" ".join(tags.get(k, "") for k in ("name", "brand", "operator", "alt_name")))))
        return bool(want) and all(w in have for w in want)
    return any(all((k in tags and tags[k] != "no") if v is None else tags.get(k) in v for k, v in alt.items()) for alt in KINDS[item["kind"]][0])


# ---------------------------------------------------------------- OSM data

def build_query(boxes: list[tuple[float, float, float, float]], items: list[dict], timeout: int = 120) -> str:
    """One query for all boxes: streets and buildings (positions, walls) plus the kinds the scene names."""
    sel = ['way["highway"]', 'way["building"]', 'rel["building"]["type"="multipolygon"]']
    for it in items:
        if it["kind"] == "shop":
            word = max(re.findall(r"\w+", it["name"]), key=len, default=it["name"])
            # accents differ between sign and map: the letters that can carry one match anything
            word = "".join(c if c.isascii() and c.lower() not in "aeiouncsyz" else "." for c in word)
            sel += [f'nwr["name"~"{word}",i]', f'nwr["brand"~"{word}",i]']
        for alt in KINDS.get(it["kind"], ([],))[0]:
            for k, v in alt.items():
                sel.append(f'nwr["{k}"]' if v is None else f'nwr["{k}"~"^({"|".join(v)})$"]')
    parts = []
    for b in boxes:
        bb = ",".join(f"{v:.5f}" for v in b)
        parts += [f"{s}({bb});" for s in dict.fromkeys(sel)]
    return f"[out:json][timeout:{timeout}];({''.join(parts)});out geom qt;"


class Plan:
    """OSM elements in local metres: streets, building walls, and sample points of every thing in the scene."""

    def __init__(self, elements: list[dict], items: list[dict], origin: tuple[float, float]):
        self.o = origin
        self.items = items
        self.ways, self.rings, self.areas = [], [], []
        self.pts: list[np.ndarray] = []
        self.labels: list[list[tuple[str, float, float]]] = []
        found: list[list] = [[] for _ in items]
        labels: list[list] = [[] for _ in items]
        seen, node_use = set(), {}
        for el in elements:
            key = (el["type"], el["id"])
            if key in seen:
                continue
            seen.add(key)
            tags = el.get("tags") or {}
            lines = self._lines(el)
            if not lines:
                continue
            under = tags.get("tunnel") not in (None, "no") or str(tags.get("layer", "0")).startswith("-")
            hw = tags.get("highway")
            if hw and el["type"] == "way" and not under and len(lines[0]) > 1:
                self.ways.append((hw, lines[0], tags.get("area") == "yes"))
                if hw in ROADS[:-2] or hw == "pedestrian":
                    for i, p in enumerate(lines[0]):
                        k = (round(p[0], 1), round(p[1], 1))
                        node_use[k] = node_use.get(k, 0) + (1 if i in (0, len(lines[0]) - 1) else 2)
            if tags.get("building") not in (None, "no") and tags.get("location") != "underground":
                self.rings += [ln for ln in lines if len(ln) > 2]
            elif tags.get("natural") == "water" or tags.get("leisure") in ("park", "garden"):
                self.areas += [("water" if tags.get("natural") == "water" else "park", ln) for ln in lines if len(ln) > 2]
            for i, it in enumerate(items):
                if it["kind"] in GEOMETRIC or under or not tag_match(tags, it):
                    continue
                s = np.vstack([densify(ln, 6.0) for ln in lines])
                found[i].append(s)
                labels[i].append((tags.get("name") or it["kind"], *s[len(s) // 2]))
        self.junctions = np.array([k for k, n in node_use.items() if n >= 3], dtype=float).reshape(-1, 2)
        for i, it in enumerate(items):
            if it["kind"] == "junction":
                found[i] = [self.junctions] if len(self.junctions) else []
            self.pts.append(np.vstack(found[i]) if found[i] else np.zeros((0, 2)))
        self.labels = labels
        segs = [np.hstack([r[:-1], r[1:]]) for r in self.rings]
        self.walls = np.vstack(segs) if segs else np.zeros((0, 4))

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.o[1]) * 111320 * math.cos(math.radians(self.o[0])), (lat - self.o[0]) * 110574)

    def ll(self, x: float, y: float) -> tuple[float, float]:
        return self.o[0] + y / 110574, self.o[1] + x / (111320 * math.cos(math.radians(self.o[0])))

    def _lines(self, el: dict) -> list[np.ndarray]:
        if el["type"] == "node":
            return [np.array([self.xy(el["lat"], el["lon"])])] if "lat" in el else []
        geoms = [el.get("geometry")] if el["type"] == "way" else [m.get("geometry") for m in el.get("members", []) if m.get("role") != "inner"]
        out = []
        for g in geoms:
            pts = [self.xy(p["lat"], p["lon"]) for p in g or [] if p]
            if pts:
                out.append(np.array(pts))
        return out

    def cameras(self, step: float, centers: list[tuple[float, float]] | None, radius: float) -> np.ndarray:
        """Points along streets and paths (and across pedestrian areas), within `radius` of a center."""
        out = []
        for hw, ln, area in self.ways:
            if hw in WALK:
                out.append(densify(ln, step))
                if area:
                    x0, y0, x1, y1 = *ln.min(0), *ln.max(0)
                    if (x1 - x0) * (y1 - y0) < 250000:
                        g = np.stack(np.meshgrid(np.arange(x0, x1, step), np.arange(y0, y1, step)), -1).reshape(-1, 2)
                        out.append(g[inside(g, ln)])
        c = np.vstack(out) if out else np.zeros((0, 2))
        cs = np.array([self.xy(*p) for p in centers or []]).reshape(-1, 2)
        if len(cs):
            if len(c):
                c = c[(np.hypot(c[:, None, 0] - cs[None, :, 0], c[:, None, 1] - cs[None, :, 1]) <= radius).any(1)]
            c = np.vstack([c, cs])
        if not len(c):
            return c
        _, i = np.unique(np.round(c / (step / 2)).astype(int), axis=0, return_index=True)   # one camera per cell of half a step
        return c[np.sort(i)]


def inside(pts: np.ndarray, ring: np.ndarray) -> np.ndarray:
    x, y = pts[:, 0], pts[:, 1]
    r = np.zeros(len(pts), bool)
    for (ax, ay), (bx, by) in zip(ring, np.roll(ring, -1, 0)):
        cross = (ay > y) != (by > y)
        if by != ay:
            r ^= cross & (x < (bx - ax) * (y - ay) / (by - ay) + ax)
    return r


def densify(ln: np.ndarray, step: float) -> np.ndarray:
    if len(ln) < 2:
        return ln
    out = [ln[:1]]
    for a, b in zip(ln[:-1], ln[1:]):
        n = max(1, math.ceil(math.hypot(*(b - a)) / step))
        out.append(a + (b - a) * np.arange(1, n + 1)[:, None] / n)
    return np.vstack(out)


# ---------------------------------------------------------------- scoring

def wall_distance(cam: np.ndarray, walls: np.ndarray, reach: float) -> np.ndarray:
    """Distance to the first building wall in each heading bin (bin centers), `reach` where nothing stands."""
    out = np.full(NB, reach)
    if not len(walls):
        return out
    a, b = walls[:, :2] - cam, walls[:, 2:] - cam
    near = np.minimum(np.hypot(*a.T), np.hypot(*b.T)) - np.hypot(*(b - a).T) < reach
    a, b = a[near], b[near]
    th = np.radians(np.arange(NB) * BIN)
    dx, dy = np.sin(th)[:, None], np.cos(th)[:, None]
    e = b - a
    den = dx * e[:, 1] - dy * e[:, 0]
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (a[:, 0] * e[:, 1] - a[:, 1] * e[:, 0]) / den
        u = (a[:, 0] * dy - a[:, 1] * dx) / den
    t = np.where((np.abs(den) > 1e-9) & (t > 0.3) & (u >= 0) & (u <= 1), t, reach)
    return np.minimum(t.min(axis=1), reach) if t.shape[1] else out


def _range_quality(d: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """1 inside the range, falling to 0 at 40% outside it: distances read off a photo are rough."""
    lo2, hi2 = lo * 0.6, hi * 1.4 + 3
    q = np.ones_like(d)
    q = np.where(d < lo, (d - lo2) / max(lo - lo2, 1e-6), q)
    q = np.where(d > hi, (hi2 - d) / (hi2 - hi), q)
    return np.clip(q, 0, 1)


def _spread(hist: np.ndarray, tol: float) -> np.ndarray:
    """Best value within ±tol degrees, falling to 0 at twice that."""
    out = hist.copy()
    for k in range(1, int(2 * tol // BIN) + 1):
        w = 1 if k * BIN <= tol else max(0, 1 - (k * BIN - tol) / max(tol, BIN))
        if w > 0:
            out = np.maximum(out, w * np.maximum(np.roll(hist, k, 1), np.roll(hist, -k, 1)))
    return out


def _roll(h: np.ndarray, bearing: float) -> np.ndarray:
    """Quality by camera heading, for a thing seen `bearing` degrees from the image center."""
    return np.roll(h, -round(bearing / BIN), axis=1)


def item_quality(plan: Plan, i: int, cams: np.ndarray, wall: np.ndarray | None, mirror: bool = False) -> np.ndarray:
    """(cameras, heading bins) → 0-1 for item i. `wall`: wall_distance per camera, or None to skip occlusion."""
    it = plan.items[i]
    lo, hi = it["dist"]
    b = -it["bearing"] if mirror else it["bearing"]
    n = len(cams)
    hist = np.zeros((n, NB))
    if it["kind"] == "road":
        segs = [np.hstack([ln[:-1], ln[1:]]) for hw, ln, area in plan.ways if hw in WALK and not area]
        s = np.vstack(segs) if segs else np.zeros((0, 4))
        for k, c in enumerate(cams):
            if not len(s):
                break
            a, e = s[:, :2] - c, s[:, 2:] - s[:, :2]
            t = np.clip(-(a * e).sum(1) / np.maximum((e * e).sum(1), 1e-9), 0, 1)
            near = np.hypot(*(a + t[:, None] * e).T) < 14
            for ang in np.degrees(np.arctan2(e[near, 0], e[near, 1])):
                for x in (ang, ang + 180):
                    hist[k, round((x % 360) / BIN) % NB] = 1
        return _roll(_spread(hist, it["tol"]), b)
    if it["kind"] in ("building", "open"):
        if wall is None:
            return np.full((n, NB), 0.5)
        if it["kind"] == "building":
            q = _range_quality(wall, lo, hi) * (wall < 249)
        else:
            q = np.clip(wall / max(hi, 1), 0, 1) ** 2
        # the thing fills the direction: average over the sector instead of the best bin
        r = max(1, int(it["tol"] // BIN))
        return _roll(sum(np.roll(q, k, 1) for k in range(-r, r + 1)) / (2 * r + 1), b)
    pts = plan.pts[i]
    tall = it["kind"] in KINDS and KINDS[it["kind"]][2]
    solid = it["kind"] in ("church", "tower", "castle", "station", "kiosk", "shop")   # stands inside or on a building: its own wall doesn't hide it
    for s in range(0, n, 400):
        c = cams[s:s + 400]
        for j in range(0, len(pts), 4000):
            p = pts[j:j + 4000]
            dx, dy = p[None, :, 0] - c[:, None, 0], p[None, :, 1] - c[:, None, 1]
            d = np.hypot(dx, dy)
            q = _range_quality(d, lo, hi)
            ci, pi = np.nonzero(q > 0)
            if not len(ci):
                continue
            bins = np.round(np.degrees(np.arctan2(dx[ci, pi], dy[ci, pi])) % 360 / BIN).astype(int) % NB
            v = q[ci, pi]
            if wall is not None:
                hidden = d[ci, pi] > wall[s + ci, bins] + (25 if solid else 4)
                v = np.where(hidden, v * (0.6 if tall else 0.15), v)
            np.maximum.at(hist, (s + ci, bins), v)
    return _roll(_spread(hist, it["tol"]), b)


def bits(q: np.ndarray, base: float, kind: str) -> np.ndarray:
    """Evidence in bits (log2 likelihood ratio) of seeing the item at a pose: what OSM shows there (q) against how often it shows
    the same at a random pose of the area (base). Rare things weigh more; absence of a thing OSM often lacks weighs little."""
    r, p = RELIABLE.get(kind, RELIABLE_OTHER), min(max(base, .01), .97)
    r = max(r, p)                 # found nearly everywhere: no information, never evidence against
    return q * math.log2(r / p) + (1 - q) * math.log2((1 - r + .02) / (1 - p + .02))


def match_plan(plan: Plan, cams: np.ndarray, keep: int = 1500) -> dict:
    """Score every camera and heading: the sum of `bits` over the items."""
    mapped = [it["kind"] in ("building", "open", "road") or len(plan.pts[i]) > 0 for i, it in enumerate(plan.items)]
    kinds = [it["kind"] for it in plan.items]

    def total(Q, base):
        return sum((bits(q, b, k) for q, b, k, m in zip(Q, base, kinds, mapped) if m), np.zeros((Q[0].shape if len(Q) else (0, NB))))
    sample = cams[:: max(1, len(cams) // 300)]                     # base rates from cameras spread over the whole area, walls included
    ws = np.array([wall_distance(c, plan.walls, 250.0) for c in sample]).reshape(len(sample), NB)
    base = [float(item_quality(plan, i, sample, ws).mean()) for i in range(len(kinds))]
    if len(cams) > keep:          # occlusion is the slow part: only for the cameras that are promising without it
        rough = [item_quality(plan, i, cams, None) for i in range(len(kinds))]
        cams = cams[np.sort(np.argsort(-total(rough, base).max(axis=1), kind="stable")[:keep])]
    wall = np.array([wall_distance(c, plan.walls, 250.0) for c in cams]).reshape(len(cams), NB)
    Q = np.array([item_quality(plan, i, cams, wall) for i in range(len(kinds))])
    M = np.array([item_quality(plan, i, cams, wall, mirror=True) for i in range(len(kinds))])
    return {"cams": cams, "Q": Q, "score": total(Q, base), "mirror": total(M, base), "mapped": mapped,
            "weights": [round(float(bits(np.array(1.0), b, k)), 2) if m else 0.0 for b, k, m in zip(base, kinds, mapped)]}


def results(plan: Plan, r: dict, centers: list[tuple[str, float, float]] | None, radius: float, top: int, apart: float) -> list[dict]:
    """Best camera per candidate, or the best cameras of an area at least `apart` metres from each other."""
    best = r["score"].max(axis=1)
    sided = any(it["sided"] for it in plan.items)

    def row(name, k, near):
        h = int(r["score"][k].argmax())
        lat, lon = plan.ll(*r["cams"][k])
        qs = r["Q"][:, k, h]
        return {"name": name, "lat": round(lat, 6), "lon": round(lon, 6), "heading": h * BIN, "score": round(float(best[k]), 2),
                "mirror": round(float(r["mirror"][near].max()), 2) if sided else None,
                "matched": [it["see"] for it, q, m in zip(plan.items, qs, r["mapped"]) if m and q >= .5],
                "missing": [it["see"] for it, q, m in zip(plan.items, qs, r["mapped"]) if m and q < .5],
                "not_mapped": [it["see"] for it, m in zip(plan.items, r["mapped"]) if not m]}
    out = []
    if centers:
        for name, lat, lon in centers:
            c = np.array(plan.xy(lat, lon))
            near = np.hypot(*(r["cams"] - c).T) <= radius + 1
            if near.any():
                k = int(np.where(near, best, -np.inf).argmax())
                out.append(dict(row(name, k, near), candidate=[lat, lon]))
        return sorted(out, key=lambda x: -x["score"])
    taken: list[np.ndarray] = []
    for k in np.argsort(-best, kind="stable"):
        c = r["cams"][k]
        if all(np.hypot(*(c - t)) >= apart for t in taken):
            taken.append(c)
            out.append(row(f"spot {len(out) + 1}", int(k), np.hypot(*(r["cams"] - c).T) <= apart))
            if len(out) >= top:
                break
    return out


# ---------------------------------------------------------------- pictures

COLORS = ["#d62728", "#1f77b4", "#9467bd", "#ff7f0e", "#17becf", "#e377c2", "#8c564b", "#2ca02c"]


def draw_plan(plan: Plan, t: dict, fov: float, reach: float = 110, size: int = 640):
    from PIL import Image, ImageDraw
    from baidu_pano import _font
    im = Image.new("RGB", (size, size), "#f2efe9")
    d = ImageDraw.Draw(im)
    cx, cy = plan.xy(t["lat"], t["lon"])
    s = size / 2 / reach
    P = lambda p: (size / 2 + (p[0] - cx) * s, size / 2 - (p[1] - cy) * s)
    close = lambda ln: np.hypot(ln[:, 0] - cx, ln[:, 1] - cy).min() < reach * 3
    for kind, ln in plan.areas:
        if close(ln):
            d.polygon([P(p) for p in ln], fill="#aad3df" if kind == "water" else "#cdebb0")
    for hw, ln, area in plan.ways:
        if close(ln):
            if area:
                d.polygon([P(p) for p in ln], fill="#dddde8")
            else:
                d.line([P(p) for p in ln], fill="#ffffff" if hw in ROADS else "#fa8072", width=max(1, int((8 if hw in ROADS else 1.5) * s)))
    for ln in plan.rings:
        if close(ln):
            d.polygon([P(p) for p in ln], fill="#d9d0c9", outline="#a89a8d")
    f = _font(14)
    for i, it in enumerate(plan.items):
        c = COLORS[i % len(COLORS)]
        for p in plan.pts[i][:20000]:
            x, y = P(p)
            if 0 <= x < size and 0 <= y < size:
                d.ellipse([x - 3, y - 3, x + 3, y + 3], fill=c)
        d.rectangle([6, 28 + 17 * i, 14, 36 + 17 * i], fill=c)
        d.text((18, 24 + 17 * i), it["see"][:42] + ("" if it["see"] in t.get("matched", []) else "  (no)" if it["see"] in t.get("missing", []) else "  (not mapped)"), fill=c, font=f)
    o = (size / 2, size / 2)
    for a in (-fov / 2, fov / 2):
        th = math.radians(t["heading"] + a)
        d.line([o, (o[0] + math.sin(th) * 70 * s, o[1] - math.cos(th) * 70 * s)], fill="#d00000", width=2)
    d.ellipse([o[0] - 6, o[1] - 6, o[0] + 6, o[1] + 6], fill="#d00000", outline="white")
    d.rectangle([0, 0, size, 20], fill="black")
    d.text((4, 2), f"OSM plan, north up, {2 * reach:.0f} m wide  (c) OpenStreetMap contributors", fill="yellow", font=f)
    return im


def draw_sky(t: dict, fov: float, proxy: str | None, cache: Path, source: str, size: int = 640):
    """Satellite crop centered on the camera, or None when tiles fail."""
    import tiles
    from PIL import Image, ImageDraw
    from baidu_pano import _font
    out = cache / f"sky_{t['lat']:.5f}_{t['lon']:.5f}_{source}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    for z in (19, 19, 19, 18):         # a tile server that refuses a few of the parallel requests gets them again; what arrived is cached
        meta = tiles.fetch((t["lat"], t["lon"]), z, 2, out, source, proxy, cache / "tiles")
        if not meta["failed_tiles"]:
            break
    if meta["failed_tiles"] > 5:
        return None
    x, y = tiles.Mosaic(out).to_px(t["lat"], t["lon"])
    im = Image.open(out).convert("RGB").crop((int(x - size / 2), int(y - size / 2), int(x + size / 2), int(y + size / 2)))
    d = ImageDraw.Draw(im)
    o = (size / 2, size / 2)
    for a in (-fov / 2, fov / 2):
        th = math.radians(t["heading"] + a)
        d.line([o, (o[0] + math.sin(th) * 200, o[1] - math.cos(th) * 200)], fill="red", width=2)
    d.ellipse([o[0] - 6, o[1] - 6, o[0] + 6, o[1] + 6], fill="red", outline="white")
    d.rectangle([0, 0, size, 20], fill="black")
    d.text((4, 2), f"satellite ({source}), north up, {size * meta['m_per_px']:.0f} m wide", fill="yellow", font=_font(14))
    return im


def all_around(views: list[dict]) -> list[dict]:
    """The views of the nearest panorama, clockwise: at the right place one of them looks the photo's way, whatever the comparison preferred."""
    if not views:
        return []
    first = min(views, key=lambda v: v.get("distance") or 0)["id"]
    return sorted((v for v in views if v["id"] == first), key=lambda v: v["heading"])


def make_sheet(cells: list, title: str, out: Path, around: list[dict] | None = None) -> None:
    from PIL import Image, ImageDraw, ImageOps
    from baidu_pano import _font
    S = Image.new("RGB", (1320, 30 + 2 * 520 + (24 + 2 * 250 if around else 0)), "black")
    d = ImageDraw.Draw(S)
    d.text((6, 6), title[:150], fill="yellow", font=_font(17))
    for i, (label, im) in enumerate(cells):
        x, y = i % 2 * 660, 30 + i // 2 * 520
        if im is None:
            d.text((x + 20, y + 220), f"{label}: not available", fill="white", font=_font(17))
            continue
        c = ImageOps.contain(im.convert("RGB"), (656, 492))
        S.paste(c, (x, y + 24))
        d.text((x + 4, y + 3), label[:80], fill="white", font=_font(15))
    if around:
        d.text((4, 1073), "all around from the nearest panorama", fill="white", font=_font(15))
    for i, v in enumerate((around or [])[:8]):
        x, y = i % 4 * 330, 1094 + i // 4 * 250
        S.paste(ImageOps.contain(v["image"].convert("RGB"), (326, 246)), (x, y))
        d.rectangle([x, y, x + 44, y + 18], fill="black")
        d.text((x + 3, y + 1), f"{v['heading']:.0f}", fill="yellow", font=_font(14))
    S.save(out, quality=88)


# ---------------------------------------------------------------- one-by-one trials

PENDING = ("untested", "look", "no-street-view", "failed")


def next_trial(tr: dict) -> dict | None:
    return next((t for t in tr["trials"] if t["status"] in ("untested", "failed")), None)


def look_order(trials: list[dict]) -> list[dict]:
    """Trials waiting for eyes, most promising first: rank by inliers plus rank by similarity. The layout score only decides ties."""
    t = [x for x in trials if x["status"] == "look"]
    pos = {}
    for key in ("inliers", "similarity"):
        for x in t:
            pos[x["id"]] = pos.get(x["id"], 0) + sum(1 for y in t if (y.get(key) or 0) > (x.get(key) or 0))
    return sorted(t, key=lambda x: (pos[x["id"]], -x["score"])) + [x for x in trials if x["status"] == "no-street-view"]


def summary(tr: dict) -> str:
    found = [t for t in tr["trials"] if t["status"] in ("machine-match", "confirmed")]
    left = [t for t in tr["trials"] if t["status"] in PENDING]
    lines = [f"{t['id']:>4} {t['status']:15} layout {t['score']:.2f}" + (f" (mirror {t['mirror']:.2f})" if t.get("mirror") is not None else "")
             + f"  inliers {t['inliers'] if t.get('inliers') is not None else '-':>3}  {t['lat']:.5f},{t['lon']:.5f} h{t['heading']}  {t['name']}"
             + (f"  | {t['why']}" if t.get("why") else "") for t in tr["trials"]]
    if any(t["status"] == "confirmed" for t in found):
        lines.append(f"Confirmed: {', '.join(t['id'] for t in found if t['status'] == 'confirmed')}")
    elif found:
        lines.append(f"{found[0]['id']} matches a street view by geometry. Open its sheet, compare three fixed features, then `verdict {found[0]['id']} confirm --feature … (x3)` or reject it and run `test` again.")
    elif not left:
        lines.append("All matches tried and rejected: the place is not among them. Widen the area, check the --see list (a wrong direction or distance hides the right place) or go back to other clues. Don't pick the least bad one.")
    todo = [t["id"] for t in look_order(tr["trials"])]
    if todo and not any(t["status"] == "confirmed" for t in found):
        lines.append(f"Waiting for you to look, in this order: {', '.join(todo)}. Low inliers are not a rejection: open each sheet and record a verdict.")
    un = [t["id"] for t in tr["trials"] if t["status"] in ("untested", "failed")]
    if un:
        lines.append(f"Not tried yet: {', '.join(un)}" + ("" if found else " → run `test`"))
    return "\n".join(lines)


def _save(path: Path, tr: dict) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(tr, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _load(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"{path} not found: run `groundsky.py match` first")
    return json.loads(path.read_text(encoding="utf-8"))


def street_views(t: dict, radius: float, per: int, proxy: str | None, cache: Path) -> list[dict]:
    """Views all around from the panoramas next to the camera position (the layout heading may be wrong)."""
    import gsv
    from concurrent.futures import ThreadPoolExecutor
    panos = gsv.panos_around(t["lat"], t["lon"], 0, radius, per, 7, proxy, cache)
    jobs = [{"id": p, "wgs": [la, lo], "distance": d, "heading": (t["heading"] + a) % 360} for p, la, lo, d in panos for a in range(0, 360, 45)]

    def one(j):
        try:
            return dict(j, image=gsv.render(j["id"], j["heading"], 5, 75, 640, 480, proxy, cache, strict=True))
        except Exception:  # noqa: BLE001
            return None
    with ThreadPoolExecutor(8) as ex:
        ok = [v for v in ex.map(one, jobs) if v]
    if jobs and not ok:
        raise RuntimeError("panoramas exist but none could be rendered")
    return ok


def test_one(t: dict, photo, views: list[dict], min_inliers: int, embed=None) -> dict | None:
    """Fill in inliers and status; returns the view to show."""
    if not views:
        t["status"] = "no-street-view"
        return None
    from concurrent.futures import ThreadPoolExecutor
    import match
    with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        inl = [a for a, _ in ex.map(lambda v: match.sift_inliers(photo, v["image"]), views)]
    k = int(np.argmax(inl))
    t["inliers"] = int(inl[k])
    if inl[k] >= min_inliers:
        t["status"] = "machine-match"
    else:
        t["status"] = "look"
        if embed:                      # no geometric match: show the view that looks most like the photo
            E = embed([photo] + [v["image"] for v in views])
            sims = E[1:] @ E[0]
            k = int(np.argmax(sims))
            t["similarity"] = round(float(sims[k]), 3)
    t["view"] = {"pano": views[k]["id"], "wgs": views[k]["wgs"], "heading": round(views[k]["heading"])}
    return views[k]


# ---------------------------------------------------------------- commands

def _bbox(lat: float, lon: float, m: float) -> tuple[float, float, float, float]:
    dla, dlo = m / 110574, m / (111320 * math.cos(math.radians(lat)))
    return lat - dla, lon - dlo, lat + dla, lon + dlo


def _candidates(path: Path) -> list[tuple[str, float, float]]:
    """{name: [lat, lon]} (poi.py, osm.py, paving.py where), [{name?, lat, lon}] or an envmatch-style {"candidates": [...]}."""
    d = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(d, dict) and isinstance(d.get("candidates"), list):
        d = d["candidates"]
    if isinstance(d, dict):
        rows = [(k, v) for k, v in d.items()]
    else:
        rows = [(x.get("name") or x.get("label") or f"candidate {i}", x) for i, x in enumerate(d, 1)]
    out = []
    for name, v in rows:
        if isinstance(v, dict):
            v = v.get("wgs") or [v.get("lat"), v.get("lon")]
        if isinstance(v, (list, tuple)) and len(v) >= 2 and None not in v[:2]:
            out.append((str(name), float(v[0]), float(v[1])))
    if not out:
        sys.exit(f"No coordinates in {path}")
    return out


def load_plan(centers: list[tuple[str, float, float]], radius: float, items: list[dict], proxy, cache: Path, elements: list | None = None) -> Plan:
    margin = 160 + min(max((it["dist"][1] for it in items), default=0), 900)
    if elements is None:
        import osm
        elements = []
        boxes = [_bbox(la, lo, radius + margin) for _, la, lo in centers]
        for i in range(0, len(boxes), 4):           # a few places per query, one query after another: public Overpass servers are shared
            elements += osm.run(build_query(boxes[i:i + 4], items), proxy, cache / "osm").get("elements", [])
    return Plan(elements, items, (centers[0][1], centers[0][2]))


def cmd_match(args) -> None:
    width = args.width
    if args.photo:
        from _image import open_photo
        width = open_photo(args.photo, "photo").width
    items = [parse_see(s, args.fov, width) for s in args.see]
    if len(items) < 2:
        sys.exit("Give at least two --see: one thing is found almost everywhere")
    if args.area:
        la, lo, radius = (float(v) for v in args.area.split(","))
        if radius > 2000:
            sys.exit("--area radius is limited to 2000 m: split a larger area, or narrow it first")
        centers, named = [("area", la, lo)], None
    else:
        centers = named = _candidates(Path(args.candidates))
        radius = args.radius
    if named and max(geo.distance(named[0][1:], c[1:]) for c in named) > 100000:
        # local metres are only flat nearby: candidates in different cities are scored city by city
        groups: list[list] = []
        for c in named:
            g = next((g for g in groups if geo.distance(g[0][1:], c[1:]) < 50000), None)
            g.append(c) if g else groups.append([c])
    else:
        groups = [centers]
    given = json.loads(Path(args.osm_json).read_text(encoding="utf-8"))["elements"] if args.osm_json else None
    rows, info = [], []
    for n, g in enumerate(groups):
        plan = load_plan(g, radius, items, args.proxy, args.cache, given)
        cams = plan.cameras(args.step, [c[1:] for c in g], radius)
        r = match_plan(plan, cams)
        rows += [dict(x, group=n) for x in results(plan, r, g if named else None, radius, args.top, args.apart)]
        info.append({"centers": g, "radius": radius, "around": [round(g[0][1], 5), round(g[0][2], 5)], "cameras": len(cams), "buildings": len(plan.rings), "streets": len(plan.ways),
                     "weights": {it["see"]: w for it, w in zip(items, r["weights"])},
                     "not_mapped": [it["see"] for it, m in zip(items, r["mapped"]) if not m]})
    rows.sort(key=lambda x: -x["score"])
    rows = rows[:args.top]
    for i, t in enumerate(rows, 1):
        t.update(id=f"T{i}", status="untested", inliers=None)
    tr = {"photo": str(Path(args.photo).resolve()) if args.photo else None, "fov": args.fov, "see": [it["see"] for it in items], "width": width,
          "osm": info, "trials": rows}
    if args.osm_json:
        tr["osm_json"] = str(Path(args.osm_json).resolve())
    _save(Path(args.out), tr)
    print(summary(tr))
    for x in info:
        if x["not_mapped"]:
            print(f"Not mapped in OSM around {x['around']}: {', '.join(x['not_mapped'])} (no weight; not held against any place)")
        if x["buildings"] < 20:
            print(f"Only {x['buildings']} buildings mapped around {x['around']}: directions blocked by buildings are unreliable there")
    close = [t for t in rows if t["score"] >= rows[0]["score"] - 2]
    print(f"{len(close)} match{'es' if len(close) != 1 else ''} within 2 bits of the best (as good as tied). The order is a search order, not an answer: `groundsky.py test --trials {args.out}` tries them one by one.")
    print(f"-> {args.out}")


def cmd_test(args) -> None:
    path = Path(args.trials)
    tr = _load(path)
    photo_path = args.photo or tr.get("photo")
    if not photo_path:
        sys.exit("test needs the photo: pass --photo")
    from _image import open_photo
    import match
    photo = open_photo(photo_path, "photo")
    q = photo
    if args.query_box:
        x = [int(float(v)) for v in args.query_box.split(",")]
        q = photo.crop(tuple(x))
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    done = [t for t in tr["trials"] if t["status"] in ("machine-match", "confirmed")]
    if done and not args.all:
        print(summary(tr))
        return
    embed = None
    if not args.no_similarity:
        match._proxy_env(args.proxy)
        try:
            E = match.Embedder("dino")
            embed = lambda ims: E.embed(ims)[:, 0]  # noqa: E731
        except SystemExit as e:                     # model not downloadable: SIFT alone still works
            print(f"similarity model unavailable, going on with SIFT only: {str(e).splitlines()[0]}", file=sys.stderr)
    items = [parse_see(s, tr["fov"], tr.get("width")) for s in tr["see"]]
    given = json.loads(Path(tr["osm_json"]).read_text(encoding="utf-8"))["elements"] if tr.get("osm_json") else None
    plans: dict[int, Plan] = {}

    def plan_of(t):                    # the same query as `match`, so it comes from the cache
        k = t["group"]
        if k not in plans:
            plans[k] = load_plan(tr["osm"][k]["centers"], tr["osm"][k]["radius"], items, args.proxy, args.cache, given)
        return plans[k]
    n = 0
    for t in tr["trials"]:
        if t["status"] not in ("untested", "failed") or (args.max and n >= args.max):
            continue
        n += 1
        view, views = None, []
        try:
            views = street_views(t, args.radius, args.per, args.proxy, args.cache / "gsv")
            view = test_one(t, q, views, args.min_inliers, embed)
        except Exception as e:  # noqa: BLE001  a service failure is not a result: the trial stays open and the next one goes on
            t.update(status="failed", why=f"street view failed: {str(e)[:120]}")
        else:
            t.pop("why", None)
        pics = []
        for name, fn in (("OSM plan", lambda: draw_plan(plan_of(t), t, tr["fov"])),
                         ("satellite", lambda: draw_sky(t, tr["fov"], args.proxy, args.cache, args.source))):
            try:
                pics.append((name, fn()))
            except (Exception, SystemExit) as e:  # noqa: BLE001
                print(f"{t['id']}: {name} not drawn ({str(e)[:100]})", file=sys.stderr)
                pics.append((name, None))
        sheet = out / f"{t['id']}.jpg"
        v = t.get("view")
        make_sheet([("photo", photo), (f"street view {v['pano'][-8:]} heading {v['heading']}" if view else "street view", view and view["image"]), *pics],
                   f"{t['id']} {t['name']}  {t['lat']:.5f},{t['lon']:.5f}  layout {t['score']:.2f}  inliers {t.get('inliers')}  {t['status']}", sheet, all_around(views))
        t["sheet"] = str(sheet)
        _save(path, tr)
        print(f"{t['id']} {t['status']}: inliers {t.get('inliers')}  -> {sheet}", flush=True)
        if t["status"] == "machine-match" and not args.all:
            break
    print(summary(tr))


def cmd_verdict(args) -> None:
    path = Path(args.trials)
    tr = _load(path)
    t = next((x for x in tr["trials"] if x["id"].lower() == args.id.lower()), None)
    if not t:
        sys.exit(f"No trial {args.id}; there are {', '.join(x['id'] for x in tr['trials'])}")
    if not t.get("sheet"):
        sys.exit(f"{t['id']} has no sheet yet: run `test` first, a verdict needs something you looked at")
    if args.verdict == "confirm":
        feats = list(dict.fromkeys(f.strip().casefold() for f in args.feature or [] if f.strip()))
        if len(feats) < 3:
            sys.exit(f"confirm needs three different fixed features seen in both pictures (windows, balconies, kerbs, roof line…), one --feature each; got {len(feats)}")
        t.update(status="confirmed", features=args.feature, why=args.why or "")
    else:
        if not args.why:
            sys.exit("reject needs --why: what is different (not \"few inliers\": season, date and lens cause those too)")
        t.update(status="rejected", why=args.why)
    _save(path, tr)
    print(summary(tr))


def cmd_status(args) -> None:
    print(summary(_load(Path(args.trials))))


def cmd_kinds(args) -> None:
    for k, (alts, d, tall) in KINDS.items():
        print(f"{k:11} {d[0]:g}-{d[1]:g} m{' tall' if tall else '':5}  " + " or ".join(" + ".join(f"{a}={'*' if v is None else '|'.join(v)}" for a, v in alt.items()) for alt in alts))
    print("building    a building wall in that direction (2-60 m)\nopen        no building in that direction up to the distance (0-40 m)\n"
          "road        direction of the street you stand on (road@0 = straight ahead)\njunction    a street junction (3-60 m)\nshop=<name> a named shop or business (2-80 m)")


def _neg(argv: list[str]) -> list[str]:
    return [" " + a if re.match(r"^-\d[\d.]*(,-?[\d.]+)+$", a) else a for a in argv]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def net(p):
        p.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
        p.add_argument("--cache", type=Path, default=Path(".geo-cache"))
    m = sub.add_parser("match")
    g = m.add_mutually_exclusive_group(required=True)
    g.add_argument("--area", help="lat,lon,radius in m (at most 2000): search every street in it")
    g.add_argument("--candidates", help="JSON with candidate points: score only around them")
    m.add_argument("--radius", type=float, default=60, help="with --candidates: how far the camera may be from the point (default 60 m)")
    m.add_argument("--photo")
    m.add_argument("--width", type=int, help="photo width in px, for x=<px> without --photo")
    m.add_argument("--fov", type=float, default=67, help="horizontal field of view of the photo in degrees (default 67)")
    m.add_argument("--see", action="append", required=True, help="kind@direction[:min-max], repeatable")
    m.add_argument("--step", type=float, default=10, help="spacing of the camera positions tried (default 10 m)")
    m.add_argument("--apart", type=float, default=50, help="with --area: minimum distance between two matches (default 50 m)")
    m.add_argument("--top", type=int, default=30, help="matches kept for testing (default 30: the order is rough, the right spot is often far down)")
    m.add_argument("--osm-json", help="use this Overpass reply (out geom) instead of asking a server")
    m.add_argument("--out", required=True)
    net(m)
    t = sub.add_parser("test")
    t.add_argument("--trials", required=True)
    t.add_argument("--photo")
    t.add_argument("--query-box", help="x0,y0,x1,y1: compare only this part of the photo (leave out people, cars, sky)")
    t.add_argument("--out-dir", required=True)
    t.add_argument("--radius", type=float, default=45, help="panoramas up to this far from the camera position (default 45 m)")
    t.add_argument("--per", type=int, default=5, help="panoramas per trial (default 5)")
    t.add_argument("--min-inliers", type=int, default=15)
    t.add_argument("--max", type=int, default=0, help="stop after this many trials (0 = all)")
    t.add_argument("--all", action="store_true", help="go on after a match, to look for a second place that also fits")
    t.add_argument("--no-similarity", action="store_true", help="SIFT only, don't load DINOv2")
    t.add_argument("--source", default="google", help="satellite source of tiles.py (google, esri, pnoa)")
    net(t)
    v = sub.add_parser("verdict")
    v.add_argument("id")
    v.add_argument("verdict", choices=["confirm", "reject"])
    v.add_argument("--why")
    v.add_argument("--feature", action="append")
    v.add_argument("--trials", required=True)
    s = sub.add_parser("status")
    s.add_argument("--trials", required=True)
    sub.add_parser("kinds")
    args = ap.parse_args(_neg(sys.argv[1:]))
    {"match": cmd_match, "test": cmd_test, "verdict": cmd_verdict, "status": cmd_status, "kinds": cmd_kinds}[args.cmd](args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
