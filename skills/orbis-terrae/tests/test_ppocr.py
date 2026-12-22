# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow"]
# ///
"""_ppocr.py offline: which model's reading of a line is kept, the character list, right-to-left order. No model is downloaded."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import _ppocr  # noqa: E402


class Pick(unittest.TestCase):
    def test_greek_sign_is_not_read_as_latin_lookalikes(self):
        # GR0: the Latin-only reader gave TAYKIEMA for ΓΛΥΚΙΣΜΑ
        r = {"main": ("TAYKIEMA", 0.80), "latin": ("TAYKIEMA", 0.82), "greek": ("ΓΛΥΚΙΣΜΑ", 0.979), "cyrillic": ("ГАУКІЕМА", 0.70)}
        self.assertEqual(_ppocr.pick(r)[::2], ("ΓΛΥΚΙΣΜΑ", "greek"))

    def test_latin_word_stays_latin(self):
        r = {"main": ("HERMES", 0.99), "latin": ("HERMES", 0.991), "greek": ("ΗΕRΜΕS", 0.85), "cyrillic": ("НЕRМЕS", 0.9)}
        self.assertEqual(_ppocr.pick(r)[0], "HERMES")

    def test_unsure_script_reading_is_dropped(self):
        r = {"main": ("aa", 0.4), "thai": ("กขค", 0.5)}
        self.assertEqual(_ppocr.pick(r)[2], "main")

    def test_accents_come_from_the_latin_model_but_chinese_stays(self):
        self.assertEqual(_ppocr.pick({"main": ("PANADERIA", 0.98), "latin": ("PANADERÍA", 0.97)})[0], "PANADERÍA")
        self.assertEqual(_ppocr.pick({"main": ("中央薬局", 0.9), "latin": ("+*", 0.95)})[0], "中央薬局")


class Scene(unittest.TestCase):
    """UA0: beside a line surely Cyrillic, Latin look-alike readings of the other signs lose."""
    SURE = {"main": ("KaHuToBapn", 0.93), "cyrillic": ("Канцтовари", 0.98)}
    XEROX = {"main": ("Kcepokc", 0.95), "latin": ("ek", 0.65), "cyrillic": ("Ксерокс", 0.84)}

    def test_look_alikes(self):
        scene = _ppocr.scene_scripts([self.SURE, self.XEROX])
        self.assertEqual(scene, {"cyrillic"})
        self.assertEqual(_ppocr.pick(self.XEROX, scene)[0], "Ксерокс")
        self.assertEqual(_ppocr.pick(self.XEROX)[0], "Kcepokc")                    # nothing else says the scene is Cyrillic

    def test_greek_does_not_read_a_cyrillic_photo(self):
        # UA0: "ювелірні" came back once as ΙΟΒΕΛΙΡΗΙ and put the photo in Greece
        r = {"main": ("IOBENIPHI", 0.80), "greek": ("ΙΟΒΕΛΙΡΗΙ", 0.892), "cyrillic": ("ЮВЕЛІРНІ", 0.65)}
        self.assertEqual(_ppocr.pick(r)[2], "greek")
        self.assertNotEqual(_ppocr.pick(r, {"cyrillic"})[2], "greek")
        self.assertEqual(_ppocr.pick(r, {"cyrillic", "greek"})[2], "greek")

    def test_latin_brands_stay_latin(self):
        self.assertEqual(_ppocr.pick({"main": ("RESTAURANT", 1.0)}, {"cyrillic"})[0], "RESTAURANT")
        self.assertEqual(_ppocr.pick({"latin": ("KINDER", 0.94), "cyrillic": ("KINDER", 0.92)}, {"cyrillic"})[0], "KINDER")
        self.assertEqual(_ppocr.pick({"main": ("OZON", 0.97), "cyrillic": ("ОZОN", 0.9)}, {"cyrillic"})[0], "OZON")


class Files(unittest.TestCase):
    def test_charset(self):
        yml = "PostProcess:\n  name: CTCLabelDecode\n  character_dict:\n  - '0'\n  - ''''\n  - \"\\\\\"\n  - \u3000\n  - é\nOther: 1\n"
        self.assertEqual(_ppocr.charset(yml), ["", "0", "'", "\\", "\u3000", "é", " "])

    def test_arabic_is_put_in_reading_order(self):
        self.assertEqual(_ppocr.pred_reverse("ةيلديص 24"), " 24صيدلية")
        self.assertEqual(_ppocr.pred_reverse("ةيلديص"), "صيدلية")

    def test_a_download_with_the_wrong_checksum_is_refused(self):
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", {"ORBIS_MODELS": d}), patch("_net.fetch_bytes", lambda *a, **k: b"junk"):
            with self.assertRaises(RuntimeError):
                _ppocr._fetch("det", "inference.onnx", _ppocr.MODELS["det"][1])
            self.assertEqual([p for p in Path(d).rglob("*") if p.is_file()], [])

    def test_every_recognizer_is_pinned(self):
        for key, (repo, onnx, yml) in _ppocr.MODELS.items():
            self.assertRegex(onnx, r"^[0-9a-f]{64}$")
            if key != "det":
                self.assertRegex(yml, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
