#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyarrow", "numpy"]
# ///
"""Everything read on the signs of a photo, together -> the spots where those names, phones, web sites and streets coincide.

Searches Overture Maps places (about 99 million businesses with name, address, phone and web site; open data, no key), which has
many shops OpenStreetMap lacks. It reads only the part of the files that covers the country or box, straight from the public bucket,
and keeps it in a cache. OCR errors of one letter, missing accents, glued words and names split over several lines are tolerated;
words are weighed by how rare they are in the area, so "farmacia" or "bar" alone never decides.

  places.py --country es --ocr intake/ocr.json --out spots.json              # all the text OCR read
  places.py --country es --text "Bar Zoco" --text "Calle Mayor" --phone "976 12 34 56"
  places.py --bbox 41.5,-1.1,41.8,-0.7 --text "Panadería Hermanos Lahoz" --text "Ferretería Sanz"
  places.py --country fr --domain boulangerie-dupont.fr

Each spot: coordinates, what matched there, how strong it is. verdict "strong" = a phone or web site matched one place, or at least
two separate businesses/streets read in the photo are together there and nowhere else; "lead" = something to check among others.
A spot is where the business is registered, not the camera; chains, vans and advertising boards name places far from the photo:
confirm with street view. The list goes to `board.py add --from spots.json --level area`.
A business that isn't in the data is not evidence against a place.
Countries with tens of millions of places (us, in, br ...) take minutes the first time: pass --bbox when a region is known.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _net import PROXY_HELP, resolve_proxy  # noqa: E402

BUCKET = "overturemaps-us-west-2"
COLUMNS = ["names.primary", "phones.list.element", "websites.list.element", "addresses.list.element.freeform",
           "addresses.list.element.locality", "addresses.list.element.country", "bbox.xmin", "bbox.ymin", "basic_category"]
# scripts written without spaces: compared by pairs of characters
UNSPACED = r"\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
WORD_RX = re.compile(rf"[{UNSPACED}]+|[^\W_{UNSPACED}]+")
UNSPACED_RX = re.compile(rf"[{UNSPACED}]")
FUZZY_MIN = 5            # letters a word needs before one wrong letter is accepted
W_FUZZY, W_STREET, W_LOCALITY = 0.6, 0.7, 0.4
LOOKALIKE = [str.maketrans("abcehkmoptxy", "авсенкмортху"), str.maketrans("abehikmnoptxyz", "αβεηικμνορτχυζ")]
LOOKALIKE_ALL = {k for m in LOOKALIKE for k in m}
W_PREFIX = 2.0
MIN_COVER = 0.5          # share of a name's weight that must have been read


def fold(t: str) -> str:
    if t and t.isascii():
        return t.lower()
    t = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", t or "").casefold())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn" or UNSPACED_RX.match(ch))
    return unicodedata.normalize("NFC", t.replace("ı", "i").replace("ł", "l").replace("ø", "o").replace("đ", "d").replace("ς", "σ"))


def tokens(t: str) -> list[str]:
    out = []
    for w in WORD_RX.findall(re.sub(r"(?<=\w)['’`´.](?=\w)", "", fold(t))):
        if UNSPACED_RX.match(w):
            out += [w[i:i + 2] for i in range(len(w) - 1)] or [w]
        else:
            out.append(w)
    return out


def digits(t: str) -> str:
    return re.sub(r"\D", "", t or "")


def phone_tail(t: str) -> str:
    """The national number without its trunk 0 or country code: the last 9 digits, fewer for short numbers."""
    d = digits(t)
    return d.lstrip("0")[-9:]


def host(t: str) -> str:
    t = re.sub(r"^[a-z]+://", "", (t or "").strip().casefold())
    return re.sub(r"^www\d?\.", "", re.split(r"[/?#:]", t)[0].split("@")[-1])


def near_word(a: str, b: str) -> bool:
    """At most one letter wrong, missing or extra (two swapped letters count as one)."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])
    s, lng = (a, b) if len(a) < len(b) else (b, a)
    return s[i:] == lng[i + 1:]


# ------------------------------------------------------------------ data

def _s3(proxy: str | None):
    import pyarrow.fs as fs
    kw = {"proxy_options": resolve_proxy(proxy)} if resolve_proxy(proxy) else {}
    return fs.S3FileSystem(anonymous=True, region="us-west-2", connect_timeout=20, request_timeout=60, **kw)


def index(s3, cache: Path, release: str | None) -> dict:
    """Row groups of the newest release (or --release) with their country range and box; cached, it changes once a month."""
    import pyarrow.fs as fs
    import pyarrow.parquet as pq
    if not release:
        rel = [f.base_name for f in s3.get_file_info(fs.FileSelector(f"{BUCKET}/release")) if f.type == fs.FileType.Directory]
        release = max(rel)
    f = cache / f"index-{release}.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    files = [x.path for x in s3.get_file_info(fs.FileSelector(f"{BUCKET}/release/{release}/theme=places/type=place")) if x.path.endswith(".parquet")]

    def one(path):
        md = pq.ParquetFile(s3.open_input_file(path)).metadata
        cols = {md.row_group(0).column(c).path_in_schema: c for c in range(md.num_columns)}
        out = []
        for g in range(md.num_row_groups):
            rg = md.row_group(g)
            st = {k: rg.column(cols[k]).statistics for k in ("bbox.xmin", "bbox.ymin", "bbox.xmax", "bbox.ymax", "addresses.list.element.country")}
            cc = st["addresses.list.element.country"]
            out.append([g, rg.num_rows, st["bbox.ymin"].min, st["bbox.xmin"].min, st["bbox.ymax"].max, st["bbox.xmax"].max,
                        cc.min if cc and cc.has_min_max else None, cc.max if cc and cc.has_min_max else None])
        return path, out
    with ThreadPoolExecutor(8) as ex:
        d = {"release": release, "files": dict(ex.map(one, files))}
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d), encoding="utf-8")
    return d


def wanted(idx: dict, country: str | None, bbox) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for path, groups in idx["files"].items():
        for g, _n, s, w, n, e, c0, c1 in groups:
            if bbox and (n < bbox[0] or s > bbox[2] or e < bbox[1] or w > bbox[3]):
                continue
            if country and not (c0 is None or c0 <= country <= c1):
                continue
            out.setdefault(path, []).append(g)
    return out


def load(country: str | None, bbox, cache: Path, proxy: str | None = None, release: str | None = None):
    """(Table, release, cache file) with (name, phones, sites, street, locality, lat, lon, cat) of the country and/or box."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    s3 = _s3(proxy)
    idx = index(s3, cache, release)
    tag = "_".join([country or "xx", *([f"{v:.3f}" for v in bbox] if bbox else [])])
    f = cache / f"{idx['release']}-{tag}.parquet"
    if f.exists():
        return pq.read_table(f), idx["release"], f
    want = wanted(idx, country, bbox)
    if country:                       # the country range of a block is wide: read that one small column before the rest
        def has(job):
            p, gs = job
            pf = pq.ParquetFile(s3.open_input_file(p), pre_buffer=True)
            t = pf.read_row_groups(gs, columns=["addresses.list.element.country"], use_threads=False)
            sizes = [pf.metadata.row_group(g).num_rows for g in gs]
            flat, at, keep = t["addresses"].combine_chunks(), 0, []
            for g, k in zip(gs, sizes):
                part = pc.struct_field(pc.list_flatten(flat.slice(at, k)), "country")
                if pc.any(pc.equal(part, country)).as_py():
                    keep.append(g)
                at += k
            return p, keep
        with ThreadPoolExecutor(12) as ex:
            found = list(ex.map(has, [(p, gs[i:i + 32]) for p, gs in want.items() for i in range(0, len(gs), 32)]))
        want = {}
        for p, gs in found:
            if gs:
                want.setdefault(p, []).extend(gs)
    jobs = [(p, gs[i:i + 8]) for p, gs in want.items() for i in range(0, len(gs), 8)]
    rows = sum(n for p, gs in idx["files"].items() for g, n, *_ in gs if g in set(want.get(p, [])))
    print(f"Overture places {idx['release']}: reading {rows:,} places ({sum(map(len, want.values()))} blocks), kept in {f}", file=sys.stderr)

    def one(job):
        p, gs = job
        t = pq.ParquetFile(s3.open_input_file(p), pre_buffer=True).read_row_groups(gs, columns=COLUMNS, use_threads=False)
        t = t.combine_chunks()
        name = pc.struct_field(t["names"], "primary")
        bb = t["bbox"]
        first = pc.list_element(pc.if_else(pc.greater(pc.fill_null(pc.list_value_length(t["addresses"]), 0), 0), t["addresses"],
                                           pa.scalar([{"freeform": None, "locality": None, "country": None}], t["addresses"].type)), 0)

        def text(col):
            return pc.binary_join(pc.fill_null(col, pa.scalar([], col.type)), " ")
        out = pa.table({"name": name, "phones": text(t["phones"]), "sites": text(t["websites"]),
                        "street": pc.struct_field(first, "freeform"), "locality": pc.struct_field(first, "locality"),
                        "country": pc.struct_field(first, "country"), "cat": t["basic_category"],
                        "lat": pc.struct_field(bb, "ymin"), "lon": pc.struct_field(bb, "xmin")})
        keep = pc.is_valid(out["name"])
        if country:
            keep = pc.and_(keep, pc.fill_null(pc.equal(out["country"], country), False))
        if bbox:
            for col, lo, hi in (("lat", bbox[0], bbox[2]), ("lon", bbox[1], bbox[3])):
                keep = pc.and_(keep, pc.and_(pc.greater_equal(out[col], lo), pc.less_equal(out[col], hi)))
        return out.filter(keep)
    with ThreadPoolExecutor(12) as ex:
        parts = list(ex.map(one, jobs))
    if not parts:
        sys.exit("No places in that country/box: check the ISO code (es, fr, us ...) and the box order (south,west,north,east)")
    t = pa.concat_tables(parts).combine_chunks()
    cache.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.part")
    pq.write_table(t, tmp, compression="zstd")
    tmp.replace(f)
    return t, idx["release"], f


# ------------------------------------------------------------------ matching

class Bag:
    """Words of one column as (row, word id) pairs, with how many rows have each word. Splitting millions of names takes a minute,
    so `cached` keeps the result beside the downloaded places."""

    def __init__(self, vocab: dict[str, int], rows, ids, n: int):
        import numpy as np
        self.vocab, self.rows, self.ids, self.n = vocab, rows, ids, n
        self.df = np.bincount(ids, minlength=len(vocab)) if vocab else np.zeros(0, "int64")

    @classmethod
    def build(cls, column) -> "Bag":
        import array
        import numpy as np
        vocab: dict[str, int] = {}
        rows, ids = array.array("i"), array.array("i")
        for r, v in enumerate(column.to_pylist()):
            if v:
                for w in set(tokens(v)):
                    rows.append(r)
                    ids.append(vocab.setdefault(w, len(vocab)))
        return cls(vocab, np.array(rows, "int32"), np.array(ids, "int32"), len(column))

    @classmethod
    def cached(cls, column, base: Path | None) -> "Bag":
        import numpy as np
        if base is None:
            return cls.build(column)
        fv, fa = base.with_name(base.name + ".words.txt"), base.with_name(base.name + ".words.npy")   # the release has dots: no with_suffix
        if fv.exists() and fa.exists() and min(fv.stat().st_size, fa.stat().st_size):
            pairs = np.load(fa)
            words = fv.read_text(encoding="utf-8").split("\n")
            return cls({w: i for i, w in enumerate(words)}, pairs[0], pairs[1], len(column))
        bag = cls.build(column)
        if bag.vocab:
            for dst, write in ((fv, lambda f: f.write("\n".join(bag.vocab).encode("utf-8"))), (fa, lambda f: np.save(f, np.stack([bag.rows, bag.ids])))):
                tmp = dst.with_name(f"{dst.name}.{os.getpid()}.part")
                with open(tmp, "wb") as f:
                    write(f)
                tmp.replace(dst)
        return bag

    def idf(self):
        import numpy as np
        return np.log10((self.n + 1) / np.maximum(self.df, 1))

    def variants(self, w: str) -> list[str]:
        """A word whose letters all look the same in Greek or Cyrillic capitals is read as Latin by any OCR: try those too."""
        return [v for m in LOOKALIKE for v in [w.translate(m)] if v in self.vocab] if len(w) >= 4 and all(ord(c) in LOOKALIKE_ALL for c in w) else []

    def match(self, words: list[str]) -> dict[int, tuple[int, float]]:
        """word id → (index of the word read, quality 0–1). Exact first; one wrong letter only for long words; two or three
        words the OCR glued together count as found when the glued form starts and ends on known words."""
        out: dict[int, tuple[int, float]] = {}
        by_len: dict[int, list[str]] = {}
        for i, w in enumerate(words):
            if w in self.vocab:
                out[self.vocab[w]] = (i, 1.0)
            for v in self.variants(w):
                out.setdefault(self.vocab[v], (i, 1.0))
        fuzzy = [(i, w) for i, w in enumerate(words) if len(w) >= FUZZY_MIN and not w.isdigit() and not UNSPACED_RX.match(w)]
        if fuzzy:
            for w in self.vocab:
                by_len.setdefault(len(w), []).append(w)
        for i, w in fuzzy:
            for L in (len(w) - 1, len(w), len(w) + 1):
                for v in by_len.get(L, []):
                    # one shared end is certain with a single error: cheap test before the real one
                    if len(v) >= FUZZY_MIN and self.vocab[v] not in out and (v[:2] == w[:2] or v[-2:] == w[-2:]) and near_word(w, v):
                        out[self.vocab[v]] = (i, W_FUZZY)
            for a in range(3, len(w) - 2):               # "FARMACIALOPEZ"
                l, r = w[:a], w[a:]
                if len(w) >= 8 and l in self.vocab and r in self.vocab and self.df[self.vocab[l]] >= 3 and self.df[self.vocab[r]] >= 3:
                    for part in (l, r):
                        out.setdefault(self.vocab[part], (i, W_FUZZY))
        return out


def calling_code(phones) -> str:
    """The country code most numbers of the table start with ("+34…" → "34")."""
    import pyarrow.compute as pc
    codes = {k for k in json.loads((Path(__file__).resolve().parent.parent / "data" / "calling_codes.json").read_text(encoding="utf-8")) if k.isdigit()}
    n = pc.sum(pc.starts_with(phones, "+")).as_py() or 0
    best = ""
    for v in phones.filter(pc.starts_with(phones, "+")).slice(0, 50).to_pylist():
        for k in (1, 2, 3):
            c = v[1:1 + k]
            if c in codes and len(c) > len(best) and (pc.sum(pc.starts_with(phones, "+" + c)).as_py() or 0) >= 0.7 * n:
                best = c
    return best


def phone_area(table, phone: str) -> dict | None:
    """Where the other numbers with the same first digits are: a landline prefix sits in one town or province even when the business
    itself is not in the data. The longest prefix whose places are together counts; mobile numbers are spread out and give None."""
    import numpy as np
    import pyarrow.compute as pc
    col = pc.fill_null(table["phones"], "")
    cc = calling_code(col)
    if not cc:
        return None
    d = digits(phone)
    if phone.strip().startswith(("+", "00")):
        d = d.lstrip("0")
        if not d.startswith(cc):
            return None
        d = d[len(cc):]
    nat = d.lstrip("0")
    if len(nat) < 7:
        return None                       # a local number without its area code
    lat, lon = (table[c].to_numpy(zero_copy_only=False) for c in ("lat", "lon"))
    for k in range(min(6, len(nat) - 3), 0, -1):
        hit = pc.or_(pc.starts_with(col, f"+{cc}{nat[:k]}"), pc.starts_with(col, f"+{cc}0{nat[:k]}")).to_numpy(zero_copy_only=False)
        rows = np.flatnonzero(hit)
        if len(rows) < 15:
            continue
        la, lo = float(np.median(lat[rows])), float(np.median(lon[rows]))
        km = np.hypot((lat[rows] - la) * 110.574, (lon[rows] - lo) * 111.32 * math.cos(math.radians(la)))
        r = float(np.quantile(km, 0.7))
        if r <= 60:
            return {"phone": phone, "prefix": nat[:k], "wgs": [round(la, 4), round(lo, 4)], "km": round(max(r, 1.0), 1), "places": len(rows)}
    return None


def solve(table, texts: list[str], phones: list[str], domains: list[str], radius: float = 250.0, top: int = 15,
          base: Path | None = None, areas: list[dict] = ()) -> list[dict]:
    """Spots ranked by the weight of the distinct things read that are registered within `radius` metres of each other."""
    import numpy as np
    import pyarrow.compute as pc
    n = len(table)
    lat, lon = (np.array(table[c].to_numpy(zero_copy_only=False), "float64") for c in ("lat", "lon"))
    words = list(dict.fromkeys(w for t in texts for w in tokens(t) if len(w) >= 2 and not w.isdigit()))
    # per row: list of (evidence key, weight, label). An evidence key counts once per spot, however many rows carry it
    ev: dict[int, dict] = {}

    def put(row, key, weight, label):
        cur = ev.setdefault(int(row), {}).get(key)
        if cur is None or weight > cur[0]:
            ev[int(row)][key] = (weight, label)

    names = table["name"]
    for col, factor, kind in (("name", 1.0, "name"), ("street", W_STREET, "street")):
        if not words:
            break
        bag = Bag.cached(table[col], base.with_name(f"{base.name}-{col}") if base else None)
        if not len(bag.df):
            continue
        idf, hit = bag.idf(), bag.match(words)
        q = np.zeros(len(bag.df))
        src = np.full(len(bag.df), -1)
        for vid, (i, quality) in hit.items():
            q[vid], src[vid] = quality, i
        got = np.bincount(bag.rows, weights=idf[bag.ids] * q[bag.ids], minlength=n)
        tot = np.bincount(bag.rows, weights=idf[bag.ids], minlength=n)
        cover = np.divide(got, tot, out=np.zeros(n), where=tot > 0)
        score = got * cover * factor
        good = np.flatnonzero((cover >= MIN_COVER) & (got >= 1.5))
        if len(good) > 4000:
            good = good[np.argsort(-score[good])[:4000]]
        good_set = np.zeros(n, bool)
        good_set[good] = True
        sel = good_set[bag.rows] & (src[bag.ids] >= 0)
        for r, vid in zip(bag.rows[sel], bag.ids[sel]):
            put(r, ("word", int(src[vid])), float(idf[vid] * q[vid] * cover[r] * factor), kind)
    for ph in phones:
        tail = phone_tail(ph)
        if len(tail) < 6:
            continue
        plain = pc.replace_substring_regex(pc.fill_null(table["phones"], ""), r"[^\d ]", "")
        rows = [r for r in np.flatnonzero(pc.match_substring(plain, tail).to_numpy(zero_copy_only=False))
                if any(x.endswith(tail) for x in plain[int(r)].as_py().split(" "))]
        for r in rows[:500]:
            put(r, ("phone", tail), math.log10((n + 1) / len(rows)) + 2, "phone")
    for dm in domains:
        h = host(dm)
        if not h:
            continue
        rows = [r for r in np.flatnonzero(pc.match_substring(pc.fill_null(table["sites"], ""), h, ignore_case=True).to_numpy(zero_copy_only=False))
                if any(host(x) == h or host(x).endswith("." + h) for x in table["sites"][int(r)].as_py().split(" "))]
        for r in rows[:500]:
            put(r, ("site", h), math.log10((n + 1) / len(rows)) + 1, "site")
    if not ev:
        return []
    # a town named on a sign, or the area a landline prefix belongs to: support for spots found by name, never spots of their own
    read = set(words)
    towns = {}
    for v in pc.value_counts(table["locality"]).to_pylist() if words else []:
        t = v["values"]
        if t and v["counts"] >= 5 and set(tokens(t)) <= read and len(fold(t)) >= 4:
            towns[t] = W_LOCALITY * math.log10((n + 1) / v["counts"])
    for r in ev:
        t = table["locality"][r].as_py()
        if t in towns:
            put(r, ("town", t), towns[t], "town")
        for a in areas:
            if math.hypot((lat[r] - a["wgs"][0]) * 110.574, (lon[r] - a["wgs"][1]) * 111.32 * math.cos(math.radians(lat[r]))) <= 1.5 * a["km"]:
                put(r, ("prefix", a["prefix"]), W_PREFIX, "phone prefix")
    rows = np.array(sorted(ev))
    # neighbours through a grid of `radius` cells
    ky = 110574.0
    cell: dict = {}
    step = radius / ky
    for r in rows:
        cell.setdefault((int(lat[r] // step), int(lon[r] * max(0.05, math.cos(math.radians(lat[r]))) // step)), []).append(r)

    def dist(a, b):
        return math.hypot((lat[a] - lat[b]) * ky, (lon[a] - lon[b]) * 111320 * math.cos(math.radians(lat[a])))

    spots = []
    for r in rows:
        cy, cx = int(lat[r] // step), int(lon[r] * max(0.05, math.cos(math.radians(lat[r]))) // step)
        best: dict = {}
        for gy in range(cy - 1, cy + 2):
            for gx in range(cx - 1, cx + 2):
                for o in cell.get((gy, gx), []):
                    if dist(r, o) <= radius:
                        for key, (w, label) in ev[int(o)].items():
                            if key not in best or w > best[key][0]:
                                best[key] = (w, label, int(o))
        own = sum(w for w, _ in ev[int(r)].values())
        spots.append((sum(w for w, _, _ in best.values()) + 0.01 * own, int(r), best))
    spots.sort(key=lambda s: -s[0])
    out, taken = [], []
    for total, r, best in spots:
        if any(dist(r, t) <= 2 * radius for t in taken):
            continue
        taken.append(r)
        by_row: dict = {}
        for key, (w, label, o) in best.items():
            by_row.setdefault(o, []).append((key, w, label))
        what = []
        for o, evs in sorted(by_row.items(), key=lambda kv: -sum(w for _, w, _ in kv[1])):
            kinds = sorted({lb for _, _, lb in evs})
            what.append({"name": names[o].as_py(), "street": table["street"][o].as_py(), "locality": table["locality"][o].as_py(),
                         "by": kinds, "read": [words[k[1]] if k[0] == "word" else k[1] for k, _, _ in evs],
                         "score": round(sum(w for _, w, _ in evs), 2), "wgs": [round(float(lat[o]), 6), round(float(lon[o]), 6)]})
        out.append({"score": round(total, 2), "wgs": what[0]["wgs"], "matches": what})
        if len(out) >= top:
            break
    return out


def verdicts(spots: list[dict]) -> list[dict]:
    """strong: nothing else comes close, and it rests on a phone/web site or on two separate things read. The rest are leads."""
    def exact(s):
        return any({"phone", "site"} & set(m["by"]) for m in s["matches"])
    for i, s in enumerate(spots):
        rival = spots[0]["score"] if i else (spots[1]["score"] if len(spots) > 1 else 0.0)
        solid = [m for m in s["matches"] if m["score"] >= 2.5]
        only = exact(s) and sum(map(exact, spots)) == 1
        s["verdict"] = "strong" if only or (i == 0 and s["score"] >= 1.4 * rival and len(solid) >= 2) else "lead"
    return spots


def from_ocr(path: Path) -> tuple[list[str], list[str], list[str]]:
    import _textclues as txc
    d = json.loads(path.read_text(encoding="utf-8"))
    items = d.get("items") or d.get("ocr") or []
    items = [i for i in items if i.get("conf", 0) >= 0.6 and sum(c.isalnum() for c in i.get("text", "")) >= 3]
    # the street-view watermark ("© 2026 Google") is not a sign
    items = [i for i in items if re.sub(r"[^a-z]", "", i["text"].lower()) != "google"]
    clues = txc.from_ocr(items)
    return ([i["text"] for i in items], [c["value"] for c in clues if c["kind"] in ("phone-local", "calling-code")],
            [c["value"] for c in clues if c["kind"] == "domain"])


def _neg(argv: list[str]) -> list[str]:
    return [" " + a if re.match(r"^-\d[\d.]*(,-?[\d.]+)+$", a) else a for a in argv]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--country", help="ISO 3166-1 alpha-2 (es, fr, us ...)")
    ap.add_argument("--bbox", help="south,west,north,east: only this box (faster)")
    ap.add_argument("--ocr", type=Path, help="ocr.json or intake.json: use every line read with confidence >= 0.6")
    ap.add_argument("--text", action="append", default=[], help="a name, street or word read in the photo (repeatable)")
    ap.add_argument("--phone", action="append", default=[], help="a phone number read in the photo, national or international")
    ap.add_argument("--domain", action="append", default=[], help="a web or e-mail domain read in the photo")
    ap.add_argument("--radius", type=float, default=250, help="metres within which things read in one photo must be")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--out", type=Path, help="write {label: [lat, lon]} for board.py add --from")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--release", help="Overture release (default: newest)")
    ap.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
    ap.add_argument("--cache", type=Path, default=Path(".geo-cache/overture"))
    args = ap.parse_args(_neg(sys.argv[1:]))
    bbox = None
    if args.bbox:
        try:
            bbox = [float(v) for v in args.bbox.split(",")]
        except ValueError:
            bbox = []
        if len(bbox) != 4 or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            ap.error("--bbox takes south,west,north,east in degrees")
    if not (args.country or bbox):
        ap.error("pass --country or --bbox: the names are only rare or common relative to an area")
    texts, phones, domains = list(args.text), list(args.phone), list(args.domain)
    if args.ocr:
        t, p, d = from_ocr(args.ocr)
        texts, phones, domains = texts + t, phones + p, domains + d
    if not (texts or phones or domains):
        sys.exit("Nothing to search: pass --ocr, --text, --phone or --domain")
    table, release, kept = load(args.country.upper() if args.country else None, bbox, args.cache, args.proxy, args.release)
    areas = [a for a in (phone_area(table, p) for p in dict.fromkeys(phones)) if a]
    spots = verdicts(solve(table, texts, phones, domains, args.radius, args.top, kept.with_suffix(""), areas))
    if args.json:
        print(json.dumps({"release": release, "places": len(table), "texts": texts, "phones": phones, "domains": domains, "phone_areas": areas, "spots": spots},
                         ensure_ascii=False, indent=1))
    else:
        print(f"{len(table):,} places (Overture {release}); searched {len(texts)} texts, {len(phones)} phones, {len(domains)} domains")
        for a in areas:
            print(f"Phone {a['phone']}: numbers starting {a['prefix']} are around {a['wgs'][0]},{a['wgs'][1]} (70% within {a['km']} km, {a['places']} places)")
        for i, s in enumerate(spots, 1):
            print(f"{i:>2}. [{s['verdict']}] {s['score']:.1f}  {s['wgs'][0]},{s['wgs'][1]}")
            for m in s["matches"][:4]:
                print(f"      {m['name']} · {m['street'] or '?'}, {m['locality'] or '?'}  ({'+'.join(m['by'])}: {', '.join(m['read'][:6])})")
        print("Leads, not proof: confirm the spot with street view. A business missing from the data says nothing against a place."
              if spots else "No match. The data lacks many businesses, so this says nothing against any place.")
    if args.out:
        args.out.write_text(json.dumps({f"{i} {s['matches'][0]['name']} ({s['matches'][0]['locality'] or '?'})": s["wgs"]
                                        for i, s in enumerate(spots, 1)}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {args.out}", file=sys.stderr if args.json else sys.stdout)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
