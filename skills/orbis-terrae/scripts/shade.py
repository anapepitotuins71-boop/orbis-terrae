#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "numpy"]
# ///
"""Shadows of buildings at a place and time, and the reverse: at what time of day the shadows were like that.

What shademap.app shows on a map, computed here from OpenStreetMap buildings, so that it can also be asked backwards.

  when    the photo shows some spots in the sun and others in the shade: which hours (of one day, or of a range of dates) leave them like that
  map     the shadows drawn on the satellite image at one time, to compare their edges with the photo

How to choose the spots for `when`: find in the satellite image the exact point of the pavement where the photo shows a clear edge between sun and
shade, and give one point on each side of it (`--sun` on the lit side, `--shade` on the dark side). Two or three pairs far apart are worth more
than ten points together. A third number is the height of the spot above the ground (a lit window on the third floor: lat,lon,8); put it half a
metre in front of the wall. Shade under trees, awnings, cars and lamp posts does not count: only buildings (and mountains with --terrain).

Heights: `height` in OSM, else its number of floors x 3.2 m, else the usual height of the houses around that have one (or --default-height: count
the floors in the photo). Every time is computed three times, with the heights lower, as they are, and higher: 10% for a mapped height, 20% for
floors, 40% for an assumed one. FIRM = the spots stay as seen in the three; FITS = with the heights as they are; POSSIBLE = only if some building
is lower or higher than mapped. Answer with the whole possible window: on four photos of known time it held the real hour in all, the part that
fits only in one.
Flat ground and flat roofs are assumed; on a steep street the windows move. An empty result means that the point, a height or the date is wrong,
not that the photo is false.

Examples:
  shade.py when --at 42.8806,-8.5446 --date 2024-06-06 --tz Europe/Madrid --sun 42.88071,-8.54543 --shade 42.88064,-8.54541
  shade.py when --at 42.8806,-8.5446 --dates 2024-03-01:2024-10-31 --tz Europe/Madrid --sun ... --shade ... --ratio 1.4 --out when.json
  shade.py map --at 42.8806,-8.5446 --time 2024-06-06T18:30 --tz Europe/Madrid --out shade.jpg
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
from _net import PROXY_HELP  # noqa: E402
import engines  # noqa: E402
import geo  # noqa: E402
import osm  # noqa: E402
import sun  # noqa: E402

FLOOR_M = 3.2
DOUBT = {"height": 0.1, "floors": 0.2, "assumed": 0.4}
SIDES = (-1, 0, 1)       # heights lower, as they are, higher
PLAIN_M = 7.0            # a house of two floors, where nothing around has a height
MIN_KNOWN = 5
LOW_SUN = 3.0            # below this elevation shadows are longer than 19 times the height: houses outside the box decide, not the ones in it
MAX_DAYS = 400


# ---------------------------------------------------------------- buildings

def parse_height(tags: dict, default: float | None) -> tuple[float, str]:
    """(metres, where it comes from: height, floors or assumed)."""
    m = re.match(r"\s*(\d+(?:[.,]\d+)?)\s*(m\b|ft\b|'|$)", str(tags.get("height") or tags.get("building:height") or ""))
    if m and float(m[1].replace(",", ".")) > 0:
        return float(m[1].replace(",", ".")) * (0.3048 if m[2] in ("ft", "'") else 1), "height"
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(tags.get("building:levels") or ""))
    if m and float(m[1]) > 0:
        roof = re.match(r"\s*(\d+(?:\.\d+)?)", str(tags.get("roof:levels") or ""))
        return (float(m[1]) + (float(roof[1]) * 0.5 if roof else 0)) * FLOOR_M, "floors"
    return default, "assumed"


def _base(tags: dict) -> float:
    """Height at which a part starts (a bridge between two houses, an overhang)."""
    for key, unit in (("min_height", 1.0), ("building:min_level", FLOOR_M)):
        m = re.match(r"\s*(\d+(?:\.\d+)?)", str(tags.get(key) or ""))
        if m:
            return float(m[1]) * unit
    return 0.0


def _join(ways: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Closed rings from the member ways of a multipolygon, which may come in pieces and in either direction."""
    rings, left = [], [list(w) for w in ways if len(w) > 1]
    while left:
        ring = left.pop(0)
        while ring[0] != ring[-1]:
            for i, w in enumerate(left):
                if ring[-1] in (w[0], w[-1]):
                    ring += (w if ring[-1] == w[0] else w[::-1])[1:]
                    left.pop(i)
                    break
            else:
                break
        if ring[0] == ring[-1] and len(ring) > 3:
            rings.append(ring)
    return rings


def parse_buildings(data: dict, at: tuple[float, float], default_height: float | None = None) -> list[dict]:
    """OSM elements → [{id, name, rings (metres east, north of `at`), h, base, source}]. An outline whose parts are mapped is replaced by them."""
    out = []
    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        part = tags.get("building:part", "no") != "no"
        if not part and tags.get("building", "no") == "no":
            continue
        if tags.get("location") == "underground" or tags.get("building") in ("roof", "ruins") and "height" not in tags:
            continue
        if el["type"] == "way":
            lines = [[(p["lat"], p["lon"]) for p in el.get("geometry") or []]]
        else:
            lines = [[(p["lat"], p["lon"]) for p in m.get("geometry") or []] for m in el.get("members") or [] if m.get("type") == "way"]
        rings = [[geo._enu(p, at) for p in ring] for ring in _join(lines)]
        if not rings:
            continue
        h, source = parse_height(tags, default_height)
        out.append({"id": f"{el['type']}/{el['id']}", "name": tags.get("name"), "rings": rings, "h": h, "base": _base(tags), "source": source, "part": part})
    parts = [b for b in out if b["part"] and b["source"] != "assumed"]
    replaced = set()
    for b in out:
        if not b["part"] and any(inside(_mean(p["rings"][0]), b["rings"]) for p in parts):
            replaced.add(b["id"])
    out = [b for b in out if b["id"] not in replaced and not (b["part"] and b["source"] == "assumed")]
    if default_height is None:                              # a fixed low value gave shadows half as long as the real ones in a street of five floors
        known = sorted(b["h"] for b in out if not b["part"] and b["source"] != "assumed")
        default_height = known[len(known) // 2] if len(known) >= MIN_KNOWN else PLAIN_M
        for b in out:
            if b["source"] == "assumed":
                b["h"] = default_height
    return out


def _mean(ring) -> tuple[float, float]:
    pts = ring[:-1]
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def _circle(rings) -> tuple[float, float, float]:
    xs, ys = [p[0] for ring in rings for p in ring], [p[1] for ring in rings for p in ring]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    return cx, cy, max(math.hypot(x - cx, y - cy) for x, y in zip(xs, ys)) + 0.01


def inside(p: tuple[float, float], rings) -> bool:
    odd = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
                odd = not odd
    return odd


def fetch_buildings(at: tuple[float, float], radius: float, default_height: float | None, proxy: str | None, cache: Path) -> list[dict]:
    w, s, e, n = engines._box(at, radius).split(",")
    kinds = "".join(f'{t}["{k}"]({s},{w},{n},{e});' for t in ("way", "relation") for k in ("building", "building:part"))
    return parse_buildings(osm.run(f"[out:json][timeout:60];({kinds});out geom;", proxy, cache), at, default_height)


# ---------------------------------------------------------------- shade

def crossings(p: tuple[float, float], az: float, rings) -> list[tuple[float, float]]:
    """Stretches (from, to: metres) of the ground line that leaves p towards the azimuth and lie over the footprint."""
    ux, uy = math.sin(math.radians(az)), math.cos(math.radians(az))
    hits = []
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            # side of each end with respect to the ray; an end exactly on it counts as on one side only, so corners are crossed once
            a, b = ux * (y1 - p[1]) - uy * (x1 - p[0]), ux * (y2 - p[1]) - uy * (x2 - p[0])
            if (a > 0) == (b > 0):
                continue
            t = a / (a - b)
            d = ux * (x1 + t * (x2 - x1) - p[0]) + uy * (y1 + t * (y2 - y1) - p[1])
            if d > 0:
                hits.append(d)
    hits.sort()
    if len(hits) % 2:                                       # the point itself is over the footprint
        hits.insert(0, 0.0)
    return list(zip(hits[::2], hits[1::2]))


def blocker(p: tuple[float, float], z: float, az: float, el: float, buildings: list[dict], side: int = 0) -> dict | None:
    """The building between the point (z metres above the ground) and the sun, or None."""
    slope = math.tan(math.radians(el))
    ux, uy = math.sin(math.radians(az)), math.cos(math.radians(az))
    for b in buildings:
        scale = 1 + side * DOUBT[b["source"]]
        top, base = b["h"] * scale, b["base"] * scale
        if "circle" not in b:
            b["circle"] = _circle(b["rings"])
        cx, cy, r = b["circle"]                              # most buildings are out of the way: behind, to a side, or too far for their height
        dx, dy = cx - p[0], cy - p[1]
        ahead = dx * ux + dy * uy
        if abs(dx * uy - dy * ux) > r or ahead < -r or z + (ahead - r) * slope > top:
            continue
        for d0, d1 in crossings(p, az, b["rings"]):
            if z + d0 * slope < top and z + d1 * slope > base:
                return b
    return None


def states(p, z: float, az: float, el: float, buildings: list[dict], horizon=None) -> tuple[bool, bool, bool]:
    """In the sun? With the heights lower, as they are, and higher."""
    if horizon is not None and horizon[round(az) % 360] > el:
        return False, False, False
    return tuple(blocker(p, z, az, el, buildings, side) is None for side in SIDES)


def verdict(points: list[dict], az: float, el: float, buildings: list[dict], horizon=None) -> str | None:
    """'firm': every spot is as seen with low, mapped and high heights. 'fits': with the mapped ones. 'possible': each spot is as seen with some
    of the three, not always the same (each building has its own error). None: some spot never is."""
    level = "firm"
    for q in points:
        ok = [s == q["lit"] for s in states(q["xy"], q["z"], az, el, buildings, horizon)]
        if not any(ok):
            return None
        if not all(ok):
            level = "possible" if not ok[1] or level == "possible" else "fits"
    return level


def terrain_horizon(at: tuple[float, float], proxy: str | None, cache: Path):
    """Elevation angle of the relief for each whole degree of azimuth."""
    import numpy as np
    import terrain
    dem = terrain.DEM(at, 20000, 12, cache / "dem", proxy)
    ground = float(dem.sample(np.array([at[0]]), np.array([at[1]]))[0])
    ang, _ = terrain.cast(dem, at, ground + 1.6, np.arange(360.0), 20000, near=150.0, n=500)
    return ang.max(axis=1)


# ---------------------------------------------------------------- when

def windows(rows: list[tuple]) -> list[dict]:
    """[(datetime, verdict or None)] at even steps → stretches in which something fits, with the parts that are 'firm' and that fit at least."""
    def parts(run, levels):
        out = []
        for i, (t, v) in enumerate(run):
            if v in levels:
                if i and run[i - 1][1] in levels:
                    out[-1][1] = t
                else:
                    out.append([t, t])
        return out

    out, run = [], []
    for t, v in [*rows, (None, None)]:
        if v:
            run.append((t, v))
        elif run:
            out.append({"from": run[0][0], "to": run[-1][0], "fits": parts(run, ("firm", "fits")), "firm": parts(run, ("firm",))})
            run = []
    return out


def day_rows(at, day: date, tz: ZoneInfo, step: int, test) -> list[tuple]:
    rows = []
    for t in sun._day_steps(day, tz, step):
        az, el = sun.sun_position(*at, t.astimezone(timezone.utc))
        rows.append((t, test(az, el) if el >= LOW_SUN else None))
    return rows


def _hm(t) -> str:
    return t.strftime("%H:%M")


def _text(w: dict) -> str:
    def spans(name):
        return ", ".join(f"{_hm(a)}-{_hm(b)}" for a, b in w[name])
    whole = f"{_hm(w['from'])}-{_hm(w['to'])}"
    if spans("firm") == whole:
        return whole + " FIRM"
    if not w["fits"]:
        return whole + " possible"
    return whole + f" possible (fits {spans('fits')}" + (f"; FIRM {spans('firm')}" if w["firm"] else "") + ")"


def cmd_when(args) -> None:
    buildings = fetch_buildings(args.at, args.radius, args.default_height, args.proxy, args.cache)
    describe(buildings, args)
    points = [{"name": f"{'sun' if lit else 'shade'} {i}", "lit": lit, "ll": q[:2], "z": q[2], "xy": geo._enu(q[:2], args.at)}
              for lit, group in ((True, args.sun), (False, args.shade)) for i, q in enumerate(group or [], 1)]
    if not points and args.ratio is None and args.shadow_bearing is None:
        sys.exit("Nothing to test: give --sun and --shade spots, or --ratio / --shadow-bearing.")
    for q in points:
        if math.hypot(*q["xy"]) > args.radius * 0.8:
            sys.exit(f"{q['name']} is {math.hypot(*q['xy']):.0f} m from --at: buildings around it may be missing. Raise --radius or move --at.")
        over = next((b for b in buildings if b["base"] <= q["z"] < b["h"] and inside(q["xy"], b["rings"])), None)
        if over:
            sys.exit(f"{q['name']} ({q['ll'][0]},{q['ll'][1]}) is inside the building {over['name'] or over['id']}: move it to the street.")
    horizon = terrain_horizon(args.at, args.proxy, args.cache) if args.terrain else None
    tz = ZoneInfo(args.tz)
    target = sun.elev_from_ratio(args.ratio) if args.ratio is not None else None

    def test(az, el):
        if target is not None and abs(el - target) > args.tol:
            return None
        if args.shadow_bearing is not None and abs(sun._ang_diff(az, (args.shadow_bearing + 180) % 360)) > args.az_tol:
            return None
        return verdict(points, az, el, buildings, horizon)

    first, last = args.dates or (args.date, args.date)
    days = [first + timedelta(d) for d in range(0, (last - first).days + 1, args.step_days)]
    found = []
    for day in days:
        ws = windows(day_rows(args.at, day, tz, args.step_min, test))
        if ws:
            found.append((day, ws))
    if len(days) == 1 and points:
        print("\nEach spot along the day (with the heights as they are):")
        for q in points:
            lit = windows(day_rows(args.at, first, tz, args.step_min, lambda az, el, q=q: "firm" if states(q["xy"], q["z"], az, el, buildings, horizon)[1] else None))
            print(f"  {q['name']}: in the sun {', '.join(_hm(w['from']) + '-' + _hm(w['to']) for w in lit) or 'at no time'}")
    print(f"\nHours that fit what the photo shows ({args.tz}, every {args.step_min} min):")
    for day, ws in found[:args.top]:
        print(f"  {day}  " + "   ".join(_text(w) for w in ws))
    if len(found) > args.top:
        print(f"  ... {len(found) - args.top} more days in --out")
    if not found:
        print("  none. Check the spots on the satellite image (`shade.py map`), the heights of the houses around them, and the dates.")
    elif len(days) > 1:
        print(f"{len(found)} of {len(days)} days tested have some hour that fits.")
    if points and horizon is None:
        print("Mountains not counted: add --terrain in a valley.")
    if args.out:
        def plain(w):
            return {k: v.isoformat() if k in ("from", "to") else [[a.isoformat(), b.isoformat()] for a, b in v] for k, v in w.items()}
        args.out.write_text(json.dumps({
            "at": list(args.at), "tz": args.tz, "spots": [{k: q[k] for k in ("name", "lit", "ll", "z")} for q in points],
            "ratio": args.ratio, "shadow_bearing": args.shadow_bearing, "terrain": args.terrain, "heights": heights(buildings),
            "days_tested": len(days), "days": [{"date": d.isoformat(), "windows": [plain(w) for w in ws]} for d, ws in found]},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {args.out}")


def heights(buildings: list[dict]) -> dict:
    return {k: sum(b["source"] == k for b in buildings) for k in ("height", "floors", "assumed")}


def describe(buildings: list[dict], args) -> None:
    if not buildings:
        sys.exit(f"OpenStreetMap has no buildings within {args.radius:.0f} m: shadows can't be computed here. Look at shademap.app (`engines.py links --need shadows`).")
    n = heights(buildings)
    guess = next((b["h"] for b in buildings if b["source"] == "assumed"), None)
    print(f"{len(buildings)} buildings within {args.radius:.0f} m: {n['height']} with height, {n['floors']} with floors"
          + (f", {n['assumed']} without either: assumed {guess:.1f} m" + (", as the houses around" if args.default_height is None and n["height"] + n["floors"] >= MIN_KNOWN else "")
             if guess is not None else ""))
    if n["assumed"] > len(buildings) / 3:
        print("Warning: many heights are assumed. Count the floors in the photo and give --default-height (floors x 3.2).")


# ---------------------------------------------------------------- map

def shadow_polygons(b: dict, az: float, el: float) -> list[list[tuple[float, float]]]:
    """Ground shadow of a flat-roofed block, as polygons to be painted together (metres)."""
    ux, uy = -math.sin(math.radians(az)), -math.cos(math.radians(az))
    near, far = b["base"] / math.tan(math.radians(el)), b["h"] / math.tan(math.radians(el))
    out = []
    for ring in b["rings"]:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            out.append([(x1 + ux * near, y1 + uy * near), (x2 + ux * near, y2 + uy * near), (x2 + ux * far, y2 + uy * far), (x1 + ux * far, y1 + uy * far)])
    out += [[(x + ux * d, y + uy * d) for x, y in b["rings"][0]] for d in (near, far)]
    return out


def cmd_map(args) -> None:
    from PIL import Image, ImageDraw
    import tiles
    when = sun._local_time(args.time, args.tz)
    az, el = sun.sun_position(*args.at, when.astimezone(timezone.utc))
    if el < LOW_SUN:
        sys.exit(f"The sun is at {el:.1f}° then: no usable shadows.")
    buildings = fetch_buildings(args.at, args.radius, args.default_height, args.proxy, args.cache)
    describe(buildings, args)
    rings = math.ceil(args.radius / (256 * geo.meters_per_px(args.zoom, args.at[0])))
    base = args.out.with_name(args.out.stem + "_base.jpg")
    meta = tiles.fetch(args.at, args.zoom, rings, base, args.source, args.proxy, args.cache / "tiles")
    if meta["failed_tiles"] >= (2 * rings + 1) ** 2:
        print("Warning: no satellite tile could be downloaded; the shadows are drawn on black.", file=sys.stderr)
    mosaic, im = tiles.Mosaic(base), Image.open(base).convert("RGB")

    def px(p):
        return mosaic.to_px(*geo._ll(p, args.at))

    mask = Image.new("L", im.size, 0)
    dm = ImageDraw.Draw(mask)
    for b in buildings:
        for poly in shadow_polygons(b, az, el):
            dm.polygon([px(p) for p in poly], fill=130)
    for b in buildings:
        dm.polygon([px(p) for p in b["rings"][0]], fill=0)
    im.paste(Image.new("RGB", im.size, (20, 40, 200)), mask=mask)
    d = ImageDraw.Draw(im)
    for b in buildings:
        for ring in b["rings"]:
            d.line([px(p) for p in ring], fill="orange" if b["source"] == "assumed" else "yellow", width=2)
    for spots, color in ((args.sun, "lime"), (args.shade, "red")):
        for q in spots or []:
            x, y = mosaic.to_px(q[0], q[1])
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=color, outline="black")
    im.save(args.out, quality=90)
    print(f"Sun: azimuth {az:.1f}°, elevation {el:.1f}°. Shadows point to {(az + 180) % 360:.0f}°, length {sun.shadow_ratio(el):.2f} x the height.")
    print(f"-> {args.out}: blue = shadow; outline yellow = height known, orange = assumed. The dark shadows of the satellite image itself are from another time.")
    link = next(e for e in engines.catalog()["engines"] if e["id"] == "shademap")
    print(f"Compare with ShadeMap: {engines.link_for(link, args.at, when)[0]}")


# ---------------------------------------------------------------- command line

def _spot(s: str) -> tuple[float, float, float]:
    parts = s.split(",")
    try:
        lat, lon = engines._point(",".join(parts[:2]))
        z = float(parts[2]) if len(parts) == 3 else 0.0
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s.strip()!r}: expected lat,lon or lat,lon,height") from None
    if len(parts) > 3 or z < 0:
        raise argparse.ArgumentTypeError(f"{s.strip()!r}: expected lat,lon or lat,lon,height")
    return lat, lon, z


def _zone(s: str) -> str:
    try:
        ZoneInfo(s)
    except (KeyError, ValueError, OSError):
        raise argparse.ArgumentTypeError(f"{s!r}: unknown time zone, expected a name like Europe/Madrid") from None
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--at", type=engines._point, required=True, help="lat,lon: centre of the scene")
        p.add_argument("--radius", type=float, default=200, help="metres around --at in which buildings are taken, default 200")
        p.add_argument("--default-height", type=float, help="metres for buildings without height or floors in OSM; default: the usual one around")
        p.add_argument("--sun", type=_spot, action="append", help="spot in the sun: lat,lon or lat,lon,height above the ground (repeatable)")
        p.add_argument("--shade", type=_spot, action="append", help="spot in the shade, same format (repeatable)")
        p.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
        p.add_argument("--cache", type=Path, default=Path(".geo-cache"))

    w = sub.add_parser("when", help="hours that fit the sun and shade in the photo")
    common(w)
    g = w.add_mutually_exclusive_group(required=True)
    g.add_argument("--date", type=engines._day)
    g.add_argument("--dates", type=engines._days, help="2024-03-01:2024-10-31")
    w.add_argument("--tz", type=_zone, required=True, help="IANA time zone of the place, e.g. Europe/Madrid")
    w.add_argument("--step-days", type=int, default=7, help="with --dates: test one day in this many, default 7")
    w.add_argument("--step-min", type=int, default=5)
    w.add_argument("--ratio", type=float, help="shadow length of an upright object of height 1, measured in the photo")
    w.add_argument("--tol", type=float, default=3.0, help="tolerance in degrees of sun elevation for --ratio, default 3")
    w.add_argument("--shadow-bearing", type=float, help="compass bearing the shadows point to")
    w.add_argument("--az-tol", type=float, default=10.0, help="tolerance in degrees for --shadow-bearing, default 10")
    w.add_argument("--terrain", action="store_true", help="count the mountains around as well (downloads elevation tiles)")
    w.add_argument("--top", type=int, default=20, help="days printed")
    w.add_argument("--out", type=Path)

    m = sub.add_parser("map", help="draw the shadows on the satellite image")
    common(m)
    m.add_argument("--time", required=True, help="2024-06-06T18:30, may include +02:00")
    m.add_argument("--tz", type=_zone, help="IANA time zone; needed when --time has no offset")
    m.add_argument("--zoom", type=int, default=19)
    m.add_argument("--source", choices=["google", "esri", "pnoa"], default="google")
    m.add_argument("--out", type=Path, required=True)

    args = ap.parse_args([" " + a if re.match(r"^-\d[\d.]*,-?[\d.]+(,[\d.]+)?$", a) else a for a in sys.argv[1:]])
    if not 20 <= args.radius <= 1500 or (args.default_height is not None and args.default_height <= 0):
        ap.error("--radius goes from 20 to 1500 and --default-height must be positive")
    if args.cmd == "when":
        if args.step_days < 1 or not 1 <= args.step_min <= 60 or (args.ratio is not None and args.ratio < 0):
            ap.error("--step-days must be at least 1, --step-min from 1 to 60, --ratio not negative")
        if args.dates and (args.dates[1] - args.dates[0]).days > MAX_DAYS:
            ap.error(f"--dates covers more than {MAX_DAYS} days")
        cmd_when(args)
    else:
        try:
            if sun._local_time(args.time, None) and not args.tz and not re.search(r"(Z|[+-]\d\d:?\d\d)$", args.time):
                ap.error("--time has no UTC offset: add it, or give --tz")
        except ValueError:
            ap.error(f"--time {args.time!r}: expected 2024-06-06T18:30")
        cmd_map(args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
