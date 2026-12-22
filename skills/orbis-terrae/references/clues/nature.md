# Vegetation, climate, soil and terrain

Read this when the photo shows plants, bare ground or relief and the region is still open. It turns "looks Mediterranean" into named observations scored against measured layers. It ranks regions; it never excludes one and never gives a point.

## 1. What to name, most useful first

| Look at | Name it with | Why it separates |
|---|---|---|
| Any plant whose outline you recognise: palms, cacti, pines, crops, a flat-topped tree | `plants.py list --search <word>`, `plants.py show <id>` | A species has a range. "Palm" fits half the tropics, "Canary date palm" does not |
| Bare ground, road cuts, unpaved shoulders | `--soil-color red-soil`, `laterite`, `white-chalk`, `chernozem`, `sandy` | Red is measured from satellite, so it holds for deserts as well as the tropics |
| Rock in cuttings and old walls | `--lithology limestone`, `slate`, `granite`, `volcanic`, `sandstone` | Changes over tens of kilometres; walls use local stone, kerbs don't |
| Skyline | `--relief flat`, `rolling`, `hilly`, `mountain`, `plateau` | Weak alone. Named peaks or a sharp outline → `terrain.py` |
| Season cues | `season.py check`, `--phenology` with `--month` | Only means something with a month |

Rules for naming a plant:

- Zoom in on the crown, the trunk and the way leaves attach before choosing an id, and read its "Confused with" line.
- Not sure between two → `--plant "stone-pine|maritime-pine"`. Not sure at all → use the form (`--flora palm`, `--flora boreal-conifer`) or leave it out. A wrong species is worse than none.
- Note whether it is wild, a crop or planted (street, garden, hotel). Planted trees are under-recorded, so entries marked `planted` move the ranking less.
- One plant seen ten times is one observation.
- White balance, sunset light and wet ground make soil look red. Check a grey or white object in the same light first.

## 2. Score it

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/board.py plant umbrella-thorn --file crop.jpg        # clue + country evidence, capped at 5 for all plants together
uv run ${CLAUDE_SKILL_DIR}/scripts/prior.py --board board.json --relief flat --soil-color red-soil --out prior.json --heatmap heat.png
```

`prior.py` reads the plants already on the board. Read three things in its output: the 80 % set (how much of the world is left), a conflict warning (one of the observations is probably wrong), and the plants that would separate regions 1 and 2.

## 3. Separate the last candidates

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/plants.py contrast RU KZ                 # or two points: contrast 41.6,-1.9 43.6,2.2
uv run ${CLAUDE_SKILL_DIR}/scripts/plants.py near 28.2,-16.6                # what a candidate place should be able to show
```

Go back to the photo and look for those plants. Use `near` to write falsification conditions as "a plant that does not live here is visible", never as "this plant is missing": not seeing one proves nothing.

## 4. What it can't do

- GBIF maps where people recorded plants. Gardens and street trees are under-recorded and some countries have few records. The gaps are filled from neighbours and from the same climate, which is a guess.
- Don't re-rank candidates you already judged from the same landscape with these numbers at full weight: that counts the same observation twice (measured: it made a 40-photo rural set worse).
- The result is a region. The point still needs text, a skyline, infrastructure or imagery.

## 5. What was measured (December 2026)

62 rural street-level photos (OpenStreetView-5M) described without knowing the place, before and after. "Land to search" is the share of the world's land ranked at or above the true cell.

| Set | Measure | Before | Plants | Plants + measured red soil |
|---|---|---|---|---|
| 22 photos with a nameable plant | Land to search, median | 7.1 % | 2.3 % | 2.3 % |
| | Truth inside the 80 % set | 64 % | 86 % | 82 % |
| | True country in the top 5 | 3 | 3 | 3 |
| All 62 | Land to search, median | 12.0 % | 9.5 % | 9.5 % |
| | True country in the top 10 | 11 | 12 | 13 |

On the 14 photos with red soil, the measured colour alone moves the land to search from 23.4 % to 19.8 %: a small gain. A few photos got worse.

- The person who described the photos also wrote the catalogue, and the sets are small. Treat this as a first measurement, not a guarantee.
- These photos have now been used. Don't tune thresholds on them; use new ones.
- It narrows the region. It rarely names the country alone.
