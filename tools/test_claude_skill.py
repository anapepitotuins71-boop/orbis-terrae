#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow"]
# ///
"""The zip for claude.ai: inside the upload limits, and the same answers as the folder it comes from. Run: uv run tools/test_claude_skill.py"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "orbis-terrae"
sys.path[:0] = [str(ROOT / "tools"), str(SKILL / "scripts")]
import _grids
import build_claude_skill as build


class ClaudeSkill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        tmp = Path(temp.name)
        subprocess.run([sys.executable, str(ROOT / "tools/build_claude_skill.py"), "--name", "geo-sleuth", "--out", str(tmp)], check=True, capture_output=True)
        cls.zip = tmp / "geo-sleuth.zip"
        with zipfile.ZipFile(cls.zip) as z:
            cls.names = z.namelist()
            z.extractall(tmp)
        cls.skill = tmp / "geo-sleuth"

    def script(self, skill: Path, *args: str) -> str:
        r = subprocess.run([sys.executable, str(skill / "scripts" / args[0]), *args[1:]], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        return r.stdout

    def same(self, *args: str) -> None:
        self.assertEqual(self.script(self.skill, *args), self.script(SKILL, *args), args)

    def test_layout_and_limits(self):
        self.assertLessEqual(len(self.names), 200)
        self.assertTrue(all(n.startswith("geo-sleuth/") for n in self.names))
        self.assertEqual([n for n in self.names if n.endswith("SKILL.md")], ["geo-sleuth/SKILL.md"])
        self.assertTrue((self.skill / "SKILL.md").read_text(encoding="utf-8").startswith('---\nname: "geo-sleuth"\n'))
        self.assertFalse([n for n in self.names if zipfile.is_zipfile(self.skill.parent / n)])

    def test_every_script_reference_and_document_is_there(self):
        for f in SKILL.rglob("*"):
            rel = f.relative_to(SKILL)
            if f.suffix in (".py", ".md") and rel.parts[0] != "tests" and "_template" not in rel.parts and rel.name != "SKILL.md":
                self.assertEqual((self.skill / rel).read_bytes(), f.read_bytes(), rel)

    def test_region_packs_answer_the_same(self):
        self.same("regions.py", "list")
        self.same("regions.py", "lint")            # runs every pack's own lookup cases
        for cc in ("es", "br", "cn"):
            self.same("regions.py", "show", cc)
        self.same("clues.py", "lookup", "postal-code", "50001", "--country", "es")

    def test_grids_hold_the_same_arrays(self):
        for f in (SKILL / "data" / "geoprior").glob("*.npz"):
            packed = self.skill / "data" / "geoprior" / f.name
            self.assertFalse(packed.exists())
            with _grids.load(f) as a, _grids.load(packed) as b:
                self.assertEqual(a.files, b.files)
                for k in a.files:
                    np.testing.assert_array_equal(a[k], b[k])

    def test_the_prior_reads_the_gzipped_grids(self):
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import prior, plants; gd = prior.load_geoprior();"
                "print(json.dumps([len(gd.row), prior._soil_colour(len(gd.row)) is not None, len(plants.grid()['ids'])]))")
        out = [json.loads(subprocess.run([sys.executable, "-c", code, str(s / "scripts")], check=True, capture_output=True, text=True).stdout)
               for s in (self.skill, SKILL)]
        self.assertEqual(out[0], out[1])
        self.assertTrue(out[0][1])

    def test_a_skill_over_the_limits_is_refused(self):
        ok = {"SKILL.md": b"---\nname: x\ndescription: y\n---\n"}
        self.assertEqual(build.problems("x", ok), [])
        self.assertTrue(build.problems("x", {**ok, **{f"a{i}": b"" for i in range(200)}}))
        self.assertTrue(build.problems("x", {**ok, "g.npz": (SKILL / "data/geoprior/soilcolor_025.npz").read_bytes()}))
        self.assertTrue(build.problems("x", {"SKILL.md": b"---\nname: x\ndescription: " + b"y" * 1025 + b"\n---\n"}))


if __name__ == "__main__":
    unittest.main()
