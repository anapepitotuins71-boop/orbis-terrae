# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "numpy"]
# ///
"""shade.py offline: a block of known height shades what it must, the point test and the drawn shadow agree (two separate calculations),
and `when` gives back the hour from which the sun and shade spots were taken."""
import io
import math
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import geo  # noqa: E402
import shade  # noqa: E402
import sun  # noqa: E402

AT = (42.8806, -8.5446)


def block(x0, y0, x1, y1, h, base=0.0, source="height"):
    ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return {"id": "way/1", "name": None, "rings": [ring], "h": h, "base": base, "source": source, "part": False}


def way(i, corners, **tags):
    return {"type": "way", "id": i, "tags": {k.replace("__", ":"): v for k, v in tags.items()},
            "geometry": [dict(zip(("lat", "lon"), geo._ll(p, AT))) for p in corners]}


SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]


class Geometry(unittest.TestCase):
    def test_ten_metre_block_with_the_sun_in_the_south_at_45_degrees(self):
        b = [block(-5, 0, 5, 10, 10)]
        self.assertIsNotNone(shade.blocker((0, 19.9), 0, 180, 45, b))
        self.assertIsNone(shade.blocker((0, 20.1), 0, 180, 45, b))
        self.assertIsNone(shade.blocker((0, -1), 0, 180, 45, b))
        self.assertIsNone(shade.blocker((6, 15), 0, 180, 45, b))

    def test_a_higher_spot_leaves_the_shade_first(self):
        b = [block(-5, 0, 5, 10, 10)]
        self.assertIsNotNone(shade.blocker((0, 15), 4, 180, 45, b))
        self.assertIsNone(shade.blocker((0, 15), 6, 180, 45, b))

    def test_light_passes_under_a_raised_part(self):
        self.assertIsNone(shade.blocker((0, 11), 0, 180, 10, [block(-5, 0, 5, 10, 10, base=5)]))
        self.assertIsNotNone(shade.blocker((0, 16), 0, 180, 45, [block(-5, 0, 5, 10, 20, base=5)]))

    def test_courtyard_is_not_building(self):
        b = block(0, 0, 30, 30, 10)
        b["rings"].append([(10, 10), (20, 10), (20, 20), (10, 20), (10, 10)])
        self.assertFalse(shade.inside((15, 15), b["rings"]))
        self.assertIsNone(shade.blocker((15, 19), 0, 180, 60, [b]))
        self.assertIsNotNone(shade.blocker((15, 11), 0, 180, 60, [b]))

    def test_the_point_test_agrees_with_the_drawn_shadow(self):
        rnd = random.Random(5)
        ring = [(0, 0), (30, 0), (30, 12), (14, 12), (14, 25), (0, 25), (0, 0)]            # an L
        b = {**block(0, 0, 1, 1, 14), "rings": [ring]}
        checked = 0
        for _ in range(6000):
            az, el = rnd.uniform(0, 360), rnd.uniform(8, 80)
            p = (rnd.uniform(-60, 90), rnd.uniform(-60, 85))
            if shade.inside(p, b["rings"]):
                continue
            drawn = any(shade.inside(p, [[*poly, poly[0]]]) for poly in shade.shadow_polygons(b, az, el))
            self.assertEqual(shade.blocker(p, 0, az, el, [b]) is not None, drawn, (p, az, el))
            checked += drawn
        self.assertGreater(checked, 100)


class Buildings(unittest.TestCase):
    def test_heights(self):
        for tags, want in (({"height": "12"}, (12, "height")), ({"height": "12,5 m"}, (12.5, "height")), ({"height": "40'"}, (12.192, "height")),
                           ({"building:levels": "3"}, (9.6, "floors")), ({"height": "?", "building:levels": "2"}, (6.4, "floors")),
                           ({"height": "0"}, (7, "assumed")), ({}, (7, "assumed"))):
            h, source = shade.parse_height(tags, 7)
            self.assertAlmostEqual(h, want[0], msg=tags)
            self.assertEqual(source, want[1], tags)

    def test_an_outline_gives_way_to_its_parts(self):
        data = {"elements": [way(1, SQUARE, building="church", height="40"), way(2, [(0, 0), (4, 0), (4, 10), (0, 10), (0, 0)], building__part="yes", height="12")]}
        self.assertEqual([(b["id"], b["h"]) for b in shade.parse_buildings(data, AT, 7)], [("way/2", 12)])

    def test_a_house_without_height_takes_the_usual_one_around(self):
        houses = [way(i, [(x + 20 * i, y) for x, y in SQUARE], building="yes", building__levels=n) for i, n in enumerate("44455", 1)]
        bare = way(9, [(x + 200, y) for x, y in SQUARE], building="yes")
        h = {b["id"]: b["h"] for b in shade.parse_buildings({"elements": [*houses, bare]}, AT)}
        self.assertAlmostEqual(h["way/9"], 12.8)
        self.assertEqual(shade.parse_buildings({"elements": [*houses[:2], bare]}, AT)[-1]["h"], shade.PLAIN_M)
        self.assertEqual(shade.parse_buildings({"elements": [*houses, bare]}, AT, 30)[-1]["h"], 30)

    def test_multipolygon_in_pieces(self):
        el = {"type": "relation", "id": 3, "tags": {"building": "yes"}, "members": [
            {"type": "way", "geometry": way(0, SQUARE[:3])["geometry"]}, {"type": "way", "geometry": way(0, [SQUARE[0], SQUARE[3], SQUARE[2]])["geometry"]}]}
        b, = shade.parse_buildings({"elements": [el]}, AT, 7)
        self.assertTrue(shade.inside((5, 5), b["rings"]))

    def test_underground_is_left_out(self):
        self.assertEqual(shade.parse_buildings({"elements": [way(1, SQUARE, building="yes", location="underground")]}, AT, 7), [])


class When(unittest.TestCase):
    data = {"elements": [way(1, [(-20, 0), (20, 0), (20, 12), (-20, 12), (-20, 0)], building="yes", height="15"),
                         way(2, [(40, -30), (52, -30), (52, 30), (40, 30), (40, -30)], building="yes", height="20")]}

    def run_when(self, *extra, data=None):
        out = io.StringIO()
        with patch.object(shade.osm, "run", lambda *a: data or self.data), redirect_stdout(out), redirect_stderr(out), \
                patch.object(sys, "argv", ["shade.py", "when", "--at", "42.8806,-8.5446", "--tz", "Europe/Madrid", *extra]):
            shade.main()
        return out.getvalue()

    def test_it_gives_back_the_hour_of_the_spots(self):
        day, tz = date(2024, 10, 10), ZoneInfo("Europe/Madrid")
        buildings = shade.parse_buildings(self.data, AT, 7)
        taken = datetime(2024, 10, 10, 11, 0, tzinfo=tz)
        az, el = sun.sun_position(*AT, taken.astimezone(timezone.utc))
        spots = [{"xy": p, "z": 0, "lit": shade.blocker(p, 0, az, el, buildings) is None} for p in ((-10, 16), (15, 30), (-5, 45), (36, 10), (30, -20))]
        self.assertEqual({q["lit"] for q in spots}, {True, False})
        found = shade.windows(shade.day_rows(AT, day, tz, 5, lambda a, e: shade.verdict(spots, a, e, buildings)))
        self.assertTrue(any(w["from"] <= taken <= w["to"] for w in found))
        self.assertLess(sum((w["to"] - w["from"]).total_seconds() for w in found), 4 * 3600)

    def test_levels_of_certainty(self):
        # 10 m counted by floors (20% of doubt), Sun at 45°: the shadow ends at 18, 20 or 22 m
        b = [block(-5, 0, 5, 10, 10, source="floors")]
        for y, lit, want in ((14, False, "firm"), (19, False, "fits"), (19, True, "possible"), (21, False, "possible"), (21, True, "fits"), (25, False, None)):
            with self.subTest(y=y, lit=lit):
                self.assertEqual(shade.verdict([{"xy": (0, y), "z": 0, "lit": lit}], 180, 45, b), want)

    def test_two_buildings_may_err_in_opposite_directions(self):
        b = [block(-5, 0, 5, 10, 10, source="floors"), block(45, 0, 55, 10, 10, source="floors")]
        spots = [{"xy": (0, 19), "z": 0, "lit": True}, {"xy": (50, 21), "z": 0, "lit": False}]          # one lower, the other higher than mapped
        self.assertEqual(shade.verdict(spots, 180, 45, b), "possible")

    def test_windows_tell_their_parts(self):
        t = [datetime(2024, 6, 6, 10, 5 * i) for i in range(8)]
        w, = shade.windows(list(zip(t, ["possible", "fits", "firm", "firm", "fits", "possible", "fits", None])))
        self.assertEqual(shade._text(w), "10:00-10:30 possible (fits 10:05-10:20, 10:30-10:30; FIRM 10:10-10:15)")
        self.assertEqual(shade._text(shade.windows([(t[0], "firm"), (t[1], "firm")])[0]), "10:00-10:05 FIRM")

    def test_output_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            lat, lon = geo._ll((0, 20), AT)
            text = self.run_when("--dates", "2024-10-01:2024-10-20", "--shade", f"{lat},{lon}", "--out", str(Path(tmp) / "w.json"))
            self.assertIn("2 with height", text)
            self.assertIn("days tested", text)
            self.assertTrue((Path(tmp) / "w.json").exists())

    def test_a_spot_inside_a_house_is_refused(self):
        lat, lon = geo._ll((0, 5), AT)
        with self.assertRaises(SystemExit) as e:
            self.run_when("--date", "2024-10-10", "--sun", f"{lat},{lon}")
        self.assertIn("inside the building", str(e.exception.code))

    def test_no_buildings_is_not_no_shade(self):
        with self.assertRaises(SystemExit) as e:
            self.run_when("--date", "2024-10-10", "--sun", "42.8806,-8.5446", data={"elements": []})
        self.assertIn("can't be computed", str(e.exception.code))

    def test_nothing_to_test(self):
        with self.assertRaises(SystemExit) as e:
            self.run_when("--date", "2024-10-10")
        self.assertIn("--sun", str(e.exception.code))


if __name__ == "__main__":
    unittest.main()
