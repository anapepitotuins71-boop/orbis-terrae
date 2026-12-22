#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "pillow-heif", "numpy", "opencv-python-headless", "socksio", "pysocks", "requests"]
# ///
"""Offline groundsky.py tests: scene parsing, layout scoring on a made-up town and the one-by-one trials. Run: uv run skills/orbis-terrae/tests/test_groundsky.py"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import groundsky as g

O = (45.0, 9.0)


def ll(x, y):
    return O[0] + y / 110574, O[1] + x / (111320 * math.cos(math.radians(O[0])))


def node(i, x, y, **tags):
    la, lo = ll(x, y)
    return {"type": "node", "id": i, "lat": la, "lon": lo, "tags": tags}


def way(i, pts, **tags):
    return {"type": "way", "id": i, "geometry": [{"lat": ll(*p)[0], "lon": ll(*p)[1]} for p in pts], "tags": tags}


def block(i, x, y, w=20, h=20):
    return way(i, [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)], building="yes")


def town():
    """One street to the north and one to the east. Only at (0, 0) looking north: church ahead left, bus stop right, houses on the left."""
    return [way(1, [(0, -300), (0, 300)], highway="residential"), way(2, [(-300, 0), (300, 0)], highway="residential"),
            node(10, -15, 60, amenity="place_of_worship", name="Santa Maria"), node(11, 8, 15, highway="bus_stop"),
            node(12, 200, 10, highway="bus_stop"), node(13, -200, -150, amenity="place_of_worship"),
            block(20, -35, 8), block(21, -35, 32), block(22, 60, -40), block(23, 100, 12)]


def scene(*see, fov=67, width=1000):
    return [g.parse_see(s, fov, width) for s in see]


def search(see, top=10):
    p = g.Plan(town(), scene(*see), O)
    cams = p.cameras(10, [O], 250)
    return g.results(p, g.match_plan(p, cams), None, 250, top, 50)


class Scene(unittest.TestCase):
    def test_directions(self):
        a, b, c, d = scene("church@-10:40-200", "crossing@x=500", "tree@left", "shop=Bar Roma@right")
        self.assertEqual((a["bearing"], a["dist"]), (-10, [40, 200]))
        self.assertAlmostEqual(b["bearing"], 0)
        self.assertLess(c["bearing"], 0)
        self.assertEqual(d["name"], "Bar Roma")

    def test_bad_input_is_refused(self):
        for s in ("church", "dragon@left", "shop@left", "church@0:80-20", "tree@north"):
            with self.subTest(s), self.assertRaises(SystemExit):
                scene(s)

    def test_shop_name_ignores_accents_and_case(self):
        it = scene("shop=café martí@0")[0]
        self.assertTrue(g.tag_match({"name": "CAFE MARTI"}, it))
        self.assertFalse(g.tag_match({"name": "Café"}, it))

    def test_query_asks_for_streets_buildings_and_the_kinds(self):
        q = g.build_query([(1, 2, 3, 4)], scene("church@0", "shop=Café Martí@0"))
        for part in ('way["highway"]', 'way["building"]', "place_of_worship", "out geom"):
            self.assertIn(part, q)
        self.assertNotIn("é", q)


class Layout(unittest.TestCase):
    see = ("church@-14:40-90", "bus_stop@28:5-30", "building@-60:5-40", "road@0")

    def test_finds_the_spot_and_heading(self):
        best = search(self.see)[0]
        self.assertLess(g.geo.distance((best["lat"], best["lon"]), O), 25)
        self.assertLessEqual(min(best["heading"], 360 - best["heading"]), 15)
        self.assertGreater(best["score"], best["mirror"])

    def test_unmapped_kind_has_no_weight(self):
        a, b = search(self.see)[0], search((*self.see, "hydrant@10"))[0]
        self.assertEqual(b["not_mapped"], ["hydrant@10"])
        self.assertAlmostEqual(a["score"], b["score"], places=2)

    def test_bits(self):
        yes, no = g.bits(np.array(1.0), .05, "tree"), g.bits(np.array(0.0), .05, "tree")
        self.assertGreater(yes, 2)
        self.assertTrue(-2 < no < 0)                                  # often unmapped: absence is weak
        self.assertLess(g.bits(np.array(0.0), .05, "road"), no)       # streets are nearly always mapped
        self.assertGreaterEqual(g.bits(np.array(1.0), .97, "tree"), -1e-9)

    def test_candidate_with_a_bad_score_keeps_its_own_best_camera(self):
        p = g.Plan(town(), scene(*self.see), O)
        far = ll(250, 0)
        cams = p.cameras(10, [O, far], 30)
        r = g.match_plan(p, cams)
        r["score"] = r["score"] - 100                                 # every score far below zero
        rows = g.results(p, r, [("here", *O), ("far", *far)], 30, 10, 50)
        self.assertEqual(rows[0]["name"], "here")
        for x in rows:
            self.assertLess(g.geo.distance((x["lat"], x["lon"]), tuple(x["candidate"])), 35)

    def test_wall_hides_what_is_behind(self):
        w = g.wall_distance(np.array([0., 0.]), np.array([[-10., 20., 10., 20.]]), 250)
        self.assertAlmostEqual(w[0], 20)
        self.assertEqual(w[g.NB // 2], 250)


class Trials(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        (self.d / "osm.json").write_text(json.dumps({"elements": town()}))
        Image.new("RGB", (400, 300), "gray").save(self.d / "p.jpg")
        r = subprocess.run([sys.executable, str(SCRIPTS / "groundsky.py"), "match", "--area", "45,9,250", "--photo", self.d / "p.jpg", *sum((["--see", s] for s in Layout.see), []),
                            "--osm-json", self.d / "osm.json", "--top", "4", "--out", self.d / "t.json"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def trials(self):
        return json.loads((self.d / "t.json").read_text())["trials"]

    def run_test(self, inliers, views=None, **kw):
        """`inliers`: result per trial in order; an exception stands for a failed service."""
        view = {"id": "pano", "wgs": [45, 9], "heading": 0, "distance": 1, "image": Image.new("RGB", (64, 48))}
        feed = iter(inliers)

        def street(*_):
            x = next(feed)
            if isinstance(x, Exception):
                raise x
            self.n = x
            return [] if x is None else [view]
        a = dict(trials=self.d / "t.json", photo=None, query_box=None, out_dir=self.d / "o", radius=45, per=5, min_inliers=15, max=0, all=False, no_similarity=True, source="google", proxy=None, cache=self.d / "c")
        import match
        out = io.StringIO()
        with mock.patch.object(g, "street_views", street), mock.patch.object(g, "draw_sky", lambda *_: None), \
                mock.patch.object(match, "sift_inliers", lambda *_: (self.n, None)), contextlib.redirect_stdout(out):
            g.cmd_test(argparse.Namespace(**dict(a, **kw)))
        return out.getvalue()

    def verdict(self, *argv):
        return subprocess.run([sys.executable, str(SCRIPTS / "groundsky.py"), "verdict", *argv, "--trials", self.d / "t.json"], capture_output=True, text=True)

    def test_stops_at_the_first_match_and_goes_on_after_it_is_rejected(self):
        self.run_test([5, 40])
        self.assertEqual([t["status"] for t in self.trials()], ["look", "machine-match", "untested", "untested"])
        self.assertEqual(self.verdict("T2", "reject", "--why", "other balconies").returncode, 0)
        out = self.run_test([6, 7])
        self.assertEqual([t["status"] for t in self.trials()], ["look", "rejected", "look", "look"])
        self.assertIn("in this order: T4, T3, T1", out)

    def test_every_trial_leaves_a_sheet(self):
        self.run_test([5, None, 6, 7])
        self.assertTrue(all(Path(t["sheet"]).exists() for t in self.trials()))
        self.assertEqual(self.trials()[1]["status"], "no-street-view")

    def test_a_failed_service_is_not_a_rejection_and_is_tried_again(self):
        self.run_test([RuntimeError("503"), 5, 5, 5])
        self.assertEqual(self.trials()[0]["status"], "failed")
        self.run_test([30])
        self.assertEqual(self.trials()[0]["status"], "machine-match")

    def test_verdict_rules(self):
        self.assertNotEqual(self.verdict("T1", "reject", "--why", "x").returncode, 0)      # nothing looked at yet
        self.run_test([5, 5, 5, 5])
        self.assertNotEqual(self.verdict("T1", "reject").returncode, 0)
        self.assertNotEqual(self.verdict("T1", "confirm", "--feature", "door", "--feature", "Door", "--feature", "roof").returncode, 0)
        self.assertEqual(self.verdict("T1", "confirm", "--feature", "door", "--feature", "kerb", "--feature", "roof").returncode, 0)

    def test_all_rejected_says_not_found(self):
        self.run_test([5, 5, 5, 5])
        for i in range(1, 5):
            r = self.verdict(f"T{i}", "reject", "--why", "different facade")
        self.assertIn("the place is not among them", r.stdout)


class Order(unittest.TestCase):
    def test_look_order_uses_inliers_and_similarity(self):
        t = [{"id": "T1", "status": "look", "score": 9, "inliers": 7, "similarity": .5}, {"id": "T2", "status": "look", "score": 1, "inliers": 10, "similarity": .7},
             {"id": "T3", "status": "rejected", "score": 5, "inliers": 12}]
        self.assertEqual([x["id"] for x in g.look_order(t)], ["T2", "T1"])

    def test_all_around_uses_the_nearest_panorama(self):
        v = [{"id": "a", "distance": 20, "heading": 0}, {"id": "b", "distance": 3, "heading": 90}, {"id": "b", "distance": 3, "heading": 45}]
        self.assertEqual([(x["id"], x["heading"]) for x in g.all_around(v)], [("b", 45), ("b", 90)])


if __name__ == "__main__":
    unittest.main()
