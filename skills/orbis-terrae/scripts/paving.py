#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "pillow-heif", "numpy", "torch", "transformers", "opencv-python-headless", "socksio", "pysocks", "requests", "playwright"]
# ///
"""Search by the ground: flatten the pavement in a photo, measure its tile, compare it with known designs and search it on the web.

  list                           known ground designs, covers and street-name plates, with the cities where they are laid
  flatten photo.jpg ...          straighten the ground to a view from above (reverse image search and comparison work better on it),
                                 and measure the repeat of the tile in cm
  rank photo.jpg --box ...       compare the pavement with reference views of each design (Street View, rendered on demand): DINOv2 similarity
  search photo.jpg --box ...     reverse image search of the pavement crop and its flattened version + keyword searches, in one command (revimg.py)
  where <id> [--out f.json]      places where a design is laid, as {name: [lat, lon]}: for board.py add --from and groundsky.py --candidates

The catalog is data/paving.json; patterns.py includes the same entries, so `board.py pattern <id> --file crop.jpg` records a design
as an observed clue (capped, never excludes). Places are where to start looking, not the only places that have the design.

Flattening needs the horizon row (where eye-level parallel lines meet; may lie above the frame, then negative) and the horizontal field
of view (EXIF focal length; phones about 65-70). --height is the camera height; sizes in cm scale with it, so 1.6 m assumed
for a hand-held phone gives about ±15%. --quad skips all that: four corners of something known to be a rectangle on the ground.

Examples:
  paving.py flatten photo.jpg --horizon 410 --fov 67 --box 0,900,1600,1200 --out ground.jpg
  paving.py flatten photo.jpg --quad 400,900,800,905,900,1100,310,1090 --size 60x40 --out ground.jpg
  paving.py rank photo.jpg --box 0,700,1600,1200 --out paving_rank.json --sheet paving_rank.jpg
  paving.py search photo.jpg --box 0,700,1600,1200 --horizon 410 --design floor-prague-mosaic --out-dir ground_search/
  paving.py where floor-berlin-pigbelly --out berlin.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _net import PROXY_HELP  # noqa: E402

LOW_SIMILARITY = 0.55     # plain asphalt reached 0.42 at best, pavements of the same design 0.61 and more (held-out Street View crops)
DATA = Path(__file__).parent.parent / "data" / "paving.json"


def catalog() -> list[dict]:
    return json.loads(DATA.read_text(encoding="utf-8"))["patterns"]


def get(pid: str) -> dict:
    for p in catalog():
        if p["id"] == pid:
            return p
    sys.exit(f"No ground design '{pid}'; `paving.py list` shows the ids")


def _box(s: str | None, size: tuple[int, int]) -> tuple[int, int, int, int]:
    if not s:
        return 0, 0, size[0], size[1]
    v = [int(float(x)) for x in s.split(",")]
    if len(v) != 4:
        sys.exit("--box needs x0,y0,x1,y1")
    x0, y0, x1, y1 = max(v[0], 0), max(v[1], 0), min(v[2], size[0]), min(v[3], size[1])
    if x1 - x0 < 16 or y1 - y0 < 16:
        sys.exit(f"--box {s} is empty or smaller than 16 px inside a {size[0]}x{size[1]} photo")
    return x0, y0, x1, y1


# ---------------------------------------------------------------- flattening

def ground_homography(width: int, height: int, horizon: float, fov: float, cam_h: float):
    """3×3 matrix from ground metres (X right, Z forward, 1) to photo pixels, for a camera without roll."""
    import numpy as np
    f = width / 2 / math.tan(math.radians(fov) / 2)
    p = math.atan((height / 2 - horizon) / f)          # downward pitch
    c, s = math.cos(p), math.sin(p)
    # camera axes: x right, y down, z forward; the ground lies cam_h below: (X, h, Z) in level axes → camera axes
    # y_c = h cos p - Z sin p ; z_c = h sin p + Z cos p
    return np.array([[f, width / 2 * c, width / 2 * cam_h * s],
                     [0, -f * s + height / 2 * c, f * cam_h * c + height / 2 * cam_h * s],
                     [0, c, cam_h * s]], dtype=float)


def flatten(im, horizon: float, fov: float, cam_h: float, box: tuple[int, int, int, int], px_cm: float = 1.0, max_px: int = 1400):
    """Top view of the ground inside `box`, `px_cm` pixels per cm. Rows whose ground is coarser than 1 px per 2 cm are left out:
    enlarging them adds no detail. Returns (PIL image, info)."""
    import cv2
    import numpy as np
    from PIL import Image
    H = ground_homography(im.width, im.height, horizon, fov, cam_h)
    Hi = np.linalg.inv(H)
    x0, y0, x1, y1 = box
    f = im.width / 2 / math.tan(math.radians(fov) / 2)
    top = max(y0, int(horizon + 0.02 * f) + 1)
    if top >= y1 - 8:
        raise ValueError("the box lies above or at the horizon: no ground in it")

    def ground(u, v):
        g = Hi @ np.array([u, v, 1.0])
        return g[0] / g[2], g[1] / g[2]
    # first row where one pixel covers less than 2 cm along the view
    while top < y1 - 8 and abs(ground(im.width / 2, top)[1] - ground(im.width / 2, top + 1)[1]) > 0.02:
        top += 1
    pts = [ground(u, v) for u, v in ((x0, top), (x1, top), (x1, y1), (x0, y1))]
    near, far = pts[2][1], pts[0][1]
    # keep the strip that the near edge covers, widened to at most the far edge
    xa, xb = (pts[3][0] + pts[0][0]) / 2, (pts[2][0] + pts[1][0]) / 2
    scale = min(100 * px_cm, max_px / max(xb - xa, far - near))   # px per metre
    w, h = max(16, int((xb - xa) * scale)), max(16, int((far - near) * scale))
    # output pixel → ground → photo
    A = np.array([[1 / scale, 0, xa], [0, -1 / scale, far], [0, 0, 1]])
    out = cv2.warpPerspective(np.asarray(im.convert("RGB")), H @ A, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    return Image.fromarray(out), {"px_per_cm": round(scale / 100, 3), "width_m": round(xb - xa, 2), "depth_m": round(far - near, 2),
                                  "nearest_m": round(near, 2), "camera_height_m": cam_h, "fov": fov, "horizon": horizon, "photo_rows": [top, y1]}


def flatten_quad(im, quad: list[float], size_cm: tuple[float, float] | None, max_px: int = 1200):
    """Top view from the four corners (clockwise from top left) of a rectangle on the ground."""
    import cv2
    import numpy as np
    from PIL import Image
    q = np.float32(quad).reshape(4, 2)
    if abs(cv2.contourArea(q)) < 64 or not cv2.isContourConvex(q):
        raise ValueError("--quad must be four corners of a convex shape, in order around it")
    side = [float(np.linalg.norm(q[i] - q[(i + 1) % 4])) for i in range(4)]
    w, h = size_cm or (max(side[0], side[2]), max(side[1], side[3]))
    s = max(side) / max(w, h)
    s = min(s, max_px / max(w, h))
    W, Hh = max(16, round(w * s)), max(16, round(h * s))
    M = cv2.getPerspectiveTransform(q, np.float32([[0, 0], [W, 0], [W, Hh], [0, Hh]]))
    out = cv2.warpPerspective(np.asarray(im.convert("RGB")), M, (W, Hh))
    return Image.fromarray(out), {"px_per_cm": round(s, 3) if size_cm else None}


def tile_period(im, px_per_cm: float | None, min_px: int = 8) -> dict | None:
    """Repeat of the pattern: the two strongest independent peaks of the autocorrelation of the edge image.
    None when nothing repeats clearly (irregular stones, a plain slab, blur)."""
    import cv2
    import numpy as np
    g = cv2.cvtColor(np.asarray(im.convert("RGB")), cv2.COLOR_RGB2GRAY).astype(np.float32)
    k = max(min(g.shape) // 512, 1)
    if k > 1:
        g = cv2.resize(g, (g.shape[1] // k, g.shape[0] // k), interpolation=cv2.INTER_AREA)
    if min(g.shape) < 4 * min_px:
        return None
    g -= cv2.GaussianBlur(g, (0, 0), max(min(g.shape) / 12, 3))      # light and shadow are not pattern
    g /= np.sqrt(cv2.GaussianBlur(g * g, (0, 0), max(min(g.shape) / 12, 3))) + 1e-3
    h, w = g.shape
    F = np.fft.rfft2(g, (2 * h, 2 * w))
    ac = np.fft.irfft2(np.abs(F) ** 2, (2 * h, 2 * w))
    ac = np.fft.fftshift(ac)
    yy, xx = np.mgrid[-h:h, -w:w]
    ac = ac / np.maximum((h - np.abs(yy)) * (w - np.abs(xx)), 1)      # unbiased: large shifts overlap less
    ac /= ac[h, w]
    mh, mw = h // 2, w // 2                                           # only shifts with half the image overlapping
    sub = cv2.GaussianBlur(ac[h - mh:h + mh + 1, w - mw:w + mw + 1].astype(np.float32), (0, 0), 1)
    peak = (sub == cv2.dilate(sub, np.ones((5, 5), np.uint8)))
    ys, xs = np.nonzero(peak)
    cand = [(float(sub[y, x]), int(x - mw), int(y - mh)) for y, x in zip(ys, xs)
            if math.hypot(x - mw, y - mh) >= min_px and (y - mh > 0 or (y == mh and x > mw))]
    if not cand:
        return None
    best = max(c[0] for c in cand)
    if best < 0.12:
        return None
    # the shortest shift that is nearly as strong as the best one is the tile, longer ones are its multiples
    strong = sorted((c for c in cand if c[0] >= 0.7 * best), key=lambda c: math.hypot(c[1], c[2]))
    a = strong[0]
    la = math.hypot(a[1], a[2])
    b = next((c for c in strong[1:] if abs(a[1] * c[2] - a[2] * c[1]) > 0.5 * la * math.hypot(c[1], c[2])), None)
    f = lambda c: {"px": round(k * math.hypot(c[1], c[2]), 1), "angle": round(math.degrees(math.atan2(-c[2], c[1])) % 180),
                   "strength": round(c[0], 2), **({"cm": round(k * math.hypot(c[1], c[2]) / px_per_cm, 1)} if px_per_cm else {})}
    return {"first": f(a), "second": f(b) if b else None}


# ---------------------------------------------------------------- commands

def _open(path: str):
    from _image import open_photo
    return open_photo(path, "photo")


def _flat(args, im):
    if args.quad:
        size = tuple(float(v) for v in args.size.lower().split("x")) if args.size else None
        return flatten_quad(im, [float(v) for v in args.quad.split(",")], size)
    if args.horizon is None:
        sys.exit("flatten needs --horizon <row> (with --fov, --height) or --quad")
    return flatten(im, args.horizon, args.fov, args.height, _box(args.box, im.size))


def cmd_flatten(args) -> None:
    im = _open(args.photo)
    try:
        out, info = _flat(args, im)
    except ValueError as e:
        sys.exit(str(e))
    out.save(args.out, quality=92)
    info["tile"] = tile_period(out, info.get("px_per_cm"))
    print(json.dumps(info, ensure_ascii=False))
    print(f"-> {args.out}")
    if info["tile"]:
        cm = info["tile"]["first"].get("cm")
        print((f"The pattern repeats every {cm:g} cm" if cm else "The pattern repeats") + " (first direction). Count it on the image before using it: "
              "a repeat can span two tiles, and with --height assumed the size carries that error (about ±15% for a hand-held phone).")
    else:
        print("No clear repeat: irregular stones, a plain surface, or the horizon row is off (straight joints should be parallel in the output).")


def _embed(ims, args):
    import match
    match._proxy_env(args.proxy)
    return match.Embedder("dino").embed(ims, multi=False)[:, 0]


def reference_views(proxy: str | None, cache: Path) -> list[dict]:
    """Every catalog ref rendered from Street View. A pano id that has disappeared falls back to the nearest official panorama."""
    import gsv
    from concurrent.futures import ThreadPoolExecutor
    jobs = [dict(r, id=p["id"], name=p["name"]) for p in catalog() for r in p["refs"]]

    def one(j):
        try:
            j["image"] = gsv.render(j["pano"], j["heading"], j["pitch"], j["fov"], 640, 480, proxy, cache, strict=True)
        except Exception:  # noqa: BLE001
            try:
                near = gsv.near(j["lat"], j["lon"], 25, proxy)
                j["image"] = gsv.render(near["id"], j["heading"], j["pitch"], j["fov"], 640, 480, proxy, cache, strict=True)
                j["replaced"] = near["id"]
            except Exception:  # noqa: BLE001
                j["image"] = None
        if j["image"] is not None:
            w, h = j["image"].size
            x0, y0, x1, y1 = j["box"]                 # only the pavement: walls and people would dominate the similarity
            j["image"] = j["image"].crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
        return j
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(one, jobs))


def squares(im) -> list:
    """Square pieces that cover a wide or tall crop: the model takes squares, and squeezing a long strip of pavement into one deforms the pattern."""
    w, h = im.size
    s = min(w, h)
    n = min(4, math.ceil(max(w, h) / s - 0.2)) or 1
    step = (max(w, h) - s) / (n - 1) if n > 1 else 0
    return [im.crop((int(i * step), 0, int(i * step) + s, s) if w >= h else (0, int(i * step), s, int(i * step) + s)) for i in range(n)]


def rank_designs(crop, refs: list[dict], embed) -> list[dict]:
    """Designs by the best similarity between any square piece of the crop and any square piece of their reference views."""
    q = embed(squares(crop))
    pieces = [(r, sq) for r in refs for sq in squares(r["image"])]
    best: dict[str, dict] = {}
    for (r, _), s in zip(pieces, (embed([sq for _, sq in pieces]) @ q.T).max(axis=1)):
        if r["id"] not in best or s > best[r["id"]]["score"]:
            best[r["id"]] = {"id": r["id"], "name": r["name"], "score": round(float(s), 4), "place": r["place"], "ref": r}
    return sorted(best.values(), key=lambda d: -d["score"])


def cmd_rank(args) -> None:
    im = _open(args.photo)
    crop = im.crop(_box(args.box, im.size))
    allrefs = reference_views(args.proxy, args.cache / "gsv")
    refs = [r for r in allrefs if r["image"] is not None]
    if not refs:
        sys.exit("No reference view could be rendered (Street View unreachable; try doctor.py --network). The comparison was not done.")
    if len(refs) < len(allrefs):
        print(f"{len(allrefs) - len(refs)} of {len(allrefs)} reference views could not be rendered: those designs are not all compared", file=sys.stderr)
    rows = rank_designs(crop, refs, lambda ims: _embed(ims, args))
    without = [p["id"] for p in catalog() if p["category"] == "floors" and not p["refs"]]
    for i, r in enumerate(rows, 1):
        print(f"{i:>2} {r['score']:.3f}  {r['id']:28} {r['name']}")
    print(f"Not compared (no reference view): {', '.join(without)}")
    if rows[0]["score"] < LOW_SIMILARITY:
        print(f"Best similarity {rows[0]['score']:.2f} is below {LOW_SIMILARITY}: probably none of these designs. Describe the tile and use `search`.")
    print("This orders designs by look; it is not a detection: something always ranks first, also when the pavement is none of these. Open the sheet, "
          "read `patterns.py show <id>` and its counterexamples, and only record a design you recognize: board.py pattern <id> --file <crop>.")
    if args.out:
        Path(args.out).write_text(json.dumps([{**{k: v for k, v in r.items() if k != "ref"}, "ref": {k: v for k, v in r["ref"].items() if k != "image"}}
                                              for r in rows], ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {args.out}")
    if args.sheet:
        from PIL import Image, ImageDraw, ImageOps
        from baidu_pano import _font
        cells = [("photo", crop)] + [(f"{i} {r['id']} {r['score']:.2f}", r["ref"]["image"]) for i, r in enumerate(rows[:8], 1)]
        S = Image.new("RGB", (3 * 480, math.ceil(len(cells) / 3) * 384), "black")
        d = ImageDraw.Draw(S)
        for i, (t, c) in enumerate(cells):
            x, y = i % 3 * 480, i // 3 * 384
            S.paste(ImageOps.contain(c.convert("RGB"), (476, 356)), (x, y + 24))
            d.text((x + 4, y + 3), t, fill="yellow", font=_font(16))
        S.save(args.sheet, quality=88)
        print(f"-> {args.sheet}")


def search_queries(design: str | None, words: list[str], city: str | None) -> list[str]:
    q = list(words)
    if design:
        q.append(get(design)["compare"])
    if city:
        q = [f"{x} {city}" for x in q] or [f"pavement tile pattern {city}"]
    return list(dict.fromkeys(q))


def cmd_search(args) -> None:
    im = _open(args.photo)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    crops = [out / "ground_crop.jpg"]
    im.crop(_box(args.box, im.size)).convert("RGB").save(crops[0], quality=92)
    if args.quad or args.horizon is not None:
        try:
            flat, _ = _flat(args, im)
            flat.save(out / "ground_flat.jpg", quality=92)
            crops.append(out / "ground_flat.jpg")
        except ValueError as e:
            print(f"not flattened: {e}", file=sys.stderr)
    script = Path(__file__).parent / "revimg.py"
    px = ["--proxy", args.proxy] if args.proxy else []
    codes = [subprocess.run([sys.executable, str(script), *map(str, crops), "--out-dir", str(out), "--engines", args.engines, *px]).returncode]
    qs = search_queries(args.design, args.query or [], args.city)
    if qs:
        cmd = [sys.executable, str(script), "--out-dir", str(out), "--text-engines", args.text_engines, *px]
        for q in qs:
            cmd += ["--query", q]
        codes.append(subprocess.run(cmd).returncode)
    else:
        print("No keyword search: give --design <id> or --query \"<shape, colour, material in the local language>\"")
    print(f"-> {out}/ : open every screenshot. A page that shows the same tile gives a city to put on the board, not a location.")
    if any(codes):
        sys.exit("At least one search failed (see above): not searched is not the same as nothing found")


def cmd_list(args) -> None:
    for p in catalog():
        print(f"{p['id']:30} {p['strength']:6} {', '.join(p['countries']):10} {'; '.join(x['name'] for x in p['places']) or '-'}"
              + ("  [ref views]" if p["refs"] else ""))


def cmd_where(args) -> None:
    p = get(args.id)
    pts = {x["name"]: [x["lat"], x["lon"]] for x in p["places"]}
    if not pts:
        sys.exit(f"{p['id']} has no listed places: it only points to {', '.join(p['countries'])}")
    print(json.dumps(pts, ensure_ascii=False, indent=1))
    print(f"Counterexamples: {p['counterexamples']}", file=sys.stderr)
    if args.out:
        Path(args.out).write_text(json.dumps(pts, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def geometry(p, required=False):
        p.add_argument("photo")
        p.add_argument("--box", help="x0,y0,x1,y1: the pavement in the photo (px)")
        p.add_argument("--horizon", type=float, help="row of the horizon (px; negative = above the frame)")
        p.add_argument("--fov", type=float, default=67, help="horizontal field of view in degrees (default 67)")
        p.add_argument("--height", type=float, default=1.6, help="camera height above the ground in m (default 1.6)")
        p.add_argument("--quad", help="x,y ×4, clockwise from the top left: corners of a rectangle on the ground")
        p.add_argument("--size", help="real size of that rectangle in cm, WxH")

    def net(p):
        p.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
        p.add_argument("--cache", type=Path, default=Path(".geo-cache"))
    sub.add_parser("list")
    f = sub.add_parser("flatten")
    geometry(f)
    f.add_argument("--out", required=True)
    r = sub.add_parser("rank")
    r.add_argument("photo")
    r.add_argument("--box", help="x0,y0,x1,y1: the pavement in the photo (px)")
    r.add_argument("--out")
    r.add_argument("--sheet")
    net(r)
    s = sub.add_parser("search")
    geometry(s)
    s.add_argument("--design", help="id from `list`: adds its comparison search")
    s.add_argument("--query", action="append", help="keyword search describing the tile (repeatable)")
    s.add_argument("--city", help="add this city to the keyword searches")
    s.add_argument("--engines", default="yandex")
    s.add_argument("--text-engines", default="bingintl")
    s.add_argument("--out-dir", required=True)
    net(s)
    w = sub.add_parser("where")
    w.add_argument("id")
    w.add_argument("--out")
    # a value that starts with a minus sign (--horizon -120) is a number, not an option: argparse accepts that by itself
    args = ap.parse_args()
    {"list": cmd_list, "flatten": cmd_flatten, "rank": cmd_rank, "search": cmd_search, "where": cmd_where}[args.cmd](args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
