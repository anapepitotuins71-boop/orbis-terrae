# Scripts, data sources and coordinate systems

## Script overview (`scripts/`)

| Script | What it does |
|---|--- |
| `doctor.py` | Environment checks, browser launch, optional endpoint probes; English fixes and JSON output |
| `exif.py` | GPS, capture time, equivalent focal length, camera heading |
| `imgprep.py` | zoom (enlarge to read text) / edges (four edges, four corners) / variants (image-search variants) / grid (split into tiles) / `piers` (brightness profile along a given row to find pixel columns of evenly spaced structures; outputs a check image) |
| `revimg.py` | Baidu image search + Yandex reverse image search; `--query` keyword search (Bing China, Baidu/Sogou Images; `bingintl` = international Bing for places outside China; `yandeximg`, `bingimg` = photos by words outside China) |
| `geo.py` | Coordinate conversion, bearing and distance, camera geometry (`range --hfov a:b` distance range), `line` alignment line, `intersect` sight-line intersection, `frame` computes the frame and occlusion before excluding, `spacing` pixel columns of evenly spaced structures × known polyline → solve for camera position (optionally scored jointly with the skyline) |
| `poi.py` | Place names, residential compound names, housing development names, shop names → candidate coordinates; `--region <cc>` picks the pack's sources (CN: 360 Maps + OSM Nominatim + Baidu suggestions), otherwise OSM; lists every same-name point |
| `places.py` | Everything read on the signs (names, streets, phones, web sites) → spots where they coincide, from Overture Maps places (~99 million businesses, monthly, open data on public S3); tolerates one-letter OCR errors; caches the country or `--bbox` |
| `listings.py` | Shop and business names → coordinates from Overture Places (no key; DuckDB reads only the parquet row groups inside your box: ~15 s and 60–80 MB per invocation for a town box); `--in-address` for a street address; `--in-phone` for a number read in the photo (the listed number must end with it); `--category <regex>` cuts homonyms; `--address` geocodes. Same data as `places.py`, for one name inside a known town or box, a street address, or a category. Then ring each hit with `match.py rings`. |
| `sun.py` | Sun position, shadow-length ratio, `locate` location band, `when` time, `street` street orientation, `facing` heading from lit faces, `dish` satellite dish, `overlay` sun + day path + shadow direction drawn on the photo, `reflect` glare in glass / glitter path on water, `panel` panel tilt → hemisphere and latitude band |
| `shade.py` | Shadows of buildings from OpenStreetMap, as ShadeMap draws them: `when` = which hours leave these spots in the sun and those in the shade (one day or a range of dates; FIRM / FITS / POSSIBLE by the doubt in the heights), `map` = shadows over the satellite image at one time |
| `moon.py` | Moon at a place and time (`pos`), and the reverse: phase, height, direction or lit side seen in the photo → dates and hours (`when`). Offline |
| `aigeo.py` | AI guess of the place with GeoCLIP, run on this machine: zones and countries to test when nothing can be read. Candidates, never evidence |
| `engines.py` | Catalogue of ~80 engines by need (`list`), each opened at a point and time (`links`), and the ones that need no key asked directly: geotagged photos around a point (`photos`), Sentinel-2 by date (`scenes`), the sky from space on a day (`day`), weather by the hour (`weather`) |
| `measure.py` | Distances, heights and depth in a photo (m, km, ft, mi). **`survey` is the first command on every photo** (horizon, camera height, focal range, ground-distance table with its assumptions; `intake.py` runs it first). Also `camheight` camera height from the photographer's stature or an object in frame; `ground` distance to ground points ± error; `rings` and `depth` distance rings and a ground depth map with scale bar; `scale`, `range`, `height` (also by shadow), `horizon`. Offline, pinhole camera over a flat plane with Earth curvature and refraction; writes an annotated PNG + JSON |
| `osm.py` | Overpass: find / near (co-occurrence) / crossings (line-to-point) / route (route corridor) / intersect (crossings of two kinds of lines; bends are only labeled, `--rank-near` ranks) / street-scan (street-view geometry template) / geom (export geometry) |
| `tiles.py` | Satellite tile mosaic, `mark` plots points + overlays GeoJSON lines + field-of-view wedge, `sheet` numbered thumbnails of candidate points |
| `baidu_pano.py` | Baidu panoramas: near / info / scan / render / sheet (`--headings` to look around from one point, `--road` `--spread`) / sample (street view sampling of candidate cities) |
| `gsv.py` | Google Street View (outside China): near / render / sheet / `targets` (panoramas around each target point, rendered facing it, for `match.py --items`), no key, official coverage only |
| `pose.py` | Solve camera position from multiple points: lat/lon, height, heading, pitch, roll, field of view + error radius + per-point check; `check` scores discrete candidate camera positions; `project` projects map points back onto the photo |
| `terrain.py` | Elevation: view (synthesized mountain view; `--overlay` overlays the skyline on the photo, `--roll`) / profile (skyline) / elev / `ridge` reads ridgeline pixel points from the photo / `scan` filters a whole region along infrastructure lines for "flat nearby + mountain present" points and clusters them / `fit` batch skyline scoring of candidate camera positions (optional infrastructure-distance constraint; outputs overlays of the top N) |
| `evidence.py` | Evidence image: satellite image + camera-position wedge + comparison panels |
| `intake.py` | Step 1 in one command: exif (time zone, sun check) + edge crops + variants (incl. crops around signs) + OCR (pass agreement, Tesseract for other scripts) + reverse image search with engines chosen from the text and GPS + keyword search of the text read; outputs intake.md (tiered vote count, text clues, coverage) and the clue list for `board.py ingest` |
| `ocr.py` | Reads text in the photo (Apple Vision on macOS; PP-OCRv5 elsewhere, one model per writing system: Latin with accents, Cyrillic, Greek, Korean, Thai, Arabic, Devanagari, Tamil, Telugu, Chinese/Japanese; ~105 MB from Hugging Face once; RapidOCR if they cannot be downloaded): full image + zoomed + tiles, merged; text read only after zooming is marked in `pass` |
| `clues.py` | Lookup tables: country calling codes, driving side, overseas territories (`data/`); plates, area codes, admin hierarchy and other country tables from region packs (`--country`) |
| `plants.py` | Recognisable plants with recorded ranges: `list --search`, `show` (look, confusions, where), `near <lat,lon>` (what a place can show), `contrast A B` (which plants separate two places). Offline, ranges from GBIF; how to observe: `clues/nature.md` |
| `patterns.py` | Visual pattern reading: `checklist` (what to look for, by category), `search`, `show`, `match` (several observed patterns → country ranking), `country` (what to expect in a country); catalog in `data/patterns.json` (scripts, plate designs, bollards, sign shapes, poles, road markings, post boxes, roofs). `board.py pattern` records them |
| `paving.py` | Ground designs, covers and street-name plates: `list`, `flatten` (view from above + tile size in cm), `rank` (DINOv2 against Street View reference views), `search` (reverse image search of the crop and its flattened version + keywords), `where` (cities of a design); catalog in `data/paving.json` |
| `groundsky.py` | Ground photo ↔ plan from the sky: `match` scores every camera position and heading in an area by whether OSM has the described things at those directions and distances; `test` tries the matches one by one against Street View and leaves a sheet each; `verdict` records what you saw |
| `regions.py` | Region packs: `list`, `show <cc>` (lookups, services, tips, clue index with line numbers), `lint` (pack contract) |
| `refresh.py` | Maintainers: re-fetch the global tables and the China pack's tables from their sources |
| `board.py` | Candidate board: candidates, clues, evidence likelihood ratios, exclusions (require a computed file), ranking, scan cost, next step, pre-conclusion check, generates result.json fields |
| `gazetteer.py` | Admin-division gazetteer: lists all subdivisions (with bbox), built-up area extents, scan pages |
| `sat_scan.py` | CLIP zero-shot scoring and ranking of satellite grid cells/candidate points (sports fields, factory buildings, silos, dams…), top-N thumbnails + heatmap |
| `match.py` | Ranks the photo against candidate ground-level images: DINOv2 global similarity + SIFT inlier re-ranking; candidates can be rendered on the fly from panorama ids |
| `geo.py bearings` | Camera position → bearing, angular width and distance of each outline in a GeoJSON; use with `sun.py compass` to compute the bearing first, then identify the structure |

## Coordinate systems (must be kept apart in China)

| Code | Name | Who uses it |
|---|---|---|
| wgs | WGS84 | GPS, photo EXIF, Google satellite imagery, OpenStreetMap, elevation tiles |
| gcj | GCJ-02 | Amap (Gaode), Tencent, 360 Maps, Google's China road maps, **Google Earth's Chinese label layer in China** |
| bd | BD-09 | Baidu Maps lat/lon |
| bdmc | Baidu Mercator | `@x,y` in Baidu Maps URLs, the Baidu panorama API |

In China the same point differs by several hundred meters between WGS84 and GCJ-02. Conversion: `scripts/geo.py convert --from X --to Y a b`.
- Amap links use gcj: `https://uri.amap.com/marker?position=<lon>,<lat>`; Google links use wgs.
- **Google Earth in China: the imagery is WGS84, the Chinese place-name labels are GCJ-02, and the two are offset by several hundred meters** (v005: a dock's Chinese label landed on the river surface). Place points and read coordinates from the imagery.
- For coordinates read from Chinese map apps or websites, confirm the coordinate system before using them.

## Satellite imagery

| Source | Notes |
|---|---|
| Google satellite tiles | `mt1.google.com/vt/lyrs=s`, WGS84, sharp in China. `tiles.py` default |
| Esri World Imagery | Backup; older in some parts of China; has the Wayback historical archive |
| IGN PNOA (Spain only) | Official orthophoto of Spain, updated several times a year, often sharper and newer than Google outside cities; `tiles.py fetch --source pnoa`, also `sat_scan.py grid --source pnoa`. Historical flights and flight dates: `regions/es/search.md`. Credit "PNOA © IGN" (CC BY 4.0) |
| Google Earth desktop | Historical imagery timeline, tilted 3D (manual use); 3D models in China are old, newly built supertall buildings are often missing |

- The same place at different zoom levels may be imagery from different years and different tilt angles.
- Zoom 17 is about 1.1 m/pixel, for areas; zoom 19 is about 0.28 m/pixel, for single buildings; zoom 7–9 as the base map for `sun.py locate --mosaic`.

## Street view and ground-level imagery

### Baidu panoramas (main source in China)

The endpoints are all at `https://mapsv0.bdimg.com/`, need no key, and must be accessed directly:

| Purpose | Parameters |
|---|---|
| Nearest panorama to a point | `?qt=qsdata&x=<bdmc x>&y=<bdmc y>` |
| Panorama info (date, location, all points along the road, historical versions) | `?qt=sdata&sid=<panoid>` |
| Render a perspective view by heading | `?qt=pr3d&panoid=<id>&heading=<compass angle>&pitch=<pitch>&fovy=<vertical FOV>&width=<≤1024>&height=<>` |

- heading is a compass bearing, 0 = due north, clockwise; a width over 1024 returns 404.
- Covers urban arterial roads and many roads inside industrial zones; almost nothing inside residential compounds. Captures are mostly from 2017–2019, so new buildings aren't visible.
- Place search on map.baidu.com triggers a captcha; don't try to get around it; use `poi.py` for place names.

### Other

| Source | Use | Known issues |
|---|---|---|
| Google Street View | Street view outside China, with historical dates; `gsv.py` | Almost none in China; user-uploaded panoramas are filtered because perspective rendering fails. `targets` uses the undocumented z17 coverage layer (`/maps/photometa/ac/v1`); failures are reported and not cached. The layer is incomplete: empty coverage is not evidence against a target; check with `near` |
| Mapillary, KartaView | Crowdsourced street view, rural roads outside China | Almost none in China |
| Tencent Street View | Backup in China | API not yet investigated |
| Map POI photos, hotel/scenic-area photos online, tourist photos | Compare skylines and building shapes when there's no street view | Shooting angle can't be controlled |

## Search

| Source | Good at | How to use |
|---|---|---|
| Baidu image search | Chinese web pages, Weibo, Baijiahao, e-commerce, scenic areas; gives "图中可能是…" ("the image may show…") | `revimg.py` |
| Yandex Images | Buildings, street view, foreign content; gives tags and source sites | `revimg.py` |
| Google Lens | Recognizing "what this is" (species, car models, statues, attractions), often stronger than Baidu and Yandex | Requests from a server's egress IP get challenged for verification; when you have a browser-control tool, use it in the user's browser; the AI Overview will confidently report a place name based on similar images |
| Bing China, Baidu Images, Sogou Images | Chinese-keyword web and image search | `revimg.py --query`; Baidu web search pops up a verification challenge, not used |
| Bing international | Keyword web search outside China, in the local language (local news, listings, Western travel sites) | `revimg.py --query "<words>" --text-engines bingintl` |
| Douyin, Xiaohongshu, Weibo | Influencer check-in spots, scenic areas' official accounts, same-city content | Web search or user assistance |
| Development photo albums on real-estate sites (Anjuke, Fang.com, Loupan.com, etc.) | New housing developments, commercial complexes; albums include signboards | Web search the development name |
| Travel review sites (Tripadvisor, Ctrip) | User photos of statues, parks, attractions | Web search |
| Stock photo libraries (VCG, Getty, Alamy) | Captions carry exact place names and dates | Web search |
| Local government and local media websites | Check the names and sizes of scenic areas, towers, statues | Web search |

| Yandex Images and Bing Images by words | Photos of a described scene outside China, in the local language | `revimg.py --query "<words>" --text-engines yandeximg,bingimg` |

- Bing (web and images) often answers an automated browser with filler: "Plaza Mayor Salamanca" gave salmon sharks and hotels in Delhi. `revimg.py` marks such a search `off topic`: it was not done. Yandex asks for verification after several searches in a row: space them out, and don't bypass it.
- **More engines, by need**: `engines.py list` (data in `data/engines.json`; `--need when` for the date and hour, `--country`, `--access keyless`). `engines.py links --at <lat,lon> --time <local time> --tz <zone>` opens them at the candidate point.

## Place name → coordinates (China)

| Source | Notes |
|---|---|
| 360 Maps search `restapi.map.so.com/newapi` | No key; good coverage of residential compounds, housing developments, shops and organizations, with address and district; coordinates are GCJ-02 (`poi.py` already converts to WGS84); without a city it returns a list of cities nationwide that have same-name results |
| OpenStreetMap Nominatim | Named residential compounds, parks, roads; WGS84 |
| Baidu Maps search suggestions `map.baidu.com/su` | No key; only "city + district + name", no coordinates |
| Baidu Maps place search, Tencent and Amap APIs | Baidu needs a captcha, Tencent and Amap need keys; not used |

## Place name → coordinates (outside China)

- `poi.py "<address or place name>" --sources osm --country <two-letter country code>` (Nominatim, WGS84). When a street address isn't found, drop the house number and search only the street + district name.

## Ground photos (when there's no street view)

| Source | Notes |
|---|---|
| Images from news, encyclopedias, company websites, blogs | First find a name for the facility (OSM name, nearby place name + the local-language word for the facility type), then search; rural factory buildings and abandoned facilities often have only this kind of ground photo |
| Wikimedia Commons search by coordinates | `commons.wikimedia.org/w/api.php?action=query&list=geosearch&gscoord=<lat>|<lon>&gsradius=10000&gsnamespace=6&format=json`, no key; remote areas often have only a few |
| Mapillary | Wide coverage, but the API needs an OAuth token; the scripts don't use it |
| KartaView | API needs no key; very little coverage |

## Thematic maps and structured data

| Source | Use | Known issues |
|---|---|---|
| OpenStreetMap Overpass | Feature co-occurrence, line-to-point, route corridors, line crossings, street-view templates, points along a road, large buildings | `osm.py`; public servers are often busy or rate-limited (the script retries on mirrors; a result with a remark gets a warning that it may be incomplete); **ranges of hundreds of kilometers with a name regex (`[~"name"~...]`) often time out**; drop the regex or query by sub-area; in Chinese counties and townships, buildings and parking are basically empty, and rivers often have only centerlines |
| OpenRailwayMap (openrailwaymap.org) | Railway class, single/double track, electrification, stations | Viewed manually on the web; same data as OSM |
| OpenInfraMap (openinframap.org) | Power lines and voltage, substations | Viewed manually on the web; voltage may be untagged |
| AWS Terrain Tiles (Terrarium) | Global elevation, about 30 m | `terrain.py`; details smaller than a hundred meters are unreliable |
| City open data | Street trees (species, trunk diameter at breast height, location), etc. | Many foreign cities, few Chinese ones |

## Time and weather

| Source | Use |
|---|---|
| `sun.py` (NOAA algorithm, within ≤0.02° of NREL SPA) | Sun position; replaces SunCalc |
| `shade.py` | Hours that fit which spots are in the sun and which in the shade of buildings; replaces ShadeMap when you need the answer in reverse |
| `moon.py` (Meeus, within 0.05° of PyEphem) | Dates and hours that fit the Moon in a night or evening photo |
| `engines.py weather` (Open-Meteo, 1940 to today, hourly) | Check "frozen", "sunny"; with a date, exclude overcast or rainy areas |
| `engines.py day` (NASA, daily since 2000) | Exclude large cloud areas on that day (clearly effective only with typhoons and fronts) |
| `engines.py scenes` (Sentinel-2, every ~5 days since 2015) | Snow, floods, harvests, burnt ground, big works: before or after |
| Flightradar24, FlightAware | Flight history by registration; the paid tier can download KML/CSV tracks |
