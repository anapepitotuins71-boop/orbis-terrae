# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""moon.py offline, against positions computed with PyEphem 4 (azimuth, elevation without refraction, lit fraction)."""
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import moon  # noqa: E402
import sun  # noqa: E402

REFERENCE = (((42.88, -8.54), (2024, 6, 14, 21, 10), 221.52, 38.57, 0.564), ((-33.87, 151.21), (2025, 3, 6, 9, 0), 339.47, 24.86, 0.466),
             ((64.1, -21.9), (2023, 12, 20, 22, 0), 208.01, 27.01, 0.628), ((1.35, 103.8), (2026, 10, 3, 20, 0), 57.81, 35.49, 0.470))


class Position(unittest.TestCase):
    def test_reference_positions(self):
        for at, t, az, el, lit in REFERENCE:
            with self.subTest(at=at):
                m = moon.moon_position(*at, datetime(*t, tzinfo=timezone.utc))
                self.assertAlmostEqual(m["azimuth"], az, delta=0.06)
                self.assertAlmostEqual(m["elevation"] - sun._refraction(el), el, delta=0.05)
                self.assertAlmostEqual(m["lit"], lit, delta=0.002)

    def test_a_waxing_moon_is_lit_on_opposite_sides_in_each_hemisphere(self):
        north = moon.moon_position(*REFERENCE[0][0], datetime(*REFERENCE[0][1], tzinfo=timezone.utc))
        south = moon.moon_position(*REFERENCE[1][0], datetime(*REFERENCE[1][1], tzinfo=timezone.utc))
        self.assertTrue(north["waxing"] and south["waxing"])
        self.assertEqual((moon.side_word(north["lit_side"]), moon.side_word(south["lit_side"])), ("right", "left"))


class Command(unittest.TestCase):
    def run_moon(self, *argv):
        out = io.StringIO()
        with patch.object(sys, "argv", ["moon.py", *argv]), redirect_stdout(out), redirect_stderr(out):
            moon.main()
        return out.getvalue()

    def test_when_finds_the_evening_of_the_photo_and_no_other_phase(self):
        text = self.run_moon("when", "--at", "42.88,-8.54", "--dates", "2024-06-01:2024-06-30", "--tz", "Europe/Madrid", "--lit", "0.5:0.62", "--waxing",
                             "--elev", "36:41", "--sky", "twilight")
        days = [ln.split()[0] for ln in text.splitlines() if ln.startswith("  2024")]
        self.assertEqual(days, ["2024-06-14"])
        self.assertIn("23:", text)

    def test_direction_across_north(self):
        text = self.run_moon("when", "--at", "-33.87,151.21", "--date", "2025-03-06", "--tz", "Australia/Sydney", "--azimuth", "330:10")
        self.assertIn("2025-03-06", text)
        self.assertNotIn("none", text)

    def test_bad_values_are_usage_errors(self):
        base = ["when", "--at", "42,-8", "--tz", "Europe/Madrid"]
        for argv in ([*base, "--date", "2024-06-14"], [*base, "--date", "2024-06-14", "--lit", "40:60"], [*base, "--dates", "2020-01-01:2024-01-01", "--waxing"],
                     ["pos", "--at", "42,-8", "--time", "2024-06-14T22:00"], ["when", "--at", "42,-8", "--tz", "Madrid", "--date", "2024-06-14", "--waxing"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as e:
                self.run_moon(*argv)
            self.assertEqual(e.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
