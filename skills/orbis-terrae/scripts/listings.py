#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["duckdb"]
# ///
"""Business name read in a photo -> coordinates, from Overture Maps Places (open parquet on S3, no key) and from an address.

poi.py asks OSM only. In opus6 six of nine photos with a legible shop name ended without a point because the shop was not in
OSM. Overture Places merges Meta, Microsoft and other open listings, so many shops that OSM lacks are in it
(opus7 development set: Livraria São Luiz 29 m from the photo, KRT Automotive 54 m, Sibella Shisha Bar). The file is read
over HTTP with DuckDB and only the row groups whose bounding box meets your box are downloaded: ask for a SMALL box.

  listings.py "Livraria São Luiz" --place "Ponta Grossa, Brazil" --out pois.json
  listings.py "KRT" --near -24.5,150.0 --radius-km 60
  listings.py "Sibella Shisha" --bbox -2.5,52.9,-0.5,54.0        # west,south,east,north
  listings.py "74 Lê Duẩn" --in-address --bbox 102,8,110,20      # which cities have a listed business at that address
  listings.py --address "Avenida Marechal Rondon 648, Araputanga, Brasil" --out addr.json   # a street address read or found on the web

Cost, measured (informes/opus7-informe.md): about 1–14 s and 0.2–20 MB for a box of a town to a region (1–3°); a whole
country box (8° x 15°) costs ~160 MB and ~13 s. The first query of a run pays ~10 s to read the file footers.

Only results whose name carries every word you searched are written (like poi.py); results that carry only the most
distinctive word are listed apart (--partial writes them too). A shop that is in no listing prints "not found": search the web
for the exact name in quotes plus the country (company registers such as CNPJ pages give the street address), then use --address.

--out writes {label: [lat, lon]} like poi.py --out, so it chains with board.py add --from, gsv.py targets --points and match.py rings.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

S3_ROOT = "https://overturemaps-us-west-2.s3.amazonaws.com"
S3_URI = "s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
FALLBACK_RELEASE = "2026-12-16.0"          # used only when the bucket listing is unreachable
MAX_BOX_DEG = 12.0                          # refuse a box wider than this unless --world


# ---------------------------------------------------------------- names

def fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "")
    return re.sub(r"[^\w]+", " ", "".join(c for c in t if not unicodedata.combining(c)).lower()).strip()


def _non_latin(kw: str) -> bool:
    return bool(re.search(r"[^\x00-\x7f]", re.sub(r"[\u00c0-\u024f\u1e00-\u1eff]", "", kw)))


def words_of(kw: str) -> list[str]:
    return [w for w in fold(kw).split() if len(w) >= 2]


def name_matches(kw: str, name: str) -> bool:
    """Every word of the keyword starts a word of the name (case and accents fold); for a keyword in another script the whole
    folded keyword must be inside the name, because those scripts have no spaces to split on."""
    if _non_latin(kw):
        return fold(kw).replace(" ", "") in fold(name).replace(" ", "")
    ws = words_of(kw)
    n = fold(name)
    # a word of 5+ letters may be the start of a longer one (livraria / livrarias); a shorter one must stand alone, with an optional
    # plural s: 'Sol Salon' is not 'Sola Salons' (opus7 tanda5 t06) and 'Luxx' is not 'Luxembourg'
    return bool(ws) and all(re.search(rf"\b{re.escape(w)}" if len(w) >= 5 else rf"\b{re.escape(w)}s?\b", n) for w in ws)


def prefilter_word(kw: str, numbers: bool = False) -> str:
    """The one fragment the SQL scan filters on (the longest word); the exact check runs in Python afterwards.
    For an address the street word is used, not the house number (a number alone matches everything)."""
    if _non_latin(kw):
        return fold(kw).replace(" ", "")
    ws = [w for w in words_of(kw) if not (numbers and w.isdigit())] if numbers else words_of(kw)
    return max(ws, key=len) if ws else ""


# ---------------------------------------------------------------- boxes

def bbox_near(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    dlat = radius_km / 110.574
    dlon = radius_km / (111.320 * max(math.cos(math.radians(lat)), 0.05))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def parse_bbox(s: str) -> tuple[float, float, float, float]:
    try:
        w, so, e, n = (float(x) for x in s.replace(" ", "").split(","))
    except ValueError:
        raise SystemExit("--bbox needs west,south,east,north in degrees") from None
    if not (-180 <= w < e <= 180 and -90 <= so < n <= 90):
        raise SystemExit("--bbox must satisfy -180 <= west < east <= 180 and -90 <= south < north <= 90")
    return (w, so, e, n)


def pad_box(box, min_deg: float = 0.2, max_deg: float = 3.0):
    """A geocoded town box is padded to at least min_deg a side (the shop may be in the next suburb) and clipped to max_deg."""
    w, s, e, n = box
    cx, cy = (w + e) / 2, (s + n) / 2
    hw = min(max((e - w) / 2, min_deg / 2), max_deg / 2)
    hh = min(max((n - s) / 2, min_deg / 2), max_deg / 2)
    return (cx - hw, cy - hh, cx + hw, cy + hh)


def box_cost_hint(box) -> str:
    deg2 = (box[2] - box[0]) * (box[3] - box[1])
    if deg2 > 40:
        return f"a {deg2:.0f} deg² box downloads 100+ MB; narrow it with --place/--near if you know the region"
    return ""


# ---------------------------------------------------------------- Overture

def latest_release(timeout: int = 20) -> str:
    env = os.environ.get("ORBIS_OVERTURE_RELEASE")
    if env:
        return env
    try:
        url = f"{S3_ROOT}/?list-type=2&prefix=release/&delimiter=/"
        with urllib.request.urlopen(url, timeout=timeout) as r:
            txt = r.read().decode("utf-8")
        rels = re.findall(r"<Prefix>release/([0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+)/</Prefix>", txt)
        if rels:
            return max(rels)
    except Exception as e:  # noqa: BLE001 - offline: fall back, and say so
        print(f"Overture release listing failed ({e}); using {FALLBACK_RELEASE}", file=sys.stderr)
    return FALLBACK_RELEASE


def build_query(release: str, box, frag: str, extra: str = "basic_category AS category, operating_status AS status",
                in_address: bool = False, in_phone: bool = False) -> tuple[str, list]:
    """Parameterised SQL: the box filter on bbox.* lets DuckDB skip row groups; the name filter is a LIKE on the folded name.
    `extra` holds the columns that changed between releases (categories became basic_category/taxonomy); fetch_overture retries without it."""
    sql = f"""
      SELECT names.primary AS name, brand.names.primary AS brand, bbox.ymin AS lat, bbox.xmin AS lon,
             addresses[1].freeform AS street, addresses[1].locality AS locality, addresses[1].country AS country,
             array_to_string(coalesce(phones, []), ' | ') AS phones, confidence{', ' + extra if extra else ''}
      FROM read_parquet('{S3_URI.format(release=release)}', hive_partitioning=1)
      WHERE bbox.xmin BETWEEN ? AND ? AND bbox.ymin BETWEEN ? AND ?
        AND {"regexp_replace(array_to_string(coalesce(phones, []), ' '), '[^0-9]', '', 'g') LIKE ?" if in_phone else
             "strip_accents(lower(coalesce(addresses[1].freeform, ''))) LIKE ?" if in_address else
             "(strip_accents(lower(names.primary)) LIKE ? OR strip_accents(lower(coalesce(brand.names.primary, ''))) LIKE ?)"}
    """
    like = f"%{frag}%"
    return sql, [box[0], box[2], box[1], box[3]] + ([like] if (in_address or in_phone) else [like, like])


def _rx_bytes() -> int | None:
    try:
        t = 0
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
            n, v = line.split(":")
            if n.strip() != "lo":
                t += int(v.split()[0])
        return t
    except Exception:  # noqa: BLE001 - not Linux
        return None


def fetch_overture(box, kw: str, release: str | None = None, in_address: bool = False, in_phone: bool = False) -> tuple[list[dict], dict]:
    """Rows of Overture Places in box whose folded name or brand contains the keyword's longest word. Returns (rows, cost)."""
    import duckdb
    release = release or latest_release()
    frag = re.sub(r"\D", "", kw)[-7:] if in_phone else prefilter_word(kw, numbers=in_address)
    if not frag or (in_phone and len(frag) < 6):
        raise SystemExit("the name has no usable word (need at least 2 letters)")
    frag = frag.replace("\\", "").replace("%", "").replace("_", "")
    t0, b0 = time.time(), _rx_bytes()
    con = duckdb.connect()
    try:
        con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2'; SET http_timeout=60000;")
    except duckdb.Error as exc:
        sys.exit(f"DuckDB can't load its httpfs extension (extensions.duckdb.org must be reachable once): {str(exc).splitlines()[0]}\n"
                 "places.py searches the same Overture data without it.")
    try:
        cur = con.execute(*build_query(release, box, frag, in_address=in_address, in_phone=in_phone))
    except duckdb.BinderException as e:      # a column of the newer schema is missing in this release: ask for the core ones only
        print(f"Overture {release}: optional columns unavailable ({str(e).splitlines()[0][:80]}); retrying with the core ones", file=sys.stderr)
        cur = con.execute(*build_query(release, box, frag, extra="", in_address=in_address, in_phone=in_phone))
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    b1 = _rx_bytes()
    cost = {"seconds": round(time.time() - t0, 1), "mb": round((b1 - b0) / 1e6, 1) if b0 is not None and b1 is not None else None,
            "release": release}
    return rows, cost


def address_matches(kw: str, street: str) -> bool:
    """Every token of the address (the house number included, as a whole token) is in the listing's street line."""
    toks = fold(kw).split()
    have = set(fold(street).split()) | {t for t in fold(street).split()}
    return bool(toks) and all(t in have or (len(t) > 2 and re.search(rf"\b{re.escape(t)}", fold(street))) for t in toks)


def phone_matches(kw: str, phones: str) -> bool:
    """A listed number must END with the digits read in the photo: all of them up to 9 (area code included), at least 6.
    The country code is not compared. A 7-digit substring anywhere was too loose: over Greece '24310 33230' matched six
    numbers of other towns that merely contained '1033230' (opus7, tanda8 t03 check)."""
    d = re.sub(r"\D", "", kw)
    d = d[-9:]
    return len(d) >= 6 and any(re.sub(r"\D", "", ph).endswith(d) for ph in re.split(r"\s*\|\s*", phones or "") if ph)    # numbers are joined with " | "; a number may contain spaces


def rank_rows(kw: str, rows: list[dict], min_conf: float = 0.0, in_address: bool = False, in_phone: bool = False) -> tuple[list[dict], list[dict]]:
    """(exact, partial): exact carries every word of kw in its name or brand; both sorted by confidence, duplicates within 100 m
    with the same folded name dropped."""
    def key(r):
        return -(r.get("confidence") or 0)
    exact, partial, seen = [], [], []
    for r in sorted(rows, key=key):
        if (r.get("confidence") or 0) < min_conf:
            continue
        nm = r.get("name") or ""
        sig = (fold(nm), r["lat"], r["lon"])
        if any(s[0] == sig[0] and _dist_m((s[1], s[2]), (sig[1], sig[2])) < 100 for s in seen):
            continue
        seen.append(sig)
        ok = (phone_matches(kw, r.get("phones") or "") if in_phone else
              address_matches(kw, r.get("street") or "") if in_address else (name_matches(kw, nm) or name_matches(kw, r.get("brand") or "")))
        (exact if ok else partial).append(r)
    return exact, partial


def _dist_m(a, b) -> float:
    return math.hypot((a[0] - b[0]) * 110574, (a[1] - b[1]) * 111320 * math.cos(math.radians((a[0] + b[0]) / 2)))


def label(i: int, r: dict) -> str:
    where = ", ".join(x for x in (r.get("street"), r.get("locality")) if x)
    return f"{i:02d} {r.get('name') or r.get('brand')}" + (f" · {where}" if where else "")


# ---------------------------------------------------------------- geocoding

def _get_json(url: str, timeout: int = 40):
    req = urllib.request.Request(url, headers={"User-Agent": "orbis-terrae/1.0 (photo geolocation research)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def geocode(q: str, country: str | None = None, get=_get_json) -> list[dict]:
    """Nominatim first, Photon when it returns nothing or fails: [{name, lat, lon, box|None}]."""
    out: list[dict] = []
    try:
        p = {"q": q, "format": "jsonv2", "limit": 5}
        if country:
            p["countrycodes"] = country.lower()
        for d in get("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(p)):
            bb = d.get("boundingbox")
            box = (float(bb[2]), float(bb[0]), float(bb[3]), float(bb[1])) if bb else None
            out.append({"name": d.get("display_name", ""), "lat": float(d["lat"]), "lon": float(d["lon"]), "box": box,
                        "category": d.get("category") or ""})
    except Exception as e:  # noqa: BLE001
        print(f"Nominatim failed: {e}", file=sys.stderr)
    if out:
        return out
    try:
        d = get("https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": q, "limit": 5}))
        for f in d.get("features", []):
            pr = f["properties"]
            ex = pr.get("extent")           # [west, north, east, south]
            box = (ex[0], ex[3], ex[2], ex[1]) if ex else None
            name = ", ".join(str(pr[k]) for k in ("name", "street", "city", "country") if pr.get(k))
            out.append({"name": name, "lat": f["geometry"]["coordinates"][1], "lon": f["geometry"]["coordinates"][0], "box": box})
    except Exception as e:  # noqa: BLE001
        print(f"Photon failed: {e}", file=sys.stderr)
    return out


# ---------------------------------------------------------------- CLI

def run_name_search(args, geocoder=None, fetch=None):
    geocoder, fetch = geocoder or geocode, fetch or fetch_overture      # looked up at call time so tests can replace them
    if args.bbox:
        box = parse_bbox(args.bbox)
    elif args.near:
        try:
            lat, lon = (float(x) for x in args.near.replace(" ", "").split(","))
        except ValueError:
            raise SystemExit("--near needs lat,lon") from None
        box = bbox_near(lat, lon, args.radius_km)
    elif args.place:
        g = geocoder(args.place, args.country)
        if not g:
            raise SystemExit(f"could not geocode --place '{args.place}' (Nominatim and Photon); pass --bbox or --near")
        top = next((x for x in g if x.get("category") in ("boundary", "place")), g[0])    # 'Foldal' alone gave a street in Trondheim (opus7 t03)
        box = pad_box(top["box"]) if top.get("box") else bbox_near(top["lat"], top["lon"], 15)
        print(f"--place '{args.place}' -> {top['name'][:80]} box {tuple(round(x, 3) for x in box)}")
    elif args.world:
        box = (-180.0, -90.0, 180.0, 90.0)
    else:
        raise SystemExit("give where to look: --place, --near, --bbox (or --world, which downloads gigabytes)")
    if not args.world and max(box[2] - box[0], box[3] - box[1]) > MAX_BOX_DEG:
        raise SystemExit(f"box wider than {MAX_BOX_DEG}° on a side: narrow it (--place a region, --near with --radius-km) or pass --world")
    hint = box_cost_hint(box)
    if hint:
        print("Note: " + hint, file=sys.stderr)
    if args.in_phone:
        rows, cost = fetch(box, args.keyword, args.release, False, True)
    else:
        rows, cost = fetch(box, args.keyword, args.release, args.in_address) if args.in_address else fetch(box, args.keyword, args.release)
    exact, partial = rank_rows(args.keyword, rows, args.min_confidence, args.in_address, args.in_phone)
    if getattr(args, "category", None):
        # homonyms: 36 'Da Vinci' over Greece (bars, gelaterias, schools); the sign said 'Italian restaurant' (opus7 tanda8 t03)
        cat = re.compile(args.category, re.I)
        keep = [r for r in exact if cat.search(r.get("category") or "")]
        print(f"--category '{args.category}': {len(keep)} of {len(exact)} kept (rows without a category are dropped too)")
        exact = keep
    return exact, partial, cost, box


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("keyword", nargs="?", help="business name as read in the photo")
    ap.add_argument("--place", help="town or region to look in, geocoded to a box (e.g. 'Ponta Grossa, Brazil')")
    ap.add_argument("--near", help="lat,lon centre of the box")
    ap.add_argument("--radius-km", type=float, default=25.0, help="half-size of the --near box")
    ap.add_argument("--bbox", help="west,south,east,north in degrees")
    ap.add_argument("--world", action="store_true", help="no box (downloads gigabytes)")
    ap.add_argument("--country", help="ISO alpha-2: restrict the geocoder to this country")
    ap.add_argument("--in-address", action="store_true",
                    help="match the keyword against the listings' street line (\"74 Lê Duẩn\") instead of their names: every city that has "
                         "a business at that address; the street exists in dozens of cities, so each hit is a candidate to rank (opus6 t06)")
    ap.add_argument("--in-phone", action="store_true",
                    help="the keyword is a phone number read in the photo: match the listings' numbers by their last 7 digits (a number is unique "
                         "where a name is not; read the digits carefully, a wrong digit finds nothing)")
    ap.add_argument("--address", help="geocode a street address instead of searching a business name")
    ap.add_argument("--release", help="Overture release (default: the newest in the bucket; env ORBIS_OVERTURE_RELEASE)")
    ap.add_argument("--min-confidence", type=float, default=0.0, help="drop Overture rows below this confidence (0–1)")
    ap.add_argument("--partial", action="store_true", help="also write results that carry only the most distinctive word")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--category", help="keep only places whose Overture category matches this regex (e.g. 'restaurant|eatery' when the sign "
                                       "says what the shop is); cuts homonyms before ringing each one")
    ap.add_argument("--out", type=Path, help="write {label: [lat, lon]} (WGS84)")
    args = ap.parse_args(_neg(sys.argv[1:] if argv is None else argv))

    pts: dict[str, list[float]] = {}
    truncated = False
    if args.address:
        g = geocode(args.address, args.country)
        if not g:
            print("not found: Nominatim and Photon returned nothing for that address. Drop the house number (street only), or add the town.")
        for i, r in enumerate(g[: args.limit], 1):
            pts[f"{i:02d} {r['name'][:70]}"] = [round(r["lat"], 6), round(r["lon"], 6)]
            print(f"  {i:02d} {r['lat']:.6f},{r['lon']:.6f}  {r['name'][:90]}")
        print("The geocoder places the street or the house number; a number missing from OSM falls back to the street: say which.")
    else:
        if not args.keyword:
            ap.error("give a business name, or --address")
        exact, partial, cost, box = run_name_search(args)
        print(f"Overture Places {cost['release']}: {len(exact)} " + (("with that phone" if args.in_phone else "at the address") if (args.in_address or args.in_phone) else "named") + f" '{args.keyword}', {len(partial)} with only "
              + ("the street" if args.in_address else "its digits" if args.in_phone else "its main word") + " "
              f"({cost['seconds']} s, {cost['mb']} MB, box {tuple(round(x, 2) for x in box)})")
        for i, r in enumerate(exact[: args.limit], 1):
            pts[label(i, r)] = [round(r["lat"], 6), round(r["lon"], 6)]
            print(f"  {label(i, r)}  {r['lat']:.6f},{r['lon']:.6f}  conf {r.get('confidence') or 0:.2f}  {r.get('category') or ''}")
        truncated = len(exact) > args.limit
        if truncated:
            # opus7 tanda9 t06: 63 bakeries named 'Forno Antico', 20 written; the message below said "All 20 places are candidates"
            print(f"WARNING: {len(exact)} places match but only the first {args.limit} are listed and written (--limit): "
                  f"raise --limit or narrow the box; the others are not candidates yet")
        if partial:
            print(f"Not {'at' if (args.in_address or args.in_phone) else 'named'} '{args.keyword}' in full (listed apart" + ("" if args.partial else "; --partial writes them") + "): "
                  + "; ".join(f"{r.get('name')} {r['lat']:.4f},{r['lon']:.4f}" for r in partial[:8]))
            if args.partial:
                for j, r in enumerate(partial[: args.limit], len(pts) + 1):
                    pts[label(j, r)] = [round(r["lat"], 6), round(r["lon"], 6)]
        if not pts:
            print("not found in Overture Places. Next: search the web for the exact name in quotes plus the country; company registers "
                  "(CNPJ, Companies House, 法人番号) give a street address, then listings.py --address \"<street, town>\".")
    if args.out:
        args.out.write_text(json.dumps(pts, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {args.out}")
    if len(pts) >= 2:
        print(f"\n{'All' if not truncated else 'These'} {len(pts)} places are candidates (same-name branches): "
              + (f"`board.py add --from {args.out} --level area`" if args.out else "add --out pois.json, then `board.py add --from pois.json --level area`")
              + "; then match.py rings around each.")


def _neg(argv: list[str]) -> list[str]:
    """argparse reads -24.5,150.0 as an option; a leading space makes it a value (poi.py does the same)."""
    return [" " + a if re.match(r"^-\d[\d.]*(,-?[\d.]+)+$", a) else a for a in argv]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
