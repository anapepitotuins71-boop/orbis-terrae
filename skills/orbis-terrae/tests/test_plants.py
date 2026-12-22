#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow"]
# ///
"""Offline tests of the measured nature layers: plants.py, prior.py --plant / --soil-color, board.py plant.
Run: uv run skills/orbis-terrae/tests/test_plants.py"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import plants
import prior

ENG = prior.PriorEngine()
GD = ENG.gd


def cell(lat: float, lon: float) -> int:
    d = (GD.lat - lat) ** 2 + (GD.lon - lon) ** 2
    return int(np.argmin(np.where(GD.area_km2 > 0, d, 1e9)))


class Catalog(unittest.TestCase):
    def test_entries_are_complete_and_in_the_grid(self):
        ids = [p["id"] for p in plants.catalog()]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, plants.grid()["ids"].tolist())
        table = json.loads(plants.COUNTRIES.read_text(encoding="utf-8"))["plants"]
        self.assertEqual(ids, list(table))
        for p in plants.catalog():
            self.assertIn(p["spread"], plants.FLOOR)
            self.assertTrue(p["look_for"] and p["confused_with"] and p["taxa"], p["id"])

    def test_aliases_name_one_plant(self):
        seen = {}
        for p in plants.catalog():
            for a in {plants.fold(x) for x in p["aliases"]}:
                self.assertNotIn(a, seen, f"{a}: {p['id']} and {seen.get(a)}")
                seen[a] = p["id"]


class Ranges(unittest.TestCase):
    """The grid puts plants where they are known to grow, and not where they are known not to."""

    CASES = [("saguaro", (32.2, -111.1), (40.0, -3.7)), ("joshua-tree", (34.0, -116.2), (-24.0, 134.0)),
             ("quiver-tree", (-26.5, 18.2), (36.0, -115.0)), ("baobab-madagascar", (-20.25, 44.4), (13.0, -2.0)),
             ("boab-australian", (-16.5, 126.0), (-20.0, 29.0)), ("canary-pine", (28.25, -16.6), (52.0, 5.0)),
             ("holm-cork-oak", (39.5, -6.0), (55.0, 10.0)), ("parana-pine", (-27.5, -50.0), (64.0, 26.0)),
             ("spruce-siberian", (60.0, 90.0), (0.0, 20.0)), ("wax-palm", (4.6, -75.5), (4.0, 102.0)),
             ("oil-palm", (3.0, 101.5), (50.0, 30.0)), ("argan", (30.4, -9.2), (45.0, 9.0)),
             ("saxaul", (44.0, 76.0), (50.0, 8.0)), ("korean-japanese-red-pine", (36.5, 128.5), (-33.0, 20.0))]

    def test_present_beats_absent(self):
        for pid, yes, no in self.CASES:
            s, eps, _ = plants.compat(GD, pid)
            self.assertGreater(s[cell(*yes)], 0.4, f"{pid} at {yes}")
            self.assertLess(s[cell(*no)], 2 * eps, f"{pid} at {no}")

    def test_never_excludes(self):
        for p in plants.catalog():
            s, eps, _ = plants.compat(GD, p["id"])
            self.assertGreaterEqual(s.min(), eps - 1e-9)
            self.assertLessEqual(s.max(), 1 + 1e-9)

    def test_either_or_is_never_stricter_than_each(self):
        both, _, ps = plants.compat(GD, "stone-pine|maritime-pine")
        self.assertEqual(len(ps), 2)
        for pid in ("stone-pine", "maritime-pine"):
            self.assertTrue(np.all(both >= plants.compat(GD, pid)[0] - 1e-9))

    def test_no_forest_on_the_ice(self):
        ice = GD.lat < -65
        for pid in ("parana-pine", "southern-beech"):
            self.assertLess(plants.suitability(GD, pid)[ice].max(), 0.01)


class Text(unittest.TestCase):
    def test_names_negation_and_colours(self):
        for text, want in [("Olive trees on both sides", ["olive"]), ("no olive trees", []), ("sin olivos, eucaliptos altos", ["eucalyptus-gum"]),
                           ("olive-green van", []), ("Tea house", []), ("Canary Island pine", ["canary-pine"]), ("te veo", [])]:
            self.assertEqual(plants.find_in_text(text)[0], want, text)

    def test_matched_name_is_removed_from_the_rest(self):
        ids, rest = plants.find_in_text("olive trees, palms behind")
        self.assertEqual(ids, ["olive"])
        self.assertNotIn("olive", rest)
        self.assertIn("palms", rest)


class Prior(unittest.TestCase):
    def board(self, *clues) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "board.json"
            f.write_text(json.dumps({"clues": {f"K{i}": {"text": t, "kind": k, "status": "observed"} for i, (k, t) in enumerate(clues)}}))
            return [t.id for t in ENG.clues_from_board(f)[0]]

    def test_board_vegetation_uses_the_recorded_range_once(self):
        self.assertEqual(self.board(("vegetation", "olive trees in rows")), ["plant:olive"])
        self.assertEqual(self.board(("plant", "plant saguaro: Saguaro cactus")), ["plant:saguaro"])

    def test_board_ignores_shop_names_and_denials(self):
        self.assertEqual(self.board(("text", "MANGO shop sign"), ("vegetation", "no palm trees anywhere")), [])

    def test_two_plants_narrow_more_than_one(self):
        one = ENG.evaluate([ENG.clue_plant("canary-pine")], compute_sensitivity=False)
        two = ENG.evaluate([ENG.clue_plant("canary-pine"), ENG.clue_plant("canary-spurge")], compute_sensitivity=False)
        c = cell(28.25, -16.6)
        self.assertGreater(two["posterior"][c], one["posterior"][c])

    def test_telling_plants_favour_the_right_side(self):
        ev = ENG.evaluate([ENG.clue_country(["MX", "GT"])], compute_sensitivity=False)
        regs = [r for r in ENG.summarize_regions(ev, "country", 300) if r["country"] in ("MX", "GT")]
        by = {(t["favours"], t["id"]) for t in ENG.telling_plants(ev, regs)}
        self.assertIn(("Mexico", "ocotillo"), by)
        self.assertNotIn(("Guatemala", "ocotillo"), by)


class SoilColour(unittest.TestCase):
    def test_red_ground_is_measured_not_assumed(self):
        s = ENG.clue_soil("red-soil").compat
        red = [(-25.3, 131.0), (-18.0, 122.5), (-15.5, -55.8), (12.3, -1.5), (9.4, -0.8), (0.4, 32.6), (-18.9, 47.4), (15.1, 106.0), (34.9, -111.8)]
        other = [(41.6, -93.6), (30.5, 31.2), (52.5, 0.1), (49.8, 36.2), (64.0, -20.5), (52.2, 20.8), (39.0, 116.3)]
        self.assertGreater(min(s[cell(*x)] for x in red), max(s[cell(*x)] for x in other))


class Board(unittest.TestCase):
    def run_board(self, d: str, *a: str) -> str:
        r = subprocess.run([sys.executable, str(SCRIPTS / "board.py"), "--board", str(Path(d) / "board.json"), *a], capture_output=True, text=True, cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_plant_adds_capped_country_evidence_once(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_board(d, "init", "--photo", "x.jpg")
            self.run_board(d, "add", "Spain", "--level", "country")
            for _ in range(2):
                self.run_board(d, "plant", "saguaro", "organ-pipe-cactus", "creosote-bush")
            b = json.loads((Path(d) / "board.json").read_text())
            self.assertEqual(len(b["clues"]), 3)
            self.assertIn("Mexico", b["candidates"])
            self.assertFalse(any(c.get("status") == "excluded" for c in b["candidates"].values()))
            for name in b["candidates"]:
                lr = np.prod([e["lr"] for e in b["evidence"] if e["candidate"] == name])
                self.assertLessEqual(lr, 5.05, name)
                self.assertGreaterEqual(lr, 0.198, name)
            mx, es = (np.prod([e["lr"] for e in b["evidence"] if e["candidate"] == n]) for n in ("Mexico", "Spain"))
            self.assertGreater(mx, 3 * es)


class Cli(unittest.TestCase):
    def test_commands(self):
        for argv in (["list", "--search", "palm"], ["show", "olive"], ["near", "-25.3,131"], ["contrast", "RU", "KZ"], ["contrast", "-25,131", "Kenya"]):
            r = subprocess.run([sys.executable, str(SCRIPTS / "plants.py"), *argv], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.strip())
        for argv in (["show", "unicorn"], ["near", "95,0"], ["contrast", "RU", "Narnia"]):
            r = subprocess.run([sys.executable, str(SCRIPTS / "plants.py"), *argv], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
