# /// script
# requires-python = ">=3.10"
# dependencies = ["pyarrow", "numpy"]
# ///
"""places.py offline: names, streets, phones and web sites read in one photo → the spot where they coincide."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import places  # noqa: E402

M = 1 / 110574           # degrees of latitude per metre


def table(rows):
    keys = ("name", "phones", "sites", "street", "locality", "country", "cat", "lat", "lon")
    filler = [{"name": f"Bar Relleno{i} Local{i % 7}", "lat": 38 + i * 0.01, "lon": -5.0, "street": f"Avenida Numero{i} 3"} for i in range(400)]
    return pa.table({k: [r.get(k, "" if k in ("phones", "sites") else None) for r in rows + filler] for k in keys},
                    schema=pa.schema([(k, pa.float64() if k in ("lat", "lon") else pa.string()) for k in keys]))


class Words(unittest.TestCase):
    def test_fold_drops_case_and_accents_in_every_alphabet(self):
        self.assertEqual(places.tokens("PANADERÍA Señor-Łódź"), ["panaderia", "senor", "lodz"])
        self.assertEqual(places.tokens("ΦΟΎΡΝΟΣ Βενέτης"), places.tokens("φουρνοσ ΒΕΝΕΤΗΣ"))
        self.assertEqual(places.tokens("Аптека №5"), ["аптека", "no5"])

    def test_scripts_without_spaces_become_pairs(self):
        self.assertEqual(places.tokens("中央薬局"), ["中央", "央薬", "薬局"])

    def test_one_wrong_letter_only(self):
        for a, b in (("farmacia", "farmcia"), ("farmacia", "tarmacia"), ("farmacia", "farmacai"), ("lopez", "lopezz")):
            self.assertTrue(places.near_word(a, b), (a, b))
        for a, b in (("farmacia", "fornacia"), ("lopez", "lapaz"), ("casa", "cosas")):
            self.assertFalse(places.near_word(a, b), (a, b))

    def test_phone_tail_ignores_country_code_and_trunk_zero(self):
        self.assertEqual(places.phone_tail("+34 976 12 34 56"), places.phone_tail("976-123-456"))
        self.assertTrue(places.phone_tail("+380981234567").endswith(places.phone_tail("098 123 45 67")))

    def test_host(self):
        for t in ("https://www.Foo.es/contacto?x=1", "foo.es", "info@foo.es", "http://foo.es:80"):
            self.assertEqual(places.host(t), "foo.es")


class Solve(unittest.TestCase):
    ROWS = [
        {"name": "Panadería Lahoz", "street": "Calle Mayor 5", "locality": "Zuera", "lat": 41.8700, "lon": -0.79},
        {"name": "Ferretería Sanz", "street": "Calle Mayor 9", "locality": "Zuera", "lat": 41.8700 + 60 * M, "lon": -0.79, "phones": "+34976680000"},
        {"name": "Panadería Lahoz", "street": "Gran Vía 1", "locality": "Huesca", "lat": 42.13, "lon": -0.41},
        {"name": "Ferretería Sanz", "street": "Calle Sol 2", "locality": "Soria", "lat": 41.76, "lon": -2.46},
        {"name": "Boutique Foo", "street": "Calle Luna 2", "locality": "Teruel", "lat": 40.34, "lon": -1.10, "sites": "https://www.foo.es/ http://otra.com"},
        {"name": "Not Foo", "street": "x", "locality": "Jaca", "lat": 42.57, "lon": -0.55, "sites": "https://barfoo.es"},
    ]

    def run_solve(self, texts=(), phones=(), domains=()):
        return places.verdicts(places.solve(table(self.ROWS), list(texts), list(phones), list(domains)))

    def test_two_names_together_beat_each_alone(self):
        s = self.run_solve(["PANADERIA LAHOZ", "FERRETERIA SANZ"])
        self.assertEqual(s[0]["matches"][0]["locality"], "Zuera")
        self.assertEqual(s[0]["verdict"], "strong")
        self.assertGreater(s[0]["score"], s[1]["score"])

    def test_one_repeated_name_is_only_a_lead(self):
        s = self.run_solve(["Panadería Lahoz"])
        self.assertEqual({x["matches"][0]["locality"] for x in s[:2]}, {"Zuera", "Huesca"})
        self.assertEqual({x["verdict"] for x in s}, {"lead"})

    def test_ocr_error_split_lines_and_glued_words(self):
        s = self.run_solve(["PANADERIA", "LAHQZ", "FERRETERIA SANZ"])
        self.assertEqual(s[0]["matches"][0]["locality"], "Zuera")

    def test_greek_capitals_read_as_latin(self):
        # GR_00a: ΕΝΟΙΚΙΑΖΟΝΤΑΙ came out as ENOIKIAZONTAI with confidence 1.00 from every model
        rows = [{"name": "ΒΑΤΟΜΟΥΡΟ Κήπος", "street": "x", "lat": 39.6, "lon": 22.4}]
        s = places.solve(table(rows), ["BATOMOYPO", "ΚΗΠΟΣ"], [], [])
        self.assertEqual(sorted(s[0]["matches"][0]["read"]), ["batomoypo", "κηποσ"])

    def test_phone_and_domain(self):
        s = self.run_solve(phones=["976 68 00 00"])
        self.assertEqual((s[0]["matches"][0]["name"], s[0]["verdict"]), ("Ferretería Sanz", "strong"))
        s = self.run_solve(domains=["www.foo.es"])
        self.assertEqual([x["matches"][0]["name"] for x in s], ["Boutique Foo"])        # not barfoo.es

    def test_landline_prefix_gives_the_area_when_the_business_is_missing(self):
        near = [{"name": f"N{i}", "phones": f"+3497612{i:04d}", "lat": 41.65 + i * 1e-3, "lon": -0.88} for i in range(30)]
        mobile = [{"name": f"M{i}", "phones": f"+34600{i:06d}", "lat": 36 + i * 0.2, "lon": -6 + i * 0.2} for i in range(30)]
        t = table(near + mobile)
        a = places.phone_area(t, "976 12 99 99")
        self.assertAlmostEqual(a["wgs"][0], 41.66, 1)
        self.assertEqual(places.phone_area(t, "+34 976 12 99 99")["wgs"], a["wgs"])
        self.assertIsNone(places.phone_area(t, "600 99 99 99"))                 # mobile numbers are everywhere
        self.assertIsNone(places.phone_area(t, "+33 1 45 38 12 34"))            # another country
        self.assertIsNone(places.phone_area(t, "12 99 99"))

    def test_town_on_a_sign_breaks_a_tie(self):
        rows = self.ROWS + [{"name": f"X{i}", "locality": "Huesca", "street": "x", "lat": 42.13, "lon": -0.41} for i in range(5)]
        s = places.solve(table(rows), ["Panadería Lahoz", "HUESCA"], [], [])
        self.assertEqual(s[0]["matches"][0]["locality"], "Huesca")

    def test_common_words_alone_find_nothing(self):
        self.assertEqual(self.run_solve(["BAR"]), [])

    def test_cache_gives_the_same_answer_and_keeps_areas_apart(self):
        with tempfile.TemporaryDirectory() as d:
            t = table(self.ROWS)
            base = Path(d) / "2026-12-16.0-ES"
            a = places.solve(t, ["Panadería Lahoz"], [], [], base=base)
            b = places.solve(t, ["Panadería Lahoz"], [], [], base=base)
            other = places.solve(table(self.ROWS[3:]), ["Panadería Lahoz"], [], [], base=Path(d) / "2026-12-16.0-FR")
            self.assertEqual(a, b)
            self.assertEqual(other, [])


class Input(unittest.TestCase):
    def test_wanted_blocks(self):
        idx = {"files": {"f": [[0, 9, 40, -5, 42, 0, "ES", "FR"], [1, 9, 50, 0, 52, 5, "NL", "NL"], [2, 9, 41, -1, 42, 0, None, None]]}}
        self.assertEqual(places.wanted(idx, "ES", None), {"f": [0, 2]})
        self.assertEqual(places.wanted(idx, None, [51, 1, 51.5, 2]), {"f": [1]})

    def test_reads_ocr_and_intake_files(self):
        items = [{"text": "Talleres Pérez", "conf": 0.95}, {"text": "Tel. 976 12 34 56", "conf": 0.95}, {"text": "www.perez.es", "conf": 0.9},
                 {"text": "ruido", "conf": 0.3}, {"text": "© 2026 Google", "conf": 0.9}]
        with tempfile.TemporaryDirectory() as d:
            for key in ("items", "ocr"):
                f = Path(d) / f"{key}.json"
                f.write_text(json.dumps({key: items}), encoding="utf-8")
                texts, phones, domains = places.from_ocr(f)
                self.assertNotIn("ruido", texts)
                self.assertNotIn("© 2026 Google", texts)
                self.assertEqual((phones, domains), (["976123456"], ["perez.es"]))


if __name__ == "__main__":
    unittest.main()
