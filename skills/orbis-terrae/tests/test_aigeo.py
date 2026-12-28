# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow", "pillow-heif"]
# ///
"""aigeo.py without the model: how its places become zones and countries, and when the readings disagree."""
import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import aigeo  # noqa: E402

PLACES = np.array([[42.88, -8.54], [42.60, -8.70], [41.15, -8.61], [-33.87, 151.21]])


class Summary(unittest.TestCase):
    def test_near_places_add_up_to_one_zone(self):
        z = aigeo.zones([(*p, s) for p, s in zip(PLACES.tolist(), (0.3, 0.2, 0.1, 0.4))])
        self.assertEqual([round(x["share"], 2) for x in z], [0.5, 0.4, 0.1])
        self.assertEqual((z[0]["lat"], z[0]["places"]), (42.88, 2))

    def test_countries_and_agreement(self):
        shares = np.array([[0.6, 0.2, 0.1, 0.1], [0.2, 0.5, 0.2, 0.1]])
        res = aigeo.summarise(PLACES, shares, aigeo.Countries().at)
        self.assertEqual(res["countries"][0][0], "ES")
        self.assertAlmostEqual(res["countries"][0][1], 0.75)
        self.assertTrue(res["agree"])

    def test_readings_far_apart_are_flagged(self):
        res = aigeo.summarise(PLACES, np.array([[0.9, 0, 0, 0.1], [0.1, 0, 0, 0.9]]), lambda *a: None)
        self.assertFalse(res["agree"])

    def test_country_of_known_points(self):
        c = aigeo.Countries()
        self.assertEqual([c.at(*p) for p in ((40.42, -3.70), (-33.45, -70.66), (35.68, 139.76))], ["ES", "CL", "JP"])
        self.assertIsNone(c.at(-30.0, -120.0))          # open ocean

    def test_crops_cover_both_ends(self):
        self.assertEqual([i.size for i in aigeo.crops(Image.new("RGB", (1200, 800)))], [(1200, 800), (800, 800), (800, 800)])
        self.assertEqual([i.size for i in aigeo.crops(Image.new("RGB", (800, 1200)))], [(800, 1200), (800, 800), (800, 800)])


if __name__ == "__main__":
    unittest.main()
