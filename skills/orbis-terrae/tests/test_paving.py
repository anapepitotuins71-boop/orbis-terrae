#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "pillow-heif", "numpy", "opencv-python-headless", "socksio", "pysocks", "requests"]
# ///
"""Offline paving.py tests: catalog, flattening, tile size and ranking. Run: uv run skills/orbis-terrae/tests/test_paving.py"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np
from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import patterns
import paving


def run(*argv):
    return subprocess.run([sys.executable, str(SCRIPTS / "paving.py"), *map(str, argv)], capture_output=True, text=True)


def floor_photo(tile_cm=40, horizon=300, fov=67, cam_h=1.6, size=(1200, 900)) -> Image.Image:
    """A photo of a checkerboard floor made with the same camera model, sky above the horizon."""
    H = np.linalg.inv(paving.ground_homography(*size, horizon, fov, cam_h))
    u, v = np.meshgrid(np.arange(size[0]), np.arange(size[1]))
    g = np.einsum("ij,jhw->ihw", H, np.stack([u, v, np.ones_like(u)]).astype(float))
    with np.errstate(all="ignore"):
        x, z = np.where(v > horizon + 1, g[:2] / g[2], 0)
    cell = (np.floor(np.nan_to_num(x) * 100 / tile_cm) + np.floor(np.nan_to_num(z) * 100 / tile_cm)) % 2
    im = np.where(v > horizon + 1, 60 + 130 * cell, 230).astype(np.uint8)
    return Image.fromarray(im).convert("RGB")


class Catalog(unittest.TestCase):
    def test_entries_follow_the_pattern_rules(self):
        ids = [p["id"] for p in paving.catalog()]
        self.assertEqual(len(ids), len(set(ids)))
        for p in paving.catalog():
            with self.subTest(p["id"]):
                self.assertTrue(p["counterexamples"].strip())
                self.assertTrue(p["sources"] and all(s.startswith("https://") for s in p["sources"]))
                self.assertIn(p["strength"], ("weak", "medium", "strong"))
                for x in p["places"]:
                    self.assertTrue(-90 <= x["lat"] <= 90 and -180 <= x["lon"] <= 180)
                for r in p["refs"]:
                    x0, y0, x1, y1 = r["box"]
                    self.assertTrue(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)

    def test_patterns_py_knows_every_design_once_and_without_paving_fields(self):
        cat = patterns.catalog()
        ids = [p["id"] for p in cat["patterns"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(cat["_meta"]["count"], len(ids))
        self.assertLessEqual({p["id"] for p in paving.catalog()}, set(ids))
        self.assertFalse([p["id"] for p in cat["patterns"] if "refs" in p or "places" in p])
        self.assertLessEqual({p["category"] for p in cat["patterns"]}, set(cat["_meta"]["categories"]))

    def test_patterns_json_wins_when_both_have_an_id(self):
        cat = {"_meta": {}, "patterns": [{"id": paving.catalog()[0]["id"], "name": "mine"}]}
        patterns._merge_paving(cat)
        self.assertEqual([p["name"] for p in cat["patterns"] if p["id"] == paving.catalog()[0]["id"]], ["mine"])


class Flatten(unittest.TestCase):
    def test_tile_size_is_recovered_in_cm(self):
        for tile, horizon in ((40, 300), (30, -200)):
            with self.subTest(tile=tile, horizon=horizon):
                im = floor_photo(tile, horizon)
                flat, info = paving.flatten(im, horizon, 67, 1.6, (200, 450, 1000, 900))
                t = paving.tile_period(flat, info["px_per_cm"])
                # a checkerboard repeats along its diagonal
                self.assertAlmostEqual(t["first"]["cm"], tile * 2 ** 0.5, delta=tile * 0.06)

    def test_quad_makes_the_rectangle_straight_and_to_scale(self):
        im = floor_photo(40, 300)
        H = paving.ground_homography(1200, 900, 300, 67, 1.6)
        q = []
        for x, z in ((-0.8, 3.2), (0.8, 3.2), (0.8, 2.0), (-0.8, 2.0)):
            p = H @ [x, z, 1]
            q += [p[0] / p[2], p[1] / p[2]]
        flat, info = paving.flatten_quad(im, q, (160, 120))
        self.assertAlmostEqual(flat.width / flat.height, 160 / 120, delta=0.02)
        self.assertAlmostEqual(paving.tile_period(flat, info["px_per_cm"])["first"]["cm"], 40 * 2 ** 0.5, delta=3)

    def test_noise_has_no_tile(self):
        noise = np.random.default_rng(1).integers(0, 255, (400, 400, 3), dtype=np.uint8)
        self.assertIsNone(paving.tile_period(Image.fromarray(cv2.GaussianBlur(noise, (0, 0), 3)), 1.0))

    def test_box_above_the_horizon_is_refused(self):
        with self.assertRaises(ValueError):
            paving.flatten(floor_photo(), 300, 67, 1.6, (0, 0, 1200, 280))


class Rank(unittest.TestCase):
    def test_best_piece_decides_and_order_is_by_similarity(self):
        red, blue = (Image.new("RGB", (640, 200), c) for c in ("red", "blue"))
        refs = [{"id": "b", "name": "b", "place": "", "image": blue}, {"id": "a", "name": "a", "place": "", "image": red}]

        def embed(ims):
            v = np.array([np.asarray(i, float).mean((0, 1)) + 1 for i in ims])
            return v / np.linalg.norm(v, axis=1, keepdims=True)
        rows = paving.rank_designs(red, refs, embed)
        self.assertEqual([r["id"] for r in rows], ["a", "b"])

    def test_squares_cover_a_long_strip(self):
        s = paving.squares(Image.new("RGB", (900, 300)))
        self.assertEqual([i.size for i in s], [(300, 300)] * 3)


class Cli(unittest.TestCase):
    def test_list_where_and_unknown_id(self):
        self.assertIn("floor-berlin-pigbelly", run("list").stdout)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "w.json"
            self.assertEqual(run("where", "floor-berlin-pigbelly", "--out", out).returncode, 0)
            self.assertTrue(all(len(v) == 2 for v in json.loads(out.read_text()).values()))
        self.assertNotEqual(run("where", "nothing").returncode, 0)

    def test_flatten_with_a_horizon_above_the_frame(self):
        with tempfile.TemporaryDirectory() as d:
            floor_photo(30, -200).save(Path(d) / "p.png")
            r = run("flatten", Path(d) / "p.png", "--horizon", "-200", "--out", Path(d) / "o.jpg")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("repeats every", r.stdout)


if __name__ == "__main__":
    unittest.main()
