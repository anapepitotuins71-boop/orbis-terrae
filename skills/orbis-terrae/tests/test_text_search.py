# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Offline contracts for sign matching, including provenance and failed service calls."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import board
import osm


def line(text, conf=.93, agree=2):
    return dict(text=text, conf=conf, agree=agree, **{"pass": "full"})


def node(k, name):
    return dict(type="node", id=k, lat=41.4, lon=2.15, tags={"name": name})


class Search(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.board = self.folder/"case.json"
        self.data = self.folder/"input.json"
        self.board.write_text(json.dumps(dict(photo="a b.jpg", clues={}, evidence=[], log=[],
            candidates={"Town": dict(level="city", status="open", bbox=[41.35, 2.1, 41.45, 2.2])})))

    def search(self, items, elements, *opts):
        self.data.write_text(json.dumps(dict(ocr=items)))
        out = io.StringIO()
        with patch.object(sys, "argv", ["osm.py", "ocr", str(self.data), "--candidate", "Town",
                                       "--board", str(self.board), "--json", *opts]), \
             patch.object(osm, "run", return_value={"elements": elements}), contextlib.redirect_stdout(out):
            osm.main()
        return json.loads(out.getvalue())

    def test_u2(self):
        items = [line("PORTESOBERTES"), line("LLARDTNFANTS", .97), line("-'HlL", .64, 1),
                 line('\\ifl""', .5, 1), line("nonsense", .32, 1)]
        report = self.search(items, [node(1, "Llar d'Infants Municipal"), node(2, "Hotel Gran")])
        self.assertEqual(report["terms"], ["PORTESOBERTES", "LLARDTNFANTS"])
        self.assertEqual(len(report["filtered"]), 3)
        self.assertEqual([x["osm"] for x in report["hits"]], ["node/1"])

    def test_confusions(self):
        for a, b in [("M0NTE-A1TO", "Monte Alto"), ("Farrnacia", "Farmacia"), ("Ciuclad vieja", "Ciudad Vieja"),
                     ("ΑΘΗΝΑ", "Αθήνα"), ("東 京 駅", "東京駅"), ("МОСКВА", "Moskva"),
                     ("İSTANBUL", "Istanbul")]:
            with self.subTest(a=a):
                self.assertEqual(len(self.search([line(a)], [node(1, b), node(2, "Other")])["hits"]), 1)

    def test_franchise_and_scope(self):
        hits = [node(10, "Alpha Market"), node(20, "Alpha Market")]
        for n in range(2):
            self.data = self.folder/f"{n}.json"
            result = self.search([line("Alpha Market", .92+n*.01)], hits, "--apply", "--origin", "shop-front")
            self.assertEqual(len(result["hits"]), 2)
            self.assertIn("rings", result["hits"][0]["next"])
        b = board._load(self.board)
        rows = board._scores(b, "point", "uniform")
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row["n_support"], 1)
            self.assertLessEqual(row["ev"][0]["lr"], 3)
            self.assertTrue(row["c"]["bbox"])
        cities = board._scores(b, "city", "uniform")
        blockers = list(board.CITY_ONLY_BLOCKERS)
        self.assertIsNone(board._city_release(b, cities, cities, blockers))
        # A separate, explicit municipal reading on file is city evidence.
        b["clues"]["K99"] = dict(text="Welcome to Town", kind="text", status="read", file=str(self.data))
        board._put_evidence(b, dict(clue="K99", candidate="Town", lr=3, why="municipal sign"))
        cities = board._scores(b, "city", "uniform")
        self.assertEqual(board._city_release(b, cities, cities, blockers)["read_clues"], ["K99"])

    def test_partial(self):
        b = board._load(self.board)
        b["candidates"]["Town"]["bbox"] = [40, 1, 42, 3]
        board._save(self.board, b)
        report = self.search([line("Alpha Market")], [], "--max-tiles", "1")
        self.assertEqual(report["status"], "partial")
        self.assertTrue(report["uncovered"])
        self.assertNotIn("No matches", report.get("note", ""))


if __name__ == "__main__":
    unittest.main()
