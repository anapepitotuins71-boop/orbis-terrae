# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""listings.py offline, with rows recorded from Overture Places (tests/data/listings_recorded.json): the shop names opus6 could
not place (Livraria São Luiz, KRT) are found with the searched name required in the result, and a shop that is in no listing
(Disk Gás Nova Era) prints 'not found' instead of handing back the nearest 'Disk …'. Run: uv run skills/orbis-terrae/tests/test_listings.py"""
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import listings  # noqa: E402

REC = json.loads((Path(__file__).parent / "data" / "listings_recorded.json").read_text(encoding="utf-8"))


def run(argv, rows=None, geo=None):
    out, err = io.StringIO(), io.StringIO()
    fetch = lambda box, kw, rel=None: (rows or [], {"seconds": 0.1, "mb": 1.0, "release": "test"})   # noqa: E731
    with patch.object(listings, "fetch_overture", fetch), patch.object(listings, "geocode", geo or (lambda q, c=None, get=None: [])), \
            redirect_stdout(out), redirect_stderr(err):
        try:
            listings.main(argv)
            code = 0
        except SystemExit as e:
            code = e.code
    return out.getvalue(), err.getvalue(), code


class Names(unittest.TestCase):
    def test_every_word_must_start_a_word_of_the_name(self):
        self.assertTrue(listings.name_matches("Livraria São Luiz", "Livraria Sao Luiz"))        # accents fold
        self.assertTrue(listings.name_matches("livraria são luiz", "LIVRARIA SÃO LUIZ Ltda"))
        self.assertFalse(listings.name_matches("Livraria São Luiz", "Colégio Diocesano São Luiz"))
        self.assertFalse(listings.name_matches("Disk Gás Nova Era", "Madeireira Nova Era"))     # opus6 t03: the nearest 'Nova Era' is not it
        self.assertFalse(listings.name_matches("Luxx", "Luxembourg House"))
        self.assertTrue(listings.name_matches("KRT", "KRT Automotive"))
        self.assertFalse(listings.name_matches("Sol Salon", "Sola Salons"))                      # a short word stands alone (opus7 tanda5 t06)
        self.assertTrue(listings.name_matches("Sol Salon", "SOL Salon & Spa"))
        self.assertTrue(listings.name_matches("Livraria", "Livrarias Curitiba"))                # a long word may be a prefix

    def test_other_scripts_need_the_whole_name(self):
        self.assertTrue(listings.name_matches("小宅ふとん店", "小宅ふとん店"))
        self.assertFalse(listings.name_matches("小宅ふとん店", "小宅八幡神社"))                 # same surname, another place

    def test_prefilter_is_the_longest_word(self):
        self.assertEqual(listings.prefilter_word("Disk Gás Nova Era"), "disk")
        self.assertEqual(listings.prefilter_word("Livraria São Luiz"), "livraria")
        self.assertEqual(listings.prefilter_word("小宅ふとん店"), "小宅ふとん店")


class Addresses(unittest.TestCase):
    """opus6 t06 '74 LÊ DUẨN': the street exists in dozens of cities; a listing at that exact address makes the city a candidate."""
    ROWS = [{"name": "Ngọc Nail", "brand": None, "lat": 13.97, "lon": 108.01, "street": "74 Lê Duẩn", "locality": "Pleiku", "confidence": 0.8},
            {"name": "Adidas", "brand": None, "lat": 16.07, "lon": 108.21, "street": "74-76 Le Duan -", "locality": "Da Nang", "confidence": 0.9},
            {"name": "Crowne Plaza", "brand": None, "lat": 17.9, "lon": 102.6, "street": "Lê Duẩn 174", "locality": "Vientiane", "confidence": 0.9},
            {"name": "Hotel", "brand": None, "lat": 10.7, "lon": 106.7, "street": "8 Lê Duẩn", "locality": "Saigon", "confidence": 0.9}]

    def test_house_number_must_be_a_whole_token(self):
        self.assertTrue(listings.address_matches("74 Lê Duẩn", "74 Lê Duẩn"))
        self.assertTrue(listings.address_matches("74 Lê Duẩn", "74 Đường Lê Duẩn"))
        self.assertFalse(listings.address_matches("74 Lê Duẩn", "174 Lê Duẩn"))
        self.assertFalse(listings.address_matches("74 Lê Duẩn", "8 Lê Duẩn"))

    def test_rank_in_address_mode(self):
        exact, partial = listings.rank_rows("74 Lê Duẩn", self.ROWS, in_address=True)
        self.assertEqual(sorted(r["locality"] for r in exact), ["Da Nang", "Pleiku"])   # '74-76 Le Duan' is a range that holds 74: kept
        self.assertEqual(len(exact) + len(partial), 4)

    def test_sql_filters_the_street_line_not_the_name(self):
        sql, params = listings.build_query("r", (0, 0, 1, 1), "duan", in_address=True)
        self.assertIn("addresses[1].freeform", sql.split("WHERE")[1])
        self.assertEqual(len(params), 5)
        self.assertEqual(listings.prefilter_word("74 Lê Duẩn", numbers=True), "duan")


class Phones(unittest.TestCase):
    ROWS = [{"name": "Sol Salon", "brand": None, "lat": 33.9, "lon": -83.4, "street": "x", "locality": "Y", "phones": "+17066211202", "confidence": 0.9},
            {"name": "Other", "brand": None, "lat": 34.0, "lon": -83.5, "street": "x", "locality": "Z", "phones": "+17065550000 | +17066211209", "confidence": 0.9}]

    def test_the_last_seven_digits_must_be_in_a_listed_number(self):
        self.assertTrue(listings.phone_matches("706 621 1202", "+17066211202"))
        self.assertTrue(listings.phone_matches("(706) 621-1202", "+1 706-621-1202 | +1 706-555-0000"))
        self.assertFalse(listings.phone_matches("706 621 1202", "+17066211209"))
        self.assertFalse(listings.phone_matches("12", "+17066211202"))                       # too few digits to mean anything
        self.assertFalse(listings.phone_matches("24310 33230", "+302101033230"))                # same last 7 digits, another area code
        self.assertTrue(listings.phone_matches("24310 33230", "+30 2431 033230"))

    def test_rank_in_phone_mode_and_sql_filters_digits(self):
        exact, partial = listings.rank_rows("706 621 1202", self.ROWS, in_phone=True)
        self.assertEqual([r["name"] for r in exact], ["Sol Salon"])
        self.assertEqual(len(partial), 1)
        sql, params = listings.build_query("r", (0, 0, 1, 1), "6211202", in_phone=True)
        self.assertIn("array_to_string", sql.split("WHERE")[1])
        self.assertEqual(len(params), 5)


class Boxes(unittest.TestCase):
    def test_near_box_is_centred(self):
        w, s, e, n = listings.bbox_near(-24.56, 149.98, 60)
        self.assertAlmostEqual((w + e) / 2, 149.98, 6)
        self.assertAlmostEqual((s + n) / 2, -24.56, 6)
        self.assertAlmostEqual(n - s, 120 / 110.574, 3)

    def test_bad_bbox_is_refused(self):
        for bad in ("1,2,3", "10,0,5,1", "a,b,c,d", "0,0,200,10"):
            with self.assertRaises(SystemExit):
                listings.parse_bbox(bad)

    def test_pad_box_has_a_floor_and_a_ceiling(self):
        w, s, e, n = listings.pad_box((10.0, 5.0, 10.01, 5.01))
        self.assertGreaterEqual(e - w, 0.2 - 1e-9)
        w, s, e, n = listings.pad_box((0, 0, 20, 20))
        self.assertLessEqual(e - w, 3.0 + 1e-9)

    def test_query_is_parameterised_and_filters_on_the_box(self):
        sql, params = listings.build_query("2026-12-16.0", (1.0, 2.0, 3.0, 4.0), "x'; drop table t; --")
        self.assertNotIn("drop table", sql)
        self.assertIn("bbox.xmin BETWEEN ? AND ?", sql)
        self.assertEqual(params[:4], [1.0, 3.0, 2.0, 4.0])
        self.assertIn("release/2026-12-16.0/theme=places", sql)


class Ranking(unittest.TestCase):
    def test_livraria_exact_hits_first_by_confidence_and_duplicates_dropped(self):
        exact, partial = listings.rank_rows("Livraria São Luiz", REC["livraria_ponta_grossa"])
        self.assertEqual([round(r["lat"], 5) for r in exact], [-25.09305, -25.09334])          # the repeated row within 100 m is dropped
        self.assertEqual(sorted(r["name"] for r in partial), ["Colégio Diocesano São Luiz", "Verbo Livraria"])

    def test_a_shop_in_no_listing_has_no_exact_hit(self):
        exact, partial = listings.rank_rows("Disk Gás Nova Era", REC["disk_gas_mato_grosso"])
        self.assertEqual(exact, [])
        self.assertEqual(len(partial), 3)

    def test_min_confidence(self):
        exact, _ = listings.rank_rows("Livraria São Luiz", REC["livraria_ponta_grossa"], min_conf=0.9)
        self.assertEqual(len(exact), 1)


class Cli(unittest.TestCase):
    def test_place_search_writes_the_points_in_poi_format(self):
        geo = lambda q, c=None, get=None: [{"name": "Ponta Grossa, PR", "lat": -25.09, "lon": -50.16, "box": (-50.45, -25.38, -49.68, -24.89)}]   # noqa: E731
        with tempfile.TemporaryDirectory() as d:
            o = Path(d) / "pois.json"
            out, _, code = run(["Livraria São Luiz", "--place", "Ponta Grossa, Brazil", "--out", str(o)], REC["livraria_ponta_grossa"], geo)
            pts = json.loads(o.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(len(pts), 2)
        self.assertEqual(list(pts.values())[0], [-25.09305, -50.16008])
        self.assertIn("All 2 places are candidates", out)

    def test_category_cuts_homonyms(self):
        # opus7 tanda8 t03: 36 'Da Vinci' in Greece; the sign read 'ΙΤΑΛΙΚΟ ΕΣΤΙΑΤΟΡΙΟ' (Italian restaurant)
        rows = [{"name": "Da Vinci", "brand": None, "lat": 39.557, "lon": 21.766, "street": "Diakou 49", "locality": "Trikala", "confidence": 0.9, "category": "restaurant"},
                {"name": "Da Vinci", "brand": None, "lat": 37.976, "lon": 23.727, "street": "Adrianou 50", "locality": "Athens", "confidence": 0.9, "category": "casual_eatery"},
                {"name": "Da Vinci", "brand": None, "lat": 40.630, "lon": 22.952, "street": "Sintrivaniou 4", "locality": "Thessaloniki", "confidence": 0.9, "category": "educational_service"},
                {"name": "Da Vinci's Pub", "brand": None, "lat": 41.715, "lon": 21.770, "street": "Gjorev 99", "locality": "Veles", "confidence": 0.9, "category": "bar"}]
        geo = lambda q, c=None, get=None: [{"name": "Greece", "lat": 39.0, "lon": 22.0, "box": (19.3, 34.8, 28.3, 41.8)}]   # noqa: E731
        out, _, code = run(["Da Vinci", "--place", "Greece", "--category", "restaurant|eatery"], rows, geo)
        self.assertEqual(code, 0)
        self.assertIn("2 of 4 kept", out)
        self.assertIn("Trikala", out)
        self.assertNotIn("Veles", out)
        out, _, _ = run(["Da Vinci", "--place", "Greece"], rows, geo)
        self.assertIn("Veles", out)                                    # without --category nothing is dropped

    def test_a_truncated_list_says_so(self):
        # opus7 tanda9 t06: 63 'Forno Antico' places, 20 written, and the tool said "All 20 places are candidates"
        rows = [{"name": "Forno Antico", "brand": None, "lat": 37 + i / 100, "lon": 14.0, "street": f"Via {i}", "locality": "X", "confidence": 0.9} for i in range(5)]
        geo = lambda q, c=None, get=None: [{"name": "Sicilia", "lat": 37.5, "lon": 14.0, "box": (12.3, 36.6, 15.7, 38.3)}]   # noqa: E731
        out, _, code = run(["Forno Antico", "--place", "Sicily, Italy", "--limit", "3"], rows, geo)
        self.assertEqual(code, 0)
        self.assertIn("WARNING: 5 places match but only the first 3", out)
        self.assertNotIn("All 3 places", out)
        out, _, _ = run(["Forno Antico", "--place", "Sicily, Italy", "--limit", "10"], rows, geo)
        self.assertNotIn("WARNING", out)
        self.assertIn("All 5 places are candidates", out)

    def test_not_found_says_what_to_do_next_and_writes_nothing_misleading(self):
        with tempfile.TemporaryDirectory() as d:
            o = Path(d) / "pois.json"
            out, _, _ = run(["Disk Gás Nova Era", "--bbox", "-57.4,-14.2,-54.4,-11.2", "--out", str(o)], REC["disk_gas_mato_grosso"])
            pts = json.loads(o.read_text(encoding="utf-8"))
        self.assertEqual(pts, {})
        self.assertIn("not found in Overture Places", out)
        self.assertIn("--address", out)
        self.assertIn("Not named 'Disk Gás Nova Era' in full", out)

    def test_partial_flag_writes_the_partial_hits(self):
        with tempfile.TemporaryDirectory() as d:
            o = Path(d) / "p.json"
            run(["Disk Gás Nova Era", "--bbox", "-57.4,-14.2,-54.4,-11.2", "--partial", "--out", str(o)], REC["disk_gas_mato_grosso"])
            self.assertEqual(len(json.loads(o.read_text(encoding="utf-8"))), 3)

    def test_a_search_needs_a_place_and_refuses_a_continent(self):
        _, _, code = run(["KRT"], REC["krt_queensland"])
        self.assertNotEqual(code, 0)
        _, _, code = run(["KRT", "--bbox", "100,-40,160,0"], REC["krt_queensland"])
        self.assertNotEqual(code, 0)
        _, _, code = run(["KRT", "--bbox", "100,-40,160,0", "--world"], REC["krt_queensland"])
        self.assertEqual(code, 0)

    def test_krt_found_with_a_near_box(self):
        out, _, code = run(["KRT", "--near", "-24.56,149.98", "--radius-km", "60"], REC["krt_queensland"])
        self.assertEqual(code, 0)
        self.assertIn("KRT Automotive", out)
        self.assertIn("-24.563654,149.976410", out)

    def test_address_mode_geocodes_a_street(self):
        geo = lambda q, c=None, get=None: [{"name": REC["address_araputanga"][0]["name"], "lat": -15.471743, "lon": -58.349303, "box": None}]   # noqa: E731
        out, _, code = run(["--address", "Avenida Marechal Rondon 648, Araputanga"], None, geo)
        self.assertEqual(code, 0)
        self.assertIn("-15.471743,-58.349303", out)


class Places(unittest.TestCase):
    def test_a_town_beats_a_street_of_the_same_name(self):
        # opus7 tanda2 t03: --place "Foldal, Norway" boxed a street called Foldal in Trondheim, 200 km from the village
        street = {"name": "Foldal, Lerkendal, Trondheim", "lat": 63.39, "lon": 10.42, "box": (10.41, 63.38, 10.43, 63.40), "category": "highway"}
        town = {"name": "Foldal, Alvdal, Innlandet", "lat": 62.1, "lon": 9.99, "box": (9.9, 62.0, 10.1, 62.2), "category": "boundary"}
        seen = []
        def fetch(box, kw, rel=None):
            seen.append(box)
            return [], {"seconds": 0, "mb": 0, "release": "t"}
        with patch.object(listings, "fetch_overture", fetch), patch.object(listings, "geocode", lambda q, c=None, get=None: [street, town]), \
                redirect_stdout(io.StringIO()):
            listings.main(["Foldal Fjellstue", "--place", "Foldal, Norway"])
        self.assertLess(seen[0][1], 62.3)                   # the box is around the village, not Trondheim
        self.assertGreater(seen[0][3], 62.0)


class Services(unittest.TestCase):
    def test_geocode_falls_back_to_photon_when_nominatim_is_empty(self):
        calls = []
        def get(url, timeout=40):
            calls.append(url)
            if "nominatim" in url:
                return []
            return {"features": [{"geometry": {"coordinates": [-58.35, -15.47]},
                                  "properties": {"name": "Avenida Marechal Rondon", "city": "Araputanga", "country": "Brasil",
                                                 "extent": [-58.36, -15.46, -58.34, -15.48]}}]}
        g = listings.geocode("Avenida Marechal Rondon, Araputanga", "br", get=get)
        self.assertEqual(len(calls), 2)
        self.assertEqual((g[0]["lat"], g[0]["lon"]), (-15.47, -58.35))
        self.assertEqual(g[0]["box"], (-58.36, -15.48, -58.34, -15.46))

    def test_newest_release_is_read_from_the_bucket_listing(self):
        xml = (b"<ListBucketResult><CommonPrefixes><Prefix>release/2026-10-21.0/</Prefix></CommonPrefixes>"
               b"<CommonPrefixes><Prefix>release/2026-12-16.0/</Prefix></CommonPrefixes></ListBucketResult>")
        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return xml
        with patch.dict("os.environ", {}, clear=False), patch.object(listings.urllib.request, "urlopen", lambda *a, **k: R()):
            import os
            os.environ.pop("ORBIS_OVERTURE_RELEASE", None)
            self.assertEqual(listings.latest_release(), "2026-12-16.0")

    def test_schema_drift_retries_with_core_columns(self):
        # a column renamed between releases must not kill the search (categories -> basic_category in 2026)
        class Binder(Exception):
            pass
        class Cur:
            description = [("name",), ("brand",), ("lat",), ("lon",), ("street",), ("locality",), ("country",), ("confidence",)]
            def fetchall(self): return [("KRT Automotive", None, -24.5, 149.9, "x", "Moura", "AU", 0.8)]
        class Con:
            n = 0
            def execute(self, sql, params=None):
                if params is None:
                    return self
                Con.n += 1
                if "basic_category" in sql:
                    raise Binder("Binder Error: Referenced column basic_category not found")
                return Cur()
        fake = types.SimpleNamespace(connect=lambda: Con(), BinderException=Binder)
        with patch.dict(sys.modules, {"duckdb": fake}), redirect_stderr(io.StringIO()):
            rows, cost = listings.fetch_overture((149, -25, 150, -24), "KRT", release="2026-12-16.0")
        self.assertEqual(Con.n, 2)
        self.assertEqual(rows[0]["name"], "KRT Automotive")


if __name__ == "__main__":
    unittest.main()
