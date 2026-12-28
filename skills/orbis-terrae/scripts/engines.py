#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Catalogue of search engines and map services for locating and dating photos, with the ones that need no key queried directly.

  list      which engine to use for what: reverse-image, keyword-images, ai-geolocate, shadows, night, weather, tides, traffic, street-view,
            ground-photos, satellite, satellite-dates, webcams, skyline, map-search, old-photos, reference. `--need when` joins the ones that tell
            the date and the hour
  links     the engines opened at a candidate point, and at the time of the photo when you give it (ShadeMap, SunCalc, Street View, Wayback ...)
  photos    geotagged photos around a point: Wikimedia Commons, Panoramax, PastVu; Mapillary and Flickr with a free key in the environment
  scenes    Sentinel-2 images of a point by date, least cloudy first (10 m per pixel: snow, floods, crops, big works)
  day       what the sky over a point looked like that day (NASA daily image)
  weather   cloud, rain, snow and temperature hour by hour on a date: does the date fit the sky in the photo?

The catalogue is data/engines.json: each entry says how it is reached (access) and how its link was confirmed (basis). An entry whose
link format nobody confirmed opens the home page instead of a made-up address.
A source that fails is reported as failed: that is not the same as "no photos there". Weather and photos test a candidate, they never prove one.
Requests carry only the point, the dates and the key; the photo is not sent anywhere.

Examples:
  engines.py list --need when                      # at what time was it taken
  engines.py list --country es --access keyless
  engines.py links --at 42.8806,-8.5446 --time 2024-06-06T18:30 --tz Europe/Madrid --heading 90 --need shadows,street-view
  engines.py photos --at 42.8806,-8.5446 --radius 300 --out photos.json --dir photos/      # then match.py rank --images photos/
  engines.py scenes --at 42.8806,-8.5446 --dates 2024-01-01:2024-03-31 --out scenes.json
  engines.py day --at 42.8806,-8.5446 --date 2024-06-06 --out day.jpg
  engines.py weather --at 42.8806,-8.5446 --date 2024-06-06 --hours 9:20
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
from _net import PROXY_HELP, curl_args, fetch_bytes  # noqa: E402
import geo  # noqa: E402
import sun  # noqa: E402

CATALOG = Path(__file__).resolve().parent.parent / "data" / "engines.json"
UA = "orbis-terrae (+https://github.com/Oldcircle/orbis-terrae)"
PHOTO_LIMIT = 100
RETRY_S = 6
ARCHIVE_LAG_DAYS = 10          # the reanalysis archive runs about five days behind; newer dates come from the forecast service, which keeps them
COMMONS_MAX_M = 10000
FLICKR_MAX_KM = 32


def catalog() -> dict:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- list and links

def select(rows: list[dict], needs: list[str] | None = None, country: str | None = None, access: list[str] | None = None) -> list[dict]:
    """Engines for those needs. One that only covers some countries is left out when the photo is known to be in another."""
    cc = (country or "").lower()
    return [e for e in rows
            if (not needs or e["need"] in needs)
            and (not access or e["access"] in access)
            and (not cc or not e.get("countries") or cc in e["countries"])]


def link_for(engine: dict, at: tuple[float, float] | None, when: datetime | None = None, zoom: int = 17, heading: float | None = None,
             query: str | None = None) -> tuple[str, str]:
    """(address, note). The home page when the link needs something that was not given, or when no link format is confirmed."""
    template = engine.get("link")
    if not template:
        return engine.get("url", ""), "home page: go to the point by hand"
    fields = set(re.findall(r"{(\w+)}", template))
    if "q" in fields and not query:
        return engine.get("url", ""), "give --query for a direct link"
    if fields & {"lat", "lon"} and at is None:
        return engine.get("url", ""), "give --at for a direct link"
    if engine.get("needs_time") and when is None:
        return engine.get("url", ""), "give --time for a direct link"
    values = {"q": quote(query or ""), "z": zoom}
    if at is not None:
        values |= {"lat": f"{at[0]:.6f}", "lon": f"{at[1]:.6f}"}
    if when is not None:
        values |= {"ms": round(when.timestamp() * 1000), "date": f"{when:%Y-%m-%d}", "dotdate": f"{when:%Y.%m.%d}", "hm": f"{when:%H:%M}",
                   "utc": quote(f"{when.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%S.000Z}")}
    note = ""
    if "hdg" in fields:
        values["hdg"] = round(heading or 0) % 360
        note = "" if heading is not None else "heading not given: opens facing north"
    return template.format(**values), note


def cmd_list(args) -> None:
    data = catalog()
    rows = select(data["engines"], args.need, args.country, args.access)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    if not rows:
        sys.exit("No engine matches those filters. `engines.py list` shows all of them.")
    for need in dict.fromkeys(e["need"] for e in rows):
        print(f"\n## {need}")
        for e in (e for e in rows if e["need"] == need):
            only = f" [{', '.join(e['countries'])}]" if e.get("countries") else ""
            key = f" ({e['env']}: {'set' if os.environ.get(e['env']) else 'not set'})" if e.get("env") else ""
            print(f"- {e['name']}{only} · {e['access']}{key} · {e['use']}")
            if e.get("limits"):
                print(f"    limits: {e['limits']}")
            print(f"    {e['run'] if e.get('run') else e['url']}")
    print(f"\n{len(rows)} engines, checked {data['_meta']['checked']}.")


def cmd_links(args) -> None:
    when = sun._local_time(args.time, args.tz) if args.time else None
    if when is not None and not args.tz and not re.search(r"(Z|[+-]\d\d:?\d\d)$", args.time):
        print("Warning: --time has no UTC offset and there is no --tz: read as UTC. Shadows will be wrong if it is local time.", file=sys.stderr)
    rows = []
    for e in select(catalog()["engines"], args.need, args.country):
        url, note = link_for(e, args.at, when, args.zoom, args.heading, args.query)
        if e.get("link") or (args.all and url):
            rows.append({"id": e["id"], "name": e["name"], "need": e["need"], "access": e["access"], "basis": e["basis"], "url": url, "note": note})
    for need in dict.fromkeys(r["need"] for r in rows):
        print(f"\n## {need}")
        for r in (r for r in rows if r["need"] == need):
            print(f"- {r['name']}: {r['url']}" + (f"  ({r['note']})" if r["note"] else ""))
    if args.out:
        args.out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {args.out}")


# ---------------------------------------------------------------- photos around a point

def _fetch(url: str, proxy: str | None, timeout: int = 40) -> tuple[int, bytes]:
    """(HTTP status, body). The body of an error is kept: it says why (daily limit, wrong date ...)."""
    cmd = ["curl", "-q", "-sSL", "--max-time", str(timeout), "-A", UA, "-w", "\n%{http_code}", *curl_args(proxy), url]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
    if r.returncode:
        raise RuntimeError(f"no connection (curl exit {r.returncode}); run doctor.py --network")
    body, _, code = r.stdout.rpartition(b"\n")
    return int(code), body


def _json(url: str, proxy: str | None, fetch=_fetch):
    code, body = fetch(url, proxy)
    if (code == 429 and b"aily" not in body) or code in (502, 503, 504):        # busy: once more; a daily limit won't lift in seconds
        time.sleep(RETRY_S)
        code, body = fetch(url, proxy)
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if code >= 400 or data is None:
        reason = (data.get("reason") or data.get("message") or data.get("error")) if isinstance(data, dict) else None
        raise RuntimeError(f"HTTP {code}: {str(reason or _strip(body.decode('utf-8', 'replace')))[:160]}")
    return data


def _box(at: tuple[float, float], radius: float) -> str:
    """west,south,east,north around the point."""
    lat, lon = at
    dlat = radius / 111320
    dlon = radius / (111320 * max(0.01, math.cos(math.radians(lat))))
    return f"{lon - dlon:.6f},{lat - dlat:.6f},{lon + dlon:.6f},{lat + dlat:.6f}"


def _strip(html: str | None) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html or "").split())


def commons(at, radius, limit, proxy, get=_json) -> list[dict]:
    q = {"action": "query", "generator": "geosearch", "ggscoord": f"{at[0]}|{at[1]}", "ggsradius": int(min(max(radius, 10), COMMONS_MAX_M)),
         "ggsnamespace": 6, "ggslimit": limit, "prop": "imageinfo|coordinates", "iiprop": "url|extmetadata|mime", "iiurlwidth": 640,
         "iiextmetadatafilter": "DateTimeOriginal|ImageDescription", "colimit": "max", "format": "json", "formatversion": 2}
    out, pages, more = [], {}, {}
    for _ in range(8):                                       # details come in batches of 50: without the rest, photos had no date and no page
        data = get("https://commons.wikimedia.org/w/api.php?" + urlencode(q | more), proxy)
        if data.get("error"):
            raise RuntimeError(f"Commons error: {data['error'].get('info')}")
        for page in (data.get("query") or {}).get("pages", []):
            pages[page["pageid"]] = pages.get(page["pageid"], {}) | page
        more = data.get("continue")
        if not more:
            break
    for page in pages.values():
        info, pos = (page.get("imageinfo") or [{}])[0], (page.get("coordinates") or [{}])[0]
        if "lat" not in pos or not info.get("mime", "image/").startswith("image/"):
            continue
        meta = info.get("extmetadata") or {}
        out.append({"id": str(page["pageid"]), "lat": pos["lat"], "lon": pos["lon"], "heading": None,
                    "date": _strip((meta.get("DateTimeOriginal") or {}).get("value"))[:40] or None,
                    "title": page["title"].removeprefix("File:"), "page": info.get("descriptionurl"), "thumb": info.get("thumburl") or info.get("url")})
    return out


def panoramax(at, radius, limit, proxy, get=_json) -> list[dict]:
    out = []
    for f in get("https://api.panoramax.xyz/api/search?" + urlencode({"bbox": _box(at, radius), "limit": limit}), proxy).get("features", []):
        p, (lon, lat) = f.get("properties") or {}, f["geometry"]["coordinates"][:2]
        thumb = next((a["href"] for a in (f.get("assets") or {}).values() if "thumbnail" in (a.get("roles") or [])), None)
        fov = (p.get("pers:interior_orientation") or {}).get("field_of_view")
        out.append({"id": f["id"], "lat": lat, "lon": lon, "heading": p.get("view:azimuth"), "date": p.get("datetime"),
                    "title": "360° panorama" if fov == 360 else "photo", "thumb": thumb,
                    "page": f"https://api.panoramax.xyz/?focus=pic&pic={f['id']}"})
    return out


# direction letters of PastVu → compass heading
_DIR = {d: i * 45 for i, d in enumerate(("n", "ne", "e", "se", "s", "sw", "w", "nw"))}


def pastvu(at, radius, limit, proxy, get=_json) -> list[dict]:
    params = json.dumps({"geo": [at[0], at[1]], "limit": min(limit, 30)}, separators=(",", ":"))
    data = get("https://api.pastvu.com/api2?" + urlencode({"method": "photo.giveNearestPhotos", "params": params}), proxy)
    if data.get("error") or data.get("code"):                # an error arrives with HTTP 200
        raise RuntimeError(f"PastVu error: {data.get('error') or data.get('code')}")
    out = []
    for p in (data.get("result") or {}).get("photos", []):
        y, y2 = p.get("year"), p.get("year2")
        out.append({"id": str(p["cid"]), "lat": p["geo"][0], "lon": p["geo"][1], "heading": _DIR.get(p.get("dir")),
                    "date": f"{y}-{y2}" if y2 and y2 != y else str(y) if y else None, "title": p.get("title"),
                    "page": f"https://pastvu.com/p/{p['cid']}", "thumb": f"https://pastvu.com/_p/d/{p['file']}" if p.get("file") else None})
    return out


def mapillary(at, radius, limit, proxy, get=_json) -> list[dict]:
    q = {"access_token": os.environ["MAPILLARY_TOKEN"], "bbox": _box(at, radius), "limit": limit,
         "fields": "id,computed_geometry,geometry,computed_compass_angle,compass_angle,captured_at,is_pano,thumb_1024_url"}
    out = []
    for p in get("https://graph.mapillary.com/images?" + urlencode(q), proxy).get("data", []):
        g = p.get("computed_geometry") or p.get("geometry")
        if not g:
            continue
        shot = p.get("captured_at")
        out.append({"id": str(p["id"]), "lat": g["coordinates"][1], "lon": g["coordinates"][0],
                    "heading": p.get("computed_compass_angle", p.get("compass_angle")),
                    "date": f"{datetime.fromtimestamp(shot / 1000, timezone.utc):%Y-%m-%d}" if shot else None,
                    "title": "360° panorama" if p.get("is_pano") else "photo", "thumb": p.get("thumb_1024_url"),
                    "page": f"https://www.mapillary.com/app/?pKey={p['id']}&focus=photo"})
    return out


def flickr(at, radius, limit, proxy, get=_json) -> list[dict]:
    q = {"method": "flickr.photos.search", "api_key": os.environ["FLICKR_API_KEY"], "lat": at[0], "lon": at[1],
         "radius": round(min(max(radius / 1000, 0.05), FLICKR_MAX_KM), 3), "radius_units": "km", "per_page": limit,
         "extras": "geo,date_taken,url_z,owner_name", "format": "json", "nojsoncallback": 1}
    data = get("https://api.flickr.com/services/rest/?" + urlencode(q), proxy)
    if data.get("stat") != "ok":
        raise RuntimeError(f"Flickr error: {data.get('message') or data.get('stat')}")
    return [{"id": p["id"], "lat": float(p["latitude"]), "lon": float(p["longitude"]), "heading": None, "date": p.get("datetaken"),
             "title": p.get("title"), "thumb": p.get("url_z"), "page": f"https://www.flickr.com/photos/{p['owner']}/{p['id']}"}
            for p in data["photos"]["photo"]]


SOURCES = {"commons": (commons, None), "panoramax": (panoramax, None), "pastvu": (pastvu, None),
           "mapillary": (mapillary, "MAPILLARY_TOKEN"), "flickr": (flickr, "FLICKR_API_KEY")}


def hide_keys(text: str) -> str:
    """An error message can carry the request, and the request carries the key."""
    for _, env in SOURCES.values():
        if env and os.environ.get(env):
            text = text.replace(os.environ[env], f"<{env}>")
    return text


def photos_around(at, radius: float, sources: list[str], limit: int, proxy: str | None, get=_json) -> tuple[list[dict], dict[str, str]]:
    """(photos within the radius, nearest first; what happened with each source)."""
    rows, status = [], {}
    for name in sources:
        fn, env = SOURCES[name]
        if env and not os.environ.get(env):
            status[name] = f"skipped: no key ({env})"
            continue
        try:
            found = fn(at, radius, limit, proxy, get)
        except (RuntimeError, OSError, KeyError, TypeError, ValueError, AttributeError) as e:
            status[name] = "FAILED, not searched: " + hide_keys(f"{type(e).__name__}: {e}")[:200]
            continue
        near = []
        for p in found:
            d = geo.distance(at, (p["lat"], p["lon"]))
            if d <= radius:
                near.append({"source": name, **p, "dist_m": round(d), "bearing": round(geo.bearing(at, (p["lat"], p["lon"]))) if d >= 1 else None})
        rows += near
        status[name] = f"{len(near)} photos" + (f" (stopped at the limit of {limit}: there may be more)" if len(found) >= limit else "")
    return sorted(rows, key=lambda r: r["dist_m"]), status


def cmd_photos(args) -> None:
    rows, status = photos_around(args.at, args.radius, args.sources, args.limit, args.proxy)
    for name, what in status.items():
        print(f"{name}: {what}")
    for i, r in enumerate(rows[:args.top], 1):
        facing = f", facing {r['heading']:.0f}°" if isinstance(r["heading"], (int, float)) else ""
        print(f"{i:3d}. {r['dist_m']:5d} m  {r['source']:<10} {(r['date'] or '?')[:19]:<19} {(r['title'] or '')[:60]}{facing}\n     {r['page']}")
    if args.dir and rows:
        args.dir.mkdir(parents=True, exist_ok=True)
        failed = 0
        for r in rows:
            if not r["thumb"]:
                continue
            path = args.dir / f"{r['source']}_{re.sub(r'[^A-Za-z0-9-]', '', r['id'])}.jpg"
            try:
                if not path.exists():
                    path.write_bytes(fetch_bytes(r["thumb"], args.proxy, 40, {"User-Agent": UA}))
                r["file"] = str(path)
            except (RuntimeError, OSError):
                failed += 1
        print(f"{sum('file' in r for r in rows)} images in {args.dir}" + (f", {failed} could not be downloaded" if failed else ""))
        print(f"Rank them against the photo: match.py rank --query <photo> --images {args.dir} --refine sift --top 10 --out r.json --sheet r.jpg")
    if args.out:
        args.out.write_text(json.dumps({"at": list(args.at), "radius_m": args.radius, "sources": status, "photos": rows}, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        print(f"-> {args.out}")
    if not any("photos" in s and "FAILED" not in s for s in status.values()):
        sys.exit("No source answered: nothing was searched. Check the network (doctor.py --network) or the keys.")


# ---------------------------------------------------------------- images and weather by date

def scenes(at, first: date, last: date, proxy, get=_json, limit: int = 200) -> tuple[list[dict], bool]:
    """(scenes, least cloudy first; whether the service had more than `limit`)."""
    q = {"collections": "sentinel-2-l2a", "bbox": _box(at, 50), "datetime": f"{first}T00:00:00Z/{last}T23:59:59Z", "limit": limit}
    data = get("https://earth-search.aws.element84.com/v1/search?" + urlencode(q), proxy)
    out = []
    for f in data["features"]:
        p, assets = f["properties"], f.get("assets") or {}
        out.append({"id": f["id"], "time": p["datetime"], "cloud_pct": round(p["eo:cloud_cover"], 1) if p.get("eo:cloud_cover") is not None else None,
                    "thumbnail": (assets.get("thumbnail") or {}).get("href"), "visual": (assets.get("visual") or {}).get("href")})
    more = any(ln.get("rel") == "next" for ln in data.get("links") or []) and len(out) >= limit
    return sorted(out, key=lambda r: (r["cloud_pct"] is None, r["cloud_pct"], r["time"])), more


def cmd_scenes(args) -> None:
    rows, more = scenes(args.at, *args.dates, args.proxy)
    print(f"{len(rows)} Sentinel-2 scenes" + (" (there are more: shorten --dates)" if more else ""))
    for r in rows[:args.top]:
        print(f"  {r['time'][:16]}Z  cloud {r['cloud_pct']}%  {r['id']}\n      {r['thumbnail']}")
    lat, lon = args.at
    print(f"See one full size: https://browser.dataspace.copernicus.eu/?zoom=14&lat={lat:.5f}&lng={lon:.5f}")
    print("The cloud figure is for the whole 110 km tile, not for the point.")
    if args.out:
        args.out.write_text(json.dumps({"at": list(args.at), "scenes": rows, "more": more}, indent=1), encoding="utf-8")
        print(f"-> {args.out}")


DAY_LAYERS = {"terra": "MODIS_Terra_CorrectedReflectance_TrueColor", "aqua": "MODIS_Aqua_CorrectedReflectance_TrueColor"}


def day_url(at, day: date, km: float, layer: str, size: int = 900) -> str:
    west, south, east, north = _box(at, km * 500).split(",")
    return "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?" + urlencode(
        {"SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.1.1", "LAYERS": DAY_LAYERS[layer], "STYLES": "", "SRS": "EPSG:4326",
         "BBOX": f"{west},{south},{east},{north}", "WIDTH": size, "HEIGHT": size, "FORMAT": "image/jpeg", "TIME": day.isoformat()})


def cmd_day(args) -> None:
    raw = fetch_bytes(day_url(args.at, args.date, args.km, args.satellite), args.proxy, 60, {"User-Agent": UA})
    if not raw.startswith(b"\xff\xd8"):                     # the service answers errors in XML with HTTP 200
        sys.exit(f"NASA GIBS sent no image: {_strip(raw[:400].decode('utf-8', 'replace'))}")
    args.out.write_bytes(raw)
    hour = "about 10:30" if args.satellite == "terra" else "about 13:30"
    print(f"-> {args.out}: {args.km:.0f} km box, north up, the point is in the centre. One pass, {hour} solar time; black = no pass over that strip.")


HOURLY = "temperature_2m,precipitation,snowfall,snow_depth,cloud_cover,wind_speed_10m"


def weather_url(at, day: date, tz: str | None, today: date) -> str:
    host = "archive-api.open-meteo.com/v1/archive" if (today - day).days > ARCHIVE_LAG_DAYS else "api.open-meteo.com/v1/forecast"
    return f"https://{host}?" + urlencode({"latitude": at[0], "longitude": at[1], "start_date": day - timedelta(1), "end_date": day + timedelta(1),
                                           "hourly": HOURLY, "timezone": tz or "auto"})


def sky_word(cloud: float | None) -> str:
    return "?" if cloud is None else "clear" if cloud < 20 else "partly cloudy" if cloud < 60 else "mostly cloudy" if cloud < 90 else "overcast"


def weather(at, day: date, tz: str | None, proxy, get=_json, today: date | None = None) -> dict:
    data = get(weather_url(at, day, tz, today or datetime.now(timezone.utc).date()), proxy)
    if data.get("error"):
        raise RuntimeError(f"Open-Meteo: {data.get('reason')}")
    # The service writes the hours with one fixed offset, today's, and not the one of that date: a June day asked in December came one hour off.
    # So its hours go back to UTC and from there to the clock of the place, and a day on each side is asked to have the whole local day.
    h, zone, offset = data["hourly"], ZoneInfo(data["timezone"]), timedelta(seconds=data["utc_offset_seconds"])
    hours = []
    for i, stamp in enumerate(h["time"]):
        local = (datetime.fromisoformat(stamp) - offset).replace(tzinfo=timezone.utc).astimezone(zone)
        if local.date() == day:
            hours.append({"time": local.isoformat(timespec="minutes"), "temp_c": h["temperature_2m"][i], "rain_mm": h["precipitation"][i],
                          "snowfall_cm": h["snowfall"][i], "snow_depth_m": h["snow_depth"][i], "cloud_pct": h["cloud_cover"][i], "wind_kmh": h["wind_speed_10m"][i]})
    return {"at": list(at), "date": day.isoformat(), "timezone": data.get("timezone"), "hours": hours}


def cmd_weather(args) -> None:
    if args.date > datetime.now(timezone.utc).date() + timedelta(days=1):
        sys.exit("--date is in the future.")
    res = weather(args.at, args.date, args.tz, args.proxy)
    if all(h["cloud_pct"] is None for h in res["hours"]):         # also when no hour came
        sys.exit("Open-Meteo has no data for that date.")
    lo, hi = args.hours
    print(f"{res['date']}  local time {res['timezone']}")
    for h in res["hours"]:
        if lo <= int(h["time"][11:13]) <= hi:
            extra = [f"rain {h['rain_mm']} mm"] if h["rain_mm"] else []
            extra += [f"snow on the ground {h['snow_depth_m'] * 100:.0f} cm"] if h["snow_depth_m"] else []
            print(f"  {h['time'][11:16]}  {h['temp_c']} °C  cloud {h['cloud_pct']}% ({sky_word(h['cloud_pct'])})  wind {h['wind_kmh']} km/h" + "".join(f"  {x}" for x in extra))
    print("Model on a 9 to 25 km grid: it can speak against a date (hard shadows on an overcast day), it can't confirm one, and it misses local showers.")
    if args.out:
        args.out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {args.out}")


# ---------------------------------------------------------------- command line

def _point(s: str) -> tuple[float, float]:
    try:
        lat, lon = (float(v) for v in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s.strip()!r}: expected lat,lon") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise argparse.ArgumentTypeError(f"{s.strip()!r}: latitude or longitude out of range (swapped?)")
    return lat, lon


def _day(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r}: expected a date like 2024-06-06") from None


def _days(s: str) -> tuple[date, date]:
    parts = s.split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"{s!r}: expected 2024-01-01:2024-03-31")
    a, b = _day(parts[0]), _day(parts[1])
    if b < a:
        raise argparse.ArgumentTypeError(f"{s!r}: the end is before the start")
    return a, b


def _hours(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{1,2})", s)
    if not m or not int(m[1]) <= int(m[2]) <= 23:
        raise argparse.ArgumentTypeError(f"{s!r}: expected two hours from 0 to 23, such as 9:20")
    return int(m[1]), int(m[2])


def _one_of(allowed, groups: dict[str, list[str]] | None = None):
    groups = groups or {}

    def parse(s: str) -> list[str]:
        values = [v.strip() for v in s.split(",") if v.strip()]
        bad = [v for v in values if v not in allowed and v not in groups]
        if bad or not values:
            raise argparse.ArgumentTypeError(f"unknown: {', '.join(bad) or 'nothing given'}. Choose from {', '.join([*groups, *allowed])}")
        return [x for v in values for x in groups.get(v, [v])]
    return parse


def _neg_coords(argv: list[str]) -> list[str]:
    """argparse takes a negative coordinate like -1.45,-48.5 for an option; a leading space makes it a plain value."""
    return [" " + a if re.match(r"^-\d[\d.]*,-?[\d.]+$", a) else a for a in argv]


def main() -> None:
    data = catalog()
    needs = list(dict.fromkeys(e["need"] for e in data["engines"]))
    need = {"type": _one_of(needs, data["_meta"]["groups"]), "help": ", ".join([*data["_meta"]["groups"], *needs])}
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def online(p):
        p.add_argument("--at", type=_point, required=True, help="lat,lon (WGS84)")
        p.add_argument("--proxy", default=os.environ.get("GEO_PROXY"), help=PROXY_HELP)
        p.add_argument("--out", type=Path, required=p.prog.endswith(" day"))

    ls = sub.add_parser("list", help="which engine to use for what")
    ls.add_argument("--need", **need)
    ls.add_argument("--country", help="two-letter code: leaves out engines that only cover other countries")
    ls.add_argument("--access", type=_one_of(list(data["_meta"]["access"])), help=", ".join(data["_meta"]["access"]))
    ls.add_argument("--json", action="store_true")

    ln = sub.add_parser("links", help="engines opened at a candidate point and time")
    ln.add_argument("--at", type=_point, help="lat,lon (WGS84)")
    ln.add_argument("--time", help="2024-06-06T18:30, may include +02:00")
    ln.add_argument("--tz", help="IANA time zone, e.g. Europe/Madrid")
    ln.add_argument("--heading", type=float, help="compass heading of the camera")
    ln.add_argument("--zoom", type=int, default=17)
    ln.add_argument("--query", help="words, for the keyword engines")
    ln.add_argument("--need", **need)
    ln.add_argument("--country")
    ln.add_argument("--all", action="store_true", help="also the engines without a confirmed link format (home pages)")
    ln.add_argument("--out", type=Path)

    ph = sub.add_parser("photos", help="geotagged photos around a point")
    online(ph)
    ph.add_argument("--radius", type=float, default=300, help="metres, default 300")
    ph.add_argument("--sources", type=_one_of(list(SOURCES)), default=list(SOURCES), help=", ".join(SOURCES))
    ph.add_argument("--limit", type=int, default=PHOTO_LIMIT, help="most photos asked of each source")
    ph.add_argument("--top", type=int, default=20, help="rows printed")
    ph.add_argument("--dir", type=Path, help="download the images here, for match.py rank --images")

    sc = sub.add_parser("scenes", help="Sentinel-2 images by date")
    online(sc)
    sc.add_argument("--dates", type=_days, required=True, help="2024-01-01:2024-03-31")
    sc.add_argument("--top", type=int, default=10)

    dy = sub.add_parser("day", help="the sky over a point on a day, from space")
    online(dy)
    dy.add_argument("--date", type=_day, required=True)
    dy.add_argument("--km", type=float, default=300, help="side of the box, default 300 km")
    dy.add_argument("--satellite", choices=list(DAY_LAYERS), default="terra", help="terra passes in the morning, aqua after noon (from 2002)")

    we = sub.add_parser("weather", help="hour by hour weather on a date")
    online(we)
    we.add_argument("--date", type=_day, required=True)
    we.add_argument("--tz", help="IANA time zone; default: the one of the point")
    we.add_argument("--hours", type=_hours, default=(6, 21), help="first and last hour printed, default 6:21")

    args = ap.parse_args(_neg_coords(sys.argv[1:]))
    if args.cmd == "photos" and not (args.radius > 0 and 1 <= args.limit <= 500):
        ap.error("--radius must be positive and --limit between 1 and 500")
    try:
        {"list": cmd_list, "links": cmd_links, "photos": cmd_photos, "scenes": cmd_scenes, "day": cmd_day, "weather": cmd_weather}[args.cmd](args)
    except (RuntimeError, KeyError, TypeError) as e:
        sys.exit(f"{args.cmd} failed, nothing was searched: {hide_keys(str(e))}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
