#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["geoclip==1.3.0", "torch>=2.4,<2.9", "transformers<6", "pillow", "pillow-heif", "numpy"]
# ///
"""AI guess of where a photo was taken: GeoCLIP, an open model that runs on this machine. No key; the photo is not sent anywhere.

It compares the photo with 100,000 places of the world and gives the most alike ones, grouped here into zones and countries. Use it when nothing can
be read in the photo and reverse search found nothing: it says which countries to test first. It is a guess from the general look (vegetation,
light, buildings) and it always gives an answer: put its countries on the board as candidates, never as evidence for one, and never report its
coordinates as the place.

Measured on 30 street views of ordinary spots in 30 towns (informes/motores-busqueda.md): right country first in 23, among the first three in
all 30; the zone within 200 km in 10, within 25 km in 1. So: test the first three countries, and don't trust the point.

The photo is read whole and in two crops, and the readings are averaged. When their first places are over 1000 km apart the output says so: the
first country was then right in 5 of 9, against 18 of 21 when they agree. The first use downloads about 1.7 GB from huggingface.co (plus
PyTorch, if match.py has not brought it yet); later runs take about a minute on a 4-core CPU.

Examples:
  aigeo.py photo.jpg --out aigeo.json
  aigeo.py photo.jpg --bbox 36,-10,44,4        # only places inside this box (south,west,north,east): the country is already known
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).parent))
from _net import PROXY_HELP  # noqa: E402

GROUP_KM = 150            # places closer than this to a stronger one count in its zone
POOL = 400                # places kept for grouping; the rest carry almost nothing
FAR_KM = 1000
NO_FAVOURITE = 0.2


def distance_km(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(min(1.0, h)))


def zones(places: list[tuple[float, float, float]], group_km: float = GROUP_KM) -> list[dict]:
    """[(lat, lon, share)] → zones around the strongest places, with the share of everything within `group_km`."""
    left, out = sorted(places, key=lambda p: -p[2]), []
    while left:
        head = left[0]
        near = [p for p in left if distance_km(head[:2], p[:2]) <= group_km]
        left = [p for p in left if distance_km(head[:2], p[:2]) > group_km]
        out.append({"lat": round(head[0], 3), "lon": round(head[1], 3), "share": sum(p[2] for p in near), "places": len(near)})
    return sorted(out, key=lambda z: -z["share"])


class Countries:
    """Country of a point, from the world grid that prior.py uses (cells of 0.25 degrees)."""

    def __init__(self):
        import prior
        self.gd = prior.load_geoprior()

    def at(self, lat: float, lon: float) -> str | None:
        import numpy as np
        d = (self.gd.lat - lat) ** 2 + (((self.gd.lon - lon + 180) % 360 - 180) * math.cos(math.radians(lat))) ** 2
        i = int(np.argmin(d))
        return self.gd.meta["countries"][int(self.gd.country_id[i])] if d[i] < 1 else None


def crops(im):
    """The whole photo squeezed to a square is what the model sees; a crop on each side shows it the detail."""
    w, h = im.size
    if w >= h:
        return [im, im.crop((0, 0, min(w, h), h)), im.crop((w - min(w, h), 0, w, h))]
    return [im, im.crop((0, 0, w, w)), im.crop((0, h - w, w, h))]


def predict(images: list, bbox=None, proxy: str | None = None) -> list:
    """Share of each of the model's places, one row per image: (places [n, 2], shares [images, n])."""
    from _net import model_proxy_env
    model_proxy_env(proxy)
    from _device import torch_device
    import torch
    from geoclip import GeoCLIP
    device = torch_device(torch)
    model = GeoCLIP().to(device).eval()
    places = model.gps_gallery
    if bbox:
        s, w, n, e = bbox
        places = places[(places[:, 0] >= s) & (places[:, 0] <= n) & (places[:, 1] >= w) & (places[:, 1] <= e)]
        if not len(places):
            sys.exit("--bbox has none of the model's places inside. Widen it.")
    with torch.no_grad():
        x = torch.cat([model.image_encoder.preprocess_image(im) for im in images]).to(device)
        shares = model(x, places.to(device)).softmax(dim=-1).cpu().numpy()
    return places.cpu().numpy(), shares


def summarise(places, shares, country_of) -> dict:
    import numpy as np
    mean = shares.mean(axis=0)
    top = np.argsort(-mean)[:POOL]
    rows = zones([(float(places[i, 0]), float(places[i, 1]), float(mean[i])) for i in top])
    countries: dict[str, float] = {}
    for i in top:
        cc = country_of(float(places[i, 0]), float(places[i, 1])) or "?"
        countries[cc] = countries.get(cc, 0.0) + float(mean[i])
    for z in rows:
        z["country"], z["share"] = country_of(z["lat"], z["lon"]), round(z["share"], 4)
    firsts = [tuple(float(v) for v in places[int(r.argmax())]) for r in shares]
    spread = max((distance_km(a, b) for a in firsts for b in firsts), default=0.0)
    return {"zones": rows, "countries": [[k, round(v, 4)] for k, v in sorted(countries.items(), key=lambda kv: -kv[1])],
            "readings_apart_km": round(spread), "agree": spread <= FAR_KM}


def _bbox(s: str):
    try:
        a, b, c, d = (float(v) for v in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s.strip()!r}: expected south,west,north,east") from None
    if not (-90 <= a < c <= 90 and -180 <= b < d <= 180):
        raise argparse.ArgumentTypeError(f"{s.strip()!r}: expected south,west,north,east, lower values first")
    return a, b, c, d


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", type=Path)
    ap.add_argument("--bbox", type=_bbox, help="south,west,north,east: only places inside")
    ap.add_argument("--top", type=int, default=5, help="zones and countries printed")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
    args = ap.parse_args([" " + a if re.match(r"^-\d[\d.]*(,-?[\d.]+)+$", a) else a for a in sys.argv[1:]])
    from _image import ImageReadError, open_image, upright
    try:
        im = upright(open_image(args.image)).convert("RGB")
    except ImageReadError as e:
        sys.exit(f"cannot read {args.image}: {e}")
    places, shares = predict(crops(im), args.bbox, args.proxy)
    res = {"image": str(args.image), "model": "GeoCLIP 1.3.0", **summarise(places, shares, Countries().at)}
    print("Countries: " + ", ".join(f"{c} {v * 100:.0f}%" for c, v in res["countries"][:args.top]))
    for i, z in enumerate(res["zones"][:args.top], 1):
        print(f"  {i}. {z['lat']},{z['lon']} ({z['country']})  {z['share'] * 100:.0f}% within {GROUP_KM} km")
    if res["countries"][0][1] < NO_FAVOURITE:
        print("No country stands out: the photo says little to the model.")
    if not res["agree"]:
        print(f"The readings of the whole photo and its crops are {res['readings_apart_km']} km apart: the first country is right about half the time. Test the first three.")
    print("A guess from the look of the photo: candidates to test, not evidence.")
    if args.out:
        args.out.write_text(json.dumps(res, indent=1), encoding="utf-8")
        print(f"-> {args.out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
