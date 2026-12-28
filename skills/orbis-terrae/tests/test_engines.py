# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "pillow-heif"]
# ///
"""engines.py offline: the catalogue is coherent, links are built only from confirmed formats, and each photo source is read as its
documentation describes it. A source that fails is never reported as "no photos"."""
import io
import json
import os
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import engines  # noqa: E402
import revimg  # noqa: E402

AT = (42.8806, -8.5446)
WHEN = datetime(2024, 6, 6, 18, 30, tzinfo=timezone(timedelta(hours=2)))


class Catalogue(unittest.TestCase):
    data = engines.catalog()

    def test_entries_are_complete_and_unique(self):
        rows, meta = self.data["engines"], self.data["_meta"]
        self.assertEqual(len({e["id"] for e in rows}), len(rows))
        for e in rows:
            with self.subTest(e["id"]):
                self.assertTrue(e["name"] and e["need"] and e["use"])
                self.assertIn(e["access"], meta["access"])
                self.assertIn(e["basis"], meta["basis"])
                self.assertTrue(e.get("url", "").startswith("https://") or e["access"] == "local")
                self.assertEqual(e["access"] == "key", "env" in e)
                if e["access"] in ("keyless", "key", "local") and e["basis"] != "home":
                    self.assertTrue(e.get("run"), "a script must reach it")

    def test_a_link_without_confirmed_format_is_not_invented(self):
        for e in self.data["engines"]:
            if e["basis"] == "home":
                self.assertNotIn("link", e, e["id"])

    def test_scripts_named_in_run_exist(self):
        for e in self.data["engines"]:
            for script in re.findall(r"\b([a-z_]+\.py)\b", e.get("run", "")):
                self.assertTrue((ROOT / "scripts" / script).exists(), f"{e['id']}: {script}")

    def test_groups_name_real_needs(self):
        needs = {e["need"] for e in self.data["engines"]}
        for members in self.data["_meta"]["groups"].values():
            self.assertLessEqual(set(members), needs)

    def test_every_link_can_be_filled(self):
        for e in self.data["engines"]:
            if e.get("link"):
                url, _ = engines.link_for(e, AT, WHEN, heading=90, query="Praça Maior")
                self.assertNotRegex(url, r"[{} ]", e["id"])


class Links(unittest.TestCase):
    by_id = {e["id"]: e for e in engines.catalog()["engines"]}

    def test_shademap_link(self):
        # same shape as a link published by its users: shademap.app/@40.13774,-4.04011,7.6701z,1767717458444t,0b,0p,0m
        url, note = engines.link_for(self.by_id["shademap"], AT, WHEN)
        self.assertEqual(url, "https://shademap.app/@42.880600,-8.544600,17z,1717691400000t,0b,0p,0m")
        self.assertEqual(note, "")

    def test_a_shadow_link_needs_the_time(self):
        url, note = engines.link_for(self.by_id["shademap"], AT)
        self.assertEqual(url, "https://shademap.app/")
        self.assertIn("--time", note)

    def test_suncalc_uses_local_time_and_photo_ephemeris_utc(self):
        self.assertIn("/2024.06.06/18:30/", engines.link_for(self.by_id["suncalc"], AT, WHEN)[0])
        self.assertIn("2024-06-06T16%3A30", engines.link_for(self.by_id["photoephemeris"], AT, WHEN)[0])

    def test_unknown_heading_is_said(self):
        self.assertIn("north", engines.link_for(self.by_id["gsv"], AT)[1])

    def test_country_filter_keeps_worldwide_engines(self):
        ids = {e["id"] for e in engines.select(engines.catalog()["engines"], country="es")}
        self.assertIn("pnoa", ids)
        self.assertIn("gsv", ids)
        self.assertNotIn("kakao", ids)


COMMONS = [{"continue": {"iistart": "x", "continue": "||"}, "query": {"pages": [
    {"pageid": 1, "title": "File:Obradoiro.jpg", "coordinates": [{"lat": 42.8807, "lon": -8.5447}]},
    {"pageid": 2, "title": "File:Audio.ogg", "coordinates": [{"lat": 42.8807, "lon": -8.5447}], "imageinfo": [{"mime": "audio/ogg"}]}]}},
    {"query": {"pages": [{"pageid": 1, "title": "File:Obradoiro.jpg", "imageinfo": [{
        "mime": "image/jpeg", "thumburl": "https://upload/1.jpg", "descriptionurl": "https://commons/1",
        "extmetadata": {"DateTimeOriginal": {"value": "<time>2013-10-16</time>"}}}]}]}}]
PANORAMAX = {"features": [{"id": "p1", "geometry": {"coordinates": [-8.5446, 42.8806]},
                           "properties": {"view:azimuth": 120, "datetime": "2024-02-01T10:00:00Z", "pers:interior_orientation": {"field_of_view": 360}},
                           "assets": {"hd": {"href": "hd", "roles": ["data"]}, "thumb": {"href": "t", "roles": ["thumbnail"]}}}]}
PASTVU = {"result": {"photos": [{"cid": 7, "file": "a/b/c.jpg", "geo": [42.8806, -8.5446], "dir": "sw", "title": "Plaza", "year": 1925, "year2": 1930}]}}


class Photos(unittest.TestCase):
    def around(self, reply, source, radius=300, env=None):
        urls, replies = [], list(reply) if isinstance(reply, list) else [reply]

        def get(url, proxy):
            urls.append(url)
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with patch.dict(os.environ, env or {}):
            rows, status = engines.photos_around(AT, radius, [source], 50, None, get)
        return rows, status, urls

    def test_commons_joins_the_batches_and_drops_what_is_not_a_picture(self):
        rows, _, urls = self.around(COMMONS, "commons")
        self.assertEqual(len(urls), 2)
        self.assertIn("iistart=x", urls[1])
        self.assertEqual([(r["title"], r["date"], r["page"]) for r in rows], [("Obradoiro.jpg", "2013-10-16", "https://commons/1")])

    def test_panoramax(self):
        rows, _, urls = self.around(PANORAMAX, "panoramax")
        self.assertEqual((rows[0]["heading"], rows[0]["thumb"], rows[0]["title"]), (120, "t", "360° panorama"))
        w, s, e, n = map(float, parse_qs(urlparse(urls[0]).query)["bbox"][0].split(","))
        self.assertTrue(w < AT[1] < e and s < AT[0] < n)

    def test_pastvu_years_and_direction(self):
        rows, _, _ = self.around(PASTVU, "pastvu")
        self.assertEqual((rows[0]["date"], rows[0]["heading"]), ("1925-1930", 225))

    def test_pastvu_error_with_http_200_is_a_failure(self):
        rows, status, _ = self.around({"code": "BAD_PARAMS"}, "pastvu")
        self.assertEqual(rows, [])
        self.assertIn("FAILED", status["pastvu"])

    def test_mapillary_position_and_date(self):
        reply = {"data": [{"id": 5, "geometry": {"coordinates": [-8.5446, 42.8806]}, "compass_angle": 10.0, "captured_at": 1717691400000}]}
        rows, _, _ = self.around(reply, "mapillary", env={"MAPILLARY_TOKEN": "secret"})
        self.assertEqual((rows[0]["heading"], rows[0]["date"]), (10.0, "2024-06-06"))

    def test_without_its_key_a_source_is_skipped_not_empty(self):
        with patch.dict(os.environ):
            os.environ.pop("FLICKR_API_KEY", None)
            _, status = engines.photos_around(AT, 300, ["flickr"], 50, None, lambda *a: self.fail("asked without a key"))
        self.assertIn("skipped", status["flickr"])

    def test_a_failure_is_not_zero_photos_and_does_not_show_the_key(self):
        rows, status, _ = self.around([RuntimeError("bad request access_token=secret")], "mapillary", env={"MAPILLARY_TOKEN": "secret"})
        self.assertIn("FAILED, not searched", status["mapillary"])
        self.assertIn("<MAPILLARY_TOKEN>", status["mapillary"])
        self.assertNotIn("secret", status["mapillary"])

    def test_corners_of_the_box_are_outside_the_radius(self):
        far = json.loads(json.dumps(PANORAMAX))
        far["features"][0]["geometry"]["coordinates"] = [-8.5446 + 0.0035, 42.8806 + 0.0026]
        self.assertEqual(self.around(far, "panoramax")[0], [])

    def test_the_command_fails_when_nothing_answered(self):
        with patch.object(engines, "photos_around", lambda *a: ([], {"commons": "FAILED, not searched: x"})), \
                patch.object(sys, "argv", ["engines.py", "photos", "--at", "42.88,-8.54"]), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as e:
                engines.main()
        self.assertIn("nothing was searched", str(e.exception.code))


class Dates(unittest.TestCase):
    def test_old_and_recent_weather_come_from_the_service_that_has_them(self):
        today = date(2026, 12, 28)
        self.assertIn("archive-api.open-meteo.com", engines.weather_url(AT, date(2024, 6, 6), None, today))
        self.assertIn("//api.open-meteo.com", engines.weather_url(AT, date(2026, 12, 25), None, today))

    def test_summer_hours_asked_in_winter_are_put_right(self):
        # seen on 2026-12-28: a day of May in Paris came with utc_offset_seconds 3600 (GMT+1), when its clocks showed GMT+2
        times = [(datetime(2024, 6, 5) + timedelta(hours=i)).isoformat(timespec="minutes") for i in range(72)]
        hourly = {k: [0.0] * 72 for k in engines.HOURLY.split(",")} | {"time": times}
        hourly["cloud_cover"][times.index("2024-06-06T17:00")] = 95
        seen = []
        res = engines.weather(AT, date(2024, 6, 6), None, None, lambda u, p: seen.append(u) or {
            "timezone": "Europe/Madrid", "utc_offset_seconds": 3600, "hourly": hourly}, date(2026, 12, 28))
        self.assertEqual([h["time"] for h in res["hours"] if h["cloud_pct"]], ["2024-06-06T18:00+02:00"])
        self.assertEqual((len(res["hours"]), res["hours"][0]["time"]), (24, "2024-06-06T00:00+02:00"))
        self.assertIn("start_date=2024-06-05", seen[0])
        self.assertEqual(engines.sky_word(95), "overcast")

    def test_weather_service_error(self):
        with self.assertRaises(RuntimeError):
            engines.weather(AT, date(2024, 6, 6), None, None, lambda u, p: {"error": True, "reason": "x"}, date(2026, 12, 28))

    def test_scenes_least_cloudy_first_and_unknown_cloud_last(self):
        def f(i, cloud):
            return {"id": i, "properties": {"datetime": f"2024-01-0{i}T11:00:00Z", "eo:cloud_cover": cloud}, "assets": {"thumbnail": {"href": f"t{i}"}}}
        rows, more = engines.scenes(AT, date(2024, 1, 1), date(2024, 1, 9), None, lambda u, p: {"features": [f(1, 80.0), f(2, None), f(3, 2.5)]})
        self.assertEqual([r["id"] for r in rows], [3, 1, 2])
        self.assertFalse(more)


class Service(unittest.TestCase):
    def ask(self, *replies):
        left = list(replies)
        with patch.object(engines.time, "sleep", lambda s: None):
            return engines._json("u", None, lambda url, proxy: left.pop(0))

    def test_the_reason_of_a_refusal_is_told(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 429: Daily API request limit exceeded"):
            self.ask((429, b'{"error":true,"reason":"Daily API request limit exceeded. Please try again tomorrow."}'))
        with self.assertRaisesRegex(RuntimeError, "HTTP 200: Sorry"):
            self.ask((200, b"<html><body>Sorry</body></html>"))

    def test_a_busy_server_is_asked_once_more(self):
        self.assertEqual(self.ask((429, b"Too many requests"), (200, b'{"a": 1}')), {"a": 1})
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            self.ask((503, b"busy"), (503, b"busy"), (200, b"{}"))


class Arguments(unittest.TestCase):
    def error(self, *argv):
        err = io.StringIO()
        with patch.object(sys, "argv", ["engines.py", *argv]), redirect_stderr(err), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as e:
                engines.main()
        self.assertEqual(e.exception.code, 2)
        return err.getvalue()

    def test_bad_values_name_the_option(self):
        self.assertIn("--at", self.error("photos", "--at", "42.88"))
        self.assertIn("out of range", self.error("photos", "--at", "-98.5,42.0"))
        self.assertIn("--dates", self.error("scenes", "--at", "42,-8", "--dates", "2024-03-01:2024-01-01"))
        self.assertIn("--need", self.error("list", "--need", "shadow"))
        self.assertIn("--hours", self.error("weather", "--at", "42,-8", "--date", "2024-01-01", "--hours", "20:9"))


class OffTopic(unittest.TestCase):
    """Bing gives automated browsers filler. These titles are what it answered on 2026-12-28."""

    def test_filler_is_recognised(self):
        links = [{"title": "Salmon shark | Washington Department of Fish & Wildlife", "url": "https://wdfw.wa.gov/salmon-shark"},
                 {"title": "Park Plaza Shahdara, New Delhi", "url": "https://www.booking.com/hotel/in/park-plaza"}]
        self.assertTrue(revimg.off_topic("Plaza Mayor Salamanca", links))

    def test_real_results_are_kept(self):
        self.assertFalse(revimg.off_topic("Plaza Mayor Salamanca", [{"title": "La Plaza Mayor de Salamanca", "url": "https://x"}]))
        self.assertFalse(revimg.off_topic("praça maior fachada", [{"title": "Fachada da Praca Maior", "url": "https://x"}]))
        self.assertFalse(revimg.off_topic("Kcepokc", [{"title": "x", "url": "https://kcepokc.ru"}]))

    def test_no_results_is_another_thing(self):
        self.assertFalse(revimg.off_topic("Plaza Mayor", []))


if __name__ == "__main__":
    unittest.main()
