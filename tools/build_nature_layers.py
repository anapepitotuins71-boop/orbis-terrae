#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow", "pyarrow", "requests", "tifffile", "imagecodecs"]
# ///
"""Build the measured nature layers read by plants.py and prior.py. Needs network and `build_geoprior.py`'s output.

  gbif    GBIF monthly occurrence snapshot (public S3, about 270 GB of Parquet; only 6 columns are read, by byte range) → counts per
          species and 0.5-degree cell of the genera in data/plants.json, and of all vascular plants. 15-20 min on 4 cores.
  plants  those counts → data/geoprior/plants_050.npz + data/plants_countries.json (seconds; re-run after editing plants.json
          unless a new genus was added, which needs `gbif` again)
  soil    ESA WorldCover Sentinel-2 RGB+NIR 2021 composite (public S3; smallest overview of every 1-degree tile, about 45 GB)
          → data/geoprior/soilcolor_025.npz: the colour of the bare ground in each 0.25-degree cell. 20 min.

  uv run tools/build_nature_layers.py gbif --snapshot 2026-12-01 --work /tmp/nature
  uv run tools/build_nature_layers.py plants --work /tmp/nature
  uv run tools/build_nature_layers.py soil --work /tmp/nature

Suitability of a plant in a cell = its share of the vascular-plant records there, shrunk towards the share within ~150 km, that
towards the share within ~600 km, and that towards the share in cells of the same Köppen class and realm. The share cancels how much botanists visited the place;
the shrinking fills places nobody visited. Then f / (f + f0), where 20 % of the plant (area × share) lives in cells
below f0: a stray garden record stays low and "common" saturates. The constants were chosen by information gain on a third of the
records held out of the fit.
"""
from __future__ import annotations

import argparse
import collections
import io
import json
import multiprocessing as mp
import pickle
import re
import sys
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import requests

SK = Path(__file__).resolve().parent.parent / "skills" / "orbis-terrae"
DATA = SK / "data"
sys.path.insert(0, str(SK / "scripts"))
GBIF = "https://gbif-open-data-us-east-1.s3.amazonaws.com/"
S2 = "https://esa-worldcover-s2.s3.eu-central-1.amazonaws.com/"
CAP, SIGMA, SIGMA_WIDE, K_ENV, K_WIDE, K_NEAR, Q_HALF = 400, 1.5, 6.0, 300, 60, 200, 0.2
_session: requests.Session | None = None


def fetch(url: str, a: int, b: int | str) -> requests.Response:
    """Byte range a-b (inclusive); a negative with b '' asks for the last bytes."""
    global _session
    _session = _session or requests.Session()
    for i in range(4):
        try:
            r = _session.get(url, headers={"Range": f"bytes={a if a >= 0 else ''}-{b if a >= 0 else -a}"}, timeout=90)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if i == 3:
                raise
            time.sleep(2 ** i)
    raise AssertionError


def s3_keys(base: str, prefix: str) -> list[str]:
    keys, tok = [], None
    while True:
        u = f"{base}?list-type=2&prefix={prefix}" + (f"&continuation-token={urllib.parse.quote(tok)}" if tok else "")
        t = requests.get(u, timeout=60).text
        keys += re.findall(r"<Key>([^<]*)<", t)
        m = re.search(r"<NextContinuationToken>([^<]*)", t)
        if not m:
            return keys
        tok = m[1]


def run_all(fn, jobs: list, workers: int) -> tuple[list, list]:
    out, bad, t0 = [], [], time.time()
    # spawn: pyarrow's threads don't survive a fork
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn")) as ex:
        fs = {ex.submit(fn, j): j for j in jobs}
        for n, f in enumerate(as_completed(fs), 1):
            try:
                out.append(f.result())
            except Exception as e:  # noqa: BLE001
                bad.append((fs[f], repr(e)[:120]))
            if n % 500 == 0:
                print(f"{n}/{len(jobs)} in {time.time() - t0:.0f} s, {len(bad)} failed", flush=True)
    return out, bad


# ---------------------------------------------------------------- GBIF counts

class RangeFile:
    """Read-only file over HTTP ranges, enough for pyarrow; the footer is fetched once."""
    closed = False

    def __init__(self, url: str):
        self.url, self.pos = url, 0
        r = fetch(url, -262144, "")
        self.n = int(r.headers["Content-Range"].split("/")[1])
        self.tail, self.t0 = r.content, self.n - len(r.content)

    def seek(self, o, w=0):
        self.pos = o if w == 0 else self.pos + o if w == 1 else self.n + o
        return self.pos

    def tell(self):
        return self.pos

    def read(self, k=-1):
        a, b = self.pos, self.n if k is None or k < 0 else min(self.n, self.pos + k)
        self.pos = b
        if a >= b:
            return b""
        if a >= self.t0:
            return self.tail[a - self.t0:b - self.t0]
        d = fetch(self.url, a, b - 1).content
        if len(d) != b - a:
            raise OSError("short read")
        return d

    readable = seekable = lambda self: True
    writable = lambda self: False
    flush = lambda self: None

    def close(self):
        self.closed = True


def catalog() -> list[dict]:
    return json.loads((DATA / "plants.json").read_text(encoding="utf-8"))["plants"]


def count_file(job: tuple[str, tuple[str, ...]]) -> tuple[dict, dict]:
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    key, genera = job
    pa.set_cpu_count(1)
    f = pq.ParquetFile(pa.PythonFile(RangeFile(GBIF + key), mode="r"), pre_buffer=True)
    tot, sp = collections.Counter(), collections.Counter()
    for g in range(f.metadata.num_row_groups):
        t = f.read_row_group(g, columns=["phylum", "genus", "species", "decimallatitude", "decimallongitude", "basisofrecord"], use_threads=False)
        m = pc.and_(pc.equal(t["phylum"], "Tracheophyta"), pc.is_valid(t["decimallatitude"]))
        # botanical gardens and fossils say nothing about the landscape
        t = t.filter(pc.and_(m, pc.invert(pc.is_in(t["basisofrecord"], pa.array(["LIVING_SPECIMEN", "FOSSIL_SPECIMEN"])))))
        if not len(t):
            continue
        la, lo = t["decimallatitude"].to_numpy(), t["decimallongitude"].to_numpy()
        c = np.clip(((90 - la) * 2).astype(int), 0, 359) * 720 + np.clip(((lo + 180) * 2).astype(int), 0, 719)
        ok = ~((la == 0) & (lo == 0))
        tot.update(dict(zip(*(x.tolist() for x in np.unique(c[ok], return_counts=True)))))
        k = pc.is_in(t["genus"], pa.array(genera)).to_numpy(zero_copy_only=False) & ok
        sub = t.filter(pa.array(k))
        sp.update(zip([a or b for a, b in zip(sub["species"].to_pylist(), sub["genus"].to_pylist())], c[k].tolist()))
    return dict(tot), dict(sp)


def cmd_gbif(a) -> None:
    genera = tuple(sorted({t.split()[0] for p in catalog() for t in p["taxa"]}))
    keys = [k for k in s3_keys(GBIF, f"occurrence/{a.snapshot}/occurrence.parquet/") if re.search(r"/\d{6}$", k)]
    parts, bad = run_all(count_file, [(k, genera) for k in keys], a.workers)
    tot, sp = collections.Counter(), collections.Counter()
    for t, s in parts:
        tot.update(t)
        sp.update(s)
    if len(bad) > len(keys) * 0.01:
        sys.exit(f"{len(bad)} of {len(keys)} files failed: {bad[:3]}")
    (a.work / "gbif.pkl").write_bytes(pickle.dumps({"snapshot": a.snapshot, "tot": tot, "sp": sp, "files": len(keys), "bad": bad}))
    print(f"{sum(tot.values()):,} vascular-plant records from {len(keys) - len(bad)}/{len(keys)} files")


# ---------------------------------------------------------------- plant ranges

def blur(a: np.ndarray, sigma_deg: float) -> np.ndarray:
    """Gaussian on the 0.5-degree world grid; longitude wraps, latitude doesn't."""
    s = sigma_deg * 2
    h = int(3 * s)
    k = np.exp(-0.5 * (np.arange(-h, h + 1) / s) ** 2)
    g = np.pad(a.reshape(360, 720), ((h, h), (0, 0)))
    g = sum(w * g[i:i + 360] for i, w in enumerate(k))
    return sum(w * np.roll(g, i - h, 1) for i, w in enumerate(k)).ravel()


def cmd_plants(a) -> None:
    import plants
    import prior
    d = pickle.loads((a.work / "gbif.pkl").read_bytes())
    gd = prior.load_geoprior()
    child = (gd.row.astype(int) // 2) * 720 + gd.col.astype(int) // 2
    order = np.lexsort((-gd.area_km2, child))
    cells, first = np.unique(child[order], return_index=True)
    main = order[first]                                     # the 0.25-degree cell with most land gives climate and realm
    realm = gd.realm_id[main].astype(int)
    env = realm * 64 + gd.kg_dom[main].astype(int)
    total = np.zeros(360 * 720)
    for c, n in d["tot"].items():
        total[c] = n
    scale = np.minimum(1, CAP / np.maximum(total, 1))       # a cell with a million records must not drown its neighbours
    land = np.bincount(np.searchsorted(cells, child), gd.area_km2)
    N, Nb, Nw = (total * scale)[cells], blur(total * scale, SIGMA)[cells], blur(total * scale, SIGMA_WIDE)[cells]
    bare = sum(gd.lc[k] for k in ("lc_bare_sand", "lc_bare_rock", "lc_snow"))
    bare = np.bincount(np.searchsorted(cells, child), gd.area_km2 * bare) / np.maximum(land, 1e-9)
    open_ground = np.where((gd.kg_dom[main] == gd.meta["kg_classes"].index("EF")) | (gd.lat[main] < -60), 0.0, np.maximum(1 - bare, 0.25))
    cat = catalog()
    wanted = collections.defaultdict(set)
    for i, p in enumerate(cat):
        for t in p["taxa"]:
            wanted[t].add(i)
    raw = np.zeros((len(cat), 360 * 720), np.float32)
    for (s, c), n in d["sp"].items():
        for i in wanted.get(s, set()) | wanted.get(s.split()[0], set()):
            raw[i, c] += n
    empty = [p["id"] for i, p in enumerate(cat) if raw[i].sum() < 30]
    if empty:
        sys.exit(f"Fewer than 30 records, check the GBIF names: {empty}")
    eN, rN = np.bincount(env, N, 1024), np.bincount(realm, N, 16)
    suit = np.zeros((len(cat), len(cells)), np.uint8)
    for i in range(len(cat)):
        full = raw[i] * scale
        n = full[cells]
        f_realm = np.bincount(realm, n, 16) / np.maximum(rN, 1)
        f_env = ((np.bincount(env, n, 1024) + 300 * f_realm[np.arange(1024) // 64]) / (eN + 300))[env]
        f_wide = (blur(full, SIGMA_WIDE)[cells] + K_ENV * f_env) / (Nw + K_ENV)
        f_near = (blur(full, SIGMA)[cells] + K_WIDE * f_wide) / (Nb + K_WIDE)
        f = (n + K_NEAR * f_near) / (N + K_NEAR)
        o = np.argsort(f)
        mass = np.cumsum((land * f)[o])
        s = f / (f + f[o][np.searchsorted(mass, Q_HALF * mass[-1])])
        s = s * open_ground                 # after the fit: a record in Antarctica is a bad coordinate, not a forest
        suit[i] = np.round(255 * s / s.max())
    logn = np.minimum(255, np.round(16 * np.log1p(raw[:, cells]))).astype(np.uint8)
    np.savez_compressed(DATA / "geoprior" / "plants_050.npz", ids=np.array([p["id"] for p in cat]), cell=cells.astype(np.int32),
                        suit=suit, logn=logn)
    # country table for board.py, which has no numpy
    plants._grid = None
    codes = gd.meta["countries"]
    w = np.bincount(gd.country_id, gd.area_km2, len(codes))
    table = {}
    for p in cat:
        s, eps, _ = plants.compat(gd, p["id"])
        world = float(gd.area_km2 @ s / gd.area_km2.sum())
        lr = np.bincount(gd.country_id, gd.area_km2 * s, len(codes)) / np.maximum(w, 1e-9) / world
        other = round(eps / world, 3)
        table[p["id"]] = {"lr": {codes[k]: round(float(lr[k]), 2) for k in range(1, len(codes)) if codes[k] and w[k] > 0 and lr[k] > other * 1.15},
                          "other": other}
    meta = {"schema": "plants-countries-v1", "source": f"GBIF.org occurrence snapshot {d['snapshot']}, https://registry.opendata.aws/gbif/",
            "records": int(sum(d["tot"].values())), "note": "Computed by tools/build_nature_layers.py. lr: how much more expected the plant is on a random piece of the country than on world land; other: every country not listed."}
    (DATA / "plants_countries.json").write_text(
        '{\n "_meta": ' + json.dumps(meta) + ',\n "plants": {\n' + ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, separators=(',', ':'))}" for k, v in table.items()) + "\n }\n}\n",
        encoding="utf-8")
    print(f"{len(cat)} plants, {len(cells)} cells, {(DATA / 'geoprior' / 'plants_050.npz').stat().st_size / 1e6:.1f} MB")


# ---------------------------------------------------------------- soil colour

def soil_tile(key: str) -> list[tuple]:
    import tifffile
    page = tifffile.TiffFile(io.BytesIO(fetch(S2 + key, 0, 65535).content)).pages[4]
    if page.shape != (750, 750, 4):
        raise ValueError(f"unexpected overview {page.shape}")
    a, n = page.dataoffsets[0], page.databytecounts[0]
    im = page.decode(fetch(S2 + key, a, a + n - 1).content, 0)[0][0][:750, :750].astype(np.float32)
    m = re.search(r"_([NS])(\d+)([EW])(\d+)_", key)
    la, lo = int(m[2]) * (1 if m[1] == "N" else -1), int(m[4]) * (1 if m[3] == "E" else -1)
    r, g, b, nir = np.moveaxis(im, -1, 0)
    ndvi = (nir - r) / np.maximum(nir + r, 1)
    land = (im.min(-1) > 0) & ~((g > nir) | (nir < 700)) & ~((g > 5000) & (ndvi < 0.1))     # not water, not snow
    e = np.linspace(0, 750, 5).astype(int)
    out = []
    for i in range(4):
        for j in range(4):
            s = np.s_[e[i]:e[i + 1], e[j]:e[j + 1]]
            L = land[s]
            if L.sum() < 30:
                continue
            v = ndvi[s][L]
            bare = v < 0.30
            # under closed vegetation take the least green 1 % (roads, clearings): the only ground there is
            sel = bare if bare.sum() >= 40 else v <= np.quantile(v, max(0.01, min(1, 40 / L.sum())))
            R, G, B = (x[s][L][sel] for x in (r, g, b))
            rg = R / G
            out.append((int((90 - (la + 1)) * 4) + i, (lo + 180) * 4 + j, int(L.sum()), float(bare.mean()), float(np.median(rg)),
                        float(np.quantile(rg, 0.9)), float(np.median(G / B)), float(np.median((R + G + B) / 3)),
                        float(np.median(v)), float(np.median(v[sel]))))
    return out


def cmd_soil(a) -> None:
    pkl = a.work / "soil.pkl"
    if not pkl.exists():
        keys = [k for k in s3_keys(S2, "rgbnir/2021/") if k.endswith(".tif") and not re.search(r"_N(6[6-9]|[78]\d)", k)]
        parts, bad = run_all(soil_tile, keys, a.workers)
        if len(bad) > len(keys) * 0.01:
            sys.exit(f"{len(bad)} of {len(keys)} tiles failed: {bad[:3]}")
        pkl.write_bytes(pickle.dumps([r for p in parts for r in p]))
    import prior
    gd = prior.load_geoprior()
    at = np.full((gd.n_rows, gd.n_cols), -1)
    at[gd.row, gd.col] = np.arange(len(gd.row))
    n = len(gd.row)
    # 0 = no data; ratios are stored as 1 + (x - 0.8) / 0.0075
    cols = {k: np.zeros(n, np.uint8) for k in ("rg", "rg_p90", "gb", "bright", "bare")}
    ratio = lambda x: int(np.clip(round((x - 0.8) / 0.0075), 0, 254)) + 1  # noqa: E731
    for row, col, _, bare, rg, rg90, gb, br, *_ in pickle.loads(pkl.read_bytes()):
        i = at[row, col % gd.n_cols]
        if i >= 0:
            cols["rg"][i], cols["rg_p90"][i], cols["gb"][i] = ratio(rg), ratio(rg90), ratio(gb)
            cols["bright"][i], cols["bare"][i] = int(np.clip(round(br / 20), 0, 254)) + 1, int(round(254 * bare)) + 1
    np.savez_compressed(DATA / "geoprior" / "soilcolor_025.npz", **cols)
    print(f"soil colour in {np.count_nonzero(cols['rg'])}/{n} cells")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["gbif", "plants", "soil"])
    ap.add_argument("--work", type=Path, required=True, help="directory for the intermediate counts")
    ap.add_argument("--snapshot", default="2026-12-01", help="GBIF snapshot date (first of a month)")
    ap.add_argument("--workers", type=int, default=10)
    a = ap.parse_args()
    a.work.mkdir(parents=True, exist_ok=True)
    {"gbif": cmd_gbif, "plants": cmd_plants, "soil": cmd_soil}[a.step](a)


if __name__ == "__main__":
    main()
