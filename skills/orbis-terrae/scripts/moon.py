#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Date and time of a photo from the Moon: its phase, how high it is and where it is. Offline.

  pos    where the Moon is at a place and time: azimuth, elevation, lit fraction, waxing or waning, which side is lit
  when   the phase, height or direction seen in the photo → the dates and hours that fit

The lit fraction is the share of the disc that is bright (half moon = 0.5). It changes by about 0.1 in a day around the half moon and hardly at all
near the full one, so a crescent or half moon dates a photo to within a day or two of each month, and a full moon to within three or four.
Which side is lit depends on the hemisphere: seen from the north, a waxing Moon is lit on its right; from the south, on its left.
A Moon added or enlarged in editing is common: its lit side must point to where the Sun is, and its disc is only half a degree wide.
Position error measured against the PyEphem library: below 0.05 degrees (tests/test_moon.py keeps reference values).

Examples:
  moon.py pos --at 42.88,-8.54 --time 2024-06-14T23:10 --tz Europe/Madrid
  moon.py when --at 42.88,-8.54 --dates 2024-05-01:2024-08-31 --tz Europe/Madrid --lit 0.4:0.6 --waxing --elev 20:35 --out moon.json
  moon.py when --at 42.88,-8.54 --date 2024-06-14 --tz Europe/Madrid --elev 10:14          # the date is known: only the hour is missing
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
import engines  # noqa: E402
import sun  # noqa: E402

EARTH_KM = 6378.14
DELTA_T_S = 69            # terrestrial time minus UTC; a minute more or less moves the Moon by half an arc minute
MAX_DAYS = 800

# Largest terms of the lunar theory, Meeus, Astronomical Algorithms, tables 47.A and 47.B: D, M, M', F, then longitude (1e-6 deg) and distance (m), or latitude
LON = ((0, 0, 1, 0, 6288774, -20905355), (2, 0, -1, 0, 1274027, -3699111), (2, 0, 0, 0, 658314, -2955968), (0, 0, 2, 0, 213618, -569925),
       (0, 1, 0, 0, -185116, 48888), (0, 0, 0, 2, -114332, -3149), (2, 0, -2, 0, 58793, 246158), (2, -1, -1, 0, 57066, -152138),
       (2, 0, 1, 0, 53322, -170733), (2, -1, 0, 0, 45758, -204586), (0, 1, -1, 0, -40923, -129620), (1, 0, 0, 0, -34720, 108743),
       (0, 1, 1, 0, -30383, 104755), (2, 0, 0, -2, 15327, 10321), (0, 0, 1, 2, -12528, 0), (0, 0, 1, -2, 10980, 79661),
       (4, 0, -1, 0, 10675, -34782), (0, 0, 3, 0, 10034, -23210), (4, 0, -2, 0, 8548, -21636), (2, 1, -1, 0, -7888, 24208),
       (2, 1, 0, 0, -6766, 30824), (1, 0, -1, 0, -5163, -8379), (1, 1, 0, 0, 4987, -16675), (2, -1, 1, 0, 4036, -12831),
       (2, 0, 2, 0, 3994, -10445), (4, 0, 0, 0, 3861, -11650), (2, 0, -3, 0, 3665, 14403))
LAT = ((0, 0, 0, 1, 5128122), (0, 0, 1, 1, 280602), (0, 0, 1, -1, 277693), (2, 0, 0, -1, 173237), (2, 0, -1, 1, 55413), (2, 0, -1, -1, 46271),
       (2, 0, 0, 1, 32573), (0, 0, 2, 1, 17198), (2, 0, 1, -1, 9266), (0, 0, 2, -1, 8822), (2, -1, 0, -1, 8216), (2, 0, -2, -1, 4324), (2, 0, 1, 1, 4200))


def _ecliptic(t: float) -> tuple[float, float, float, float]:
    """Moon longitude and latitude (radians), distance (km) and Sun longitude (radians). t = Julian centuries of terrestrial time since 2000."""
    mean = 218.3164477 + 481267.88123421 * t - 0.0015786 * t * t
    d = math.radians(297.8501921 + 445267.1114034 * t - 0.0018819 * t * t)
    m = math.radians(357.5291092 + 35999.0502909 * t - 0.0001536 * t * t)
    mm = math.radians(134.9633964 + 477198.8675055 * t + 0.0087414 * t * t)
    f = math.radians(93.2720950 + 483202.0175233 * t - 0.0036539 * t * t)
    e = 1 - 0.002516 * t
    lon = dist = lat = 0.0
    for a, b, c, g, sl, sr in LON:
        arg, k = a * d + b * m + c * mm + g * f, e ** abs(b)
        lon += sl * k * math.sin(arg)
        dist += sr * k * math.cos(arg)
    for a, b, c, g, sb in LAT:
        lat += sb * e ** abs(b) * math.sin(a * d + b * m + c * mm + g * f)
    nutation = -0.00478 * math.sin(math.radians(125.04 - 1934.136 * t))
    centre = 1.914602 * math.sin(m) + 0.019993 * math.sin(2 * m) + 0.000289 * math.sin(3 * m)
    sun_lon = 280.46646 + 36000.76983 * t + centre - 0.00569
    return math.radians(mean + lon / 1e6 + nutation), math.radians(lat / 1e6), 385000.56 + dist / 1000, math.radians(sun_lon + nutation)


def moon_position(lat: float, lon: float, when: datetime) -> dict:
    """What someone at that place sees: azimuth, elevation (with refraction), lit fraction, waxing, and the direction of the lit side in the sky."""
    days = (when - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400
    t = (days + DELTA_T_S / 86400) / 36525
    ml, mb, dist, sl = _ecliptic(t)
    eps = math.radians(23.439291 - 0.0130042 * t + 0.00256 * math.cos(math.radians(125.04 - 1934.136 * t)))

    def equatorial(lo, la):
        ra = math.atan2(math.sin(lo) * math.cos(eps) - math.tan(la) * math.sin(eps), math.cos(lo))
        return ra, math.asin(math.sin(la) * math.cos(eps) + math.cos(la) * math.sin(eps) * math.sin(lo))

    ra, dec = equatorial(ml, mb)
    sra, sdec = equatorial(sl, 0.0)
    ha = math.radians(280.46061837 + 360.98564736629 * days + lon) - ra
    phi = math.radians(lat)
    el = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(ha))
    az = math.atan2(-math.cos(dec) * math.sin(ha), math.sin(dec) * math.cos(phi) - math.cos(dec) * math.sin(phi) * math.cos(ha))
    el_deg = math.degrees(math.atan2(math.sin(el) - EARTH_KM / dist, math.cos(el)))          # the Moon is close: seen up to 1 degree lower from the surface
    apart = math.acos(max(-1.0, min(1.0, math.cos(mb) * math.cos(ml - sl))))
    phase = math.atan2(1.495979e8 * math.sin(apart), dist - 1.495979e8 * math.cos(apart))
    limb = math.atan2(math.cos(sdec) * math.sin(sra - ra), math.sin(sdec) * math.cos(dec) - math.cos(sdec) * math.sin(dec) * math.cos(sra - ra))
    parallactic = math.atan2(math.sin(ha), math.tan(phi) * math.cos(dec) - math.sin(dec) * math.cos(ha))
    return {"azimuth": math.degrees(az) % 360, "elevation": el_deg + (sun._refraction(el_deg) if el_deg > -1 else 0),
            "lit": (1 + math.cos(phase)) / 2, "waxing": math.sin(ml - sl) > 0, "distance_km": dist,
            "lit_side": math.degrees(limb - parallactic) % 360}


SIDES = ("top", "upper left", "left", "lower left", "bottom", "lower right", "right", "upper right")


def side_word(angle: float) -> str:
    """The angle grows from the top of the Moon towards the left, as position angles do in the sky."""
    return SIDES[round(angle / 45) % 8]


def phase_word(lit: float, waxing: bool) -> str:
    if lit < 0.02:
        return "new moon"
    if lit > 0.98:
        return "full moon"
    shape = "half moon" if 0.45 <= lit <= 0.55 else "crescent" if lit < 0.5 else "gibbous"
    return f"{'waxing' if waxing else 'waning'} {shape}"


def cmd_pos(args) -> None:
    when = sun._local_time(args.time, args.tz)
    utc = when.astimezone(timezone.utc)
    m = moon_position(*args.at, utc)
    _, sun_el = sun.sun_position(*args.at, utc)
    print(f"Moon at {when.isoformat()}: azimuth {m['azimuth']:.1f}°, elevation {m['elevation']:.1f}°" + (" (below the horizon: not visible)" if m["elevation"] < 0 else ""))
    print(f"{phase_word(m['lit'], m['waxing'])}, {m['lit'] * 100:.0f}% lit" + (f", bright side towards the {side_word(m['lit_side'])}" if 0.02 < m["lit"] < 0.98 else ""))
    sky = "night" if sun_el < -18 else "twilight" if sun_el < -0.8 else "daylight"
    print(f"Sky: {sky} (Sun at {sun_el:.1f}°)")


def cmd_when(args) -> None:
    tz = ZoneInfo(args.tz)
    first, last = args.dates or (args.date, args.date)
    found = []
    for i in range((last - first).days + 1):
        day, run = first + timedelta(i), []
        for t in [*sun._day_steps(day, tz, args.step_min), None]:
            m = moon_position(*args.at, t.astimezone(timezone.utc)) if t else None
            if m and fits(m, args) and (args.sky == "any" or sky_fits(args.at, t, args.sky)):
                run.append((t, m))
            elif run:
                a, b = run[0], run[-1]
                mid = run[len(run) // 2][1]
                found.append({"date": day.isoformat(), "from": f"{a[0]:%H:%M}", "to": f"{b[0]:%H:%M}", "lit": round(mid["lit"], 2), "waxing": mid["waxing"],
                              "azimuth": [round(a[1]["azimuth"]), round(b[1]["azimuth"])], "elevation": [round(a[1]["elevation"], 1), round(b[1]["elevation"], 1)]})
                run = []
    print(f"Times that fit ({args.tz}, every {args.step_min} min):")
    for w in found[:args.top]:
        print(f"  {w['date']} {w['from']}-{w['to']}  {phase_word(w['lit'], w['waxing'])} {w['lit'] * 100:.0f}%  azimuth {w['azimuth'][0]}°-{w['azimuth'][1]}°  "
              f"elevation {w['elevation'][0]}°-{w['elevation'][1]}°")
    if len(found) > args.top:
        print(f"  ... {len(found) - args.top} more in --out")
    if not found:
        print("  none. Widen the ranges, or check the place, the dates and whether the image is mirrored.")
    if args.out:
        args.out.write_text(json.dumps({"at": list(args.at), "tz": args.tz, "windows": found}, indent=1), encoding="utf-8")
        print(f"-> {args.out}")


def fits(m: dict, args) -> bool:
    if m["elevation"] < 0 or (args.waxing and not m["waxing"]) or (args.waning and m["waxing"]):
        return False
    if args.lit and not args.lit[0] <= m["lit"] <= args.lit[1]:
        return False
    if args.elev and not args.elev[0] <= m["elevation"] <= args.elev[1]:
        return False
    if args.azimuth:
        lo, hi = args.azimuth
        return (m["azimuth"] - lo) % 360 <= (hi - lo) % 360
    return True


def sky_fits(at, t, sky: str) -> bool:
    _, el = sun.sun_position(*at, t.astimezone(timezone.utc))
    return {"day": el >= -0.8, "twilight": -18 <= el < -0.8, "night": el < -12}[sky]


def _range(s: str) -> tuple[float, float]:
    try:
        lo, hi = (float(v) for v in s.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r}: expected two numbers lo:hi") from None
    return lo, hi


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pos", help="the Moon at a place and time")
    p.add_argument("--at", type=engines._point, required=True, help="lat,lon")
    p.add_argument("--time", required=True, help="2024-06-14T23:10, may include +02:00")
    p.add_argument("--tz", help="IANA time zone; needed when --time has no offset")

    w = sub.add_parser("when", help="dates and hours that fit the Moon in the photo")
    w.add_argument("--at", type=engines._point, required=True, help="lat,lon")
    g = w.add_mutually_exclusive_group(required=True)
    g.add_argument("--date", type=engines._day)
    g.add_argument("--dates", type=engines._days, help="2024-05-01:2024-08-31")
    w.add_argument("--tz", required=True, help="IANA time zone of the place")
    w.add_argument("--lit", type=_range, help="bright share of the disc, lo:hi from 0 to 1")
    x = w.add_mutually_exclusive_group()
    x.add_argument("--waxing", action="store_true", help="growing: lit on the right seen from the north, on the left from the south")
    x.add_argument("--waning", action="store_true")
    w.add_argument("--elev", type=_range, help="degrees above the horizon, lo:hi")
    w.add_argument("--azimuth", type=_range, help="compass bearing, lo:hi clockwise (350:20 crosses north)")
    w.add_argument("--sky", choices=["night", "twilight", "day", "any"], default="any", help="how dark the sky is in the photo")
    w.add_argument("--step-min", type=int, default=10)
    w.add_argument("--top", type=int, default=30)
    w.add_argument("--out", type=Path)

    args = ap.parse_args(engines._neg_coords(sys.argv[1:]))
    sun._check_inputs(ap, argparse.Namespace(tz=args.tz, time=getattr(args, "time", None), cmd=args.cmd))
    if args.cmd == "pos":
        if not args.tz and not re.search(r"(Z|[+-]\d\d:?\d\d)$", args.time):
            ap.error("--time has no UTC offset: add it, or give --tz")
        cmd_pos(args)
        return
    if args.dates and (args.dates[1] - args.dates[0]).days > MAX_DAYS:
        ap.error(f"--dates covers more than {MAX_DAYS} days")
    if not 1 <= args.step_min <= 60:
        ap.error("--step-min goes from 1 to 60")
    if args.lit and not 0 <= args.lit[0] <= args.lit[1] <= 1:
        ap.error("--lit goes from 0 to 1, lower value first")
    if args.elev and args.elev[0] > args.elev[1]:
        ap.error("--elev: lower value first")
    if not (args.lit or args.elev or args.azimuth or args.waxing or args.waning):
        ap.error("say what the photo shows: --lit, --waxing/--waning, --elev or --azimuth")
    cmd_when(args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
