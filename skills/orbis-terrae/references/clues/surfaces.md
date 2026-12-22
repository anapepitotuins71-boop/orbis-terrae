# Walls, floors, ground and light

Surfaces are weak clues one by one and good ones in combination: a wall finish says which materials were cheap nearby, the floor says which trade and which century, the ground colour says which rock is underneath, and the way light lands says where the camera stands on the globe. Log each one as an `observed` clue with a zoomed crop and let the board weigh them; none of them excludes a place on its own (hard rule 9).

## Look order

1. **Ground first** (it cannot be imported cheaply): soil colour, stones in the field, what the road cut shows. `patterns.py checklist --category ground`. Red, black, white and grey soils each narrow the geology; pair the colour with a lithology map or `terrain.py` before trusting it.
2. **Walls**: material (stone type, brick colour and bond, adobe, timber, whitewash, tile), the finish (render, paint, cladding), the trim and the roof edge. `patterns.py checklist --category walls`. A local stone is a stronger clue than a finish, because a finish travels with fashion and a stone does not.
3. **Floors and paving**: pavement pattern, kerb stone, tile on thresholds and interiors. `patterns.py checklist --category floors`. Pavement patterns are old municipal habits, so they are rarely copied in a place that is not in the same cultural area; interior tiles are copied everywhere.
   With the pavement visible, follow "Searching by the ground" below.
4. **Light**: where the sun is, which way the shadows fall, whether glare and reflections are consistent with the claimed place and time. `patterns.py checklist --category light`, then the `sun.py` commands below.

Record with `board.py pattern <id> --file <crop>`. A pattern you only half see goes in as `board.py clue --status observed` with words, not as an id.

## Searching by the ground

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/paving.py rank photo.jpg --box 0,700,1600,1200 --sheet paving.jpg          # which known design it looks like
uv run ${CLAUDE_SKILL_DIR}/scripts/paving.py flatten photo.jpg --box 0,700,1600,1200 --horizon 410 --fov 67 --out ground.jpg   # view from above, tile size
uv run ${CLAUDE_SKILL_DIR}/scripts/paving.py search photo.jpg --box 0,700,1600,1200 --horizon 410 --query "hexagonal grey tile sidewalk" --out-dir ground/
uv run ${CLAUDE_SKILL_DIR}/scripts/paving.py where floor-gaudi-hexagon --out places.json                    # then board.py add --from places.json
```

- Box only the pavement: walls and people take over the similarity. The horizon row comes from `measure.py survey`.
- On 13 pavements from other panoramas of the same designs, the right one was first in 12 and third in the other. The boxes were adjusted on those same pictures, so expect less on yours. Plain asphalt scored 0.42 at best; below 0.55 it is probably none of them.
- Tile size discriminates between look-alikes. Barcelona's hexagons measured 25 cm in a test with the camera height known; for a hand-held phone add ±15%. Count the tiles on the flattened image: a repeat can span two.
- A design is a clue for a city, never an address, and copies exist (read `counterexamples`). An unknown tile is worth describing in the local language and searching by itself.
- Expect the web search to name the type of tile, rarely the place: with five floors Yandex pointed to the right country once and to the city never, and once to the wrong country (Curitiba read as Lisbon).

## What counterexamples to expect

- **Revival and theme styles**: whitewash, azulejo, half-timber and zellige are copied in resorts, hotels, theme parks and cafés worldwide. Ask whether the building is old and local or new and styled; look at the neighbours.
- **Imported materials**: roof slate, granite kerbs and tiles are shipped. A material only matches a place when it is also in the walls, fences and ground around it.
- **Geology travels in belts, not borders**: terra rossa, laterite, chalk and black soils cross countries. They rank regions; they separate countries only with a second clue.
- **Interiors**: tatami, cement tiles and marble are choices; the cultural area is the useful part, not the country.

## The sun and what it reflects

| You see | Run | What it tells you |
|---|---|---|
| The sun, or a clear shadow, and a candidate place and time | `sun.py overlay --image photo.jpg --at lat,lon --time … --tz … --heading <bearing> --hfov <°> --horizon-row <row>` | A picture of where the sun should be and how it moves through the day on that photo. If the sun is where the picture says (or the shadows point at the marked point), the time and place agree; if not, the heading, the time zone or the place is wrong |
| Fixed solar panels or water heaters, all tilted the same way | `sun.py panel --facing <bearing the panel faces> --tilt <°>` | Hemisphere (panels face the equator) and a latitude band from the tilt. Weak: a roof pitch or an east-west array breaks it |
| A glitter path on water | `sun.py reflect --at … --time … --water` | The path points at the sun's azimuth and sits under it, so it gives the camera heading without any shadow |
| A flash or glare in a window or a car windscreen | `sun.py reflect --at … --time … --glare-seen <bearing you look along>` or `--wall-normal <bearing the glass faces>` | Which way the glass faces (or where its glare falls). Turn it into a wall bearing and check candidate buildings with `geo.py bearings` |
| A shadow of a known object | `measure.py height --shadow-m <length> --sun-elev <°>` | The object's height (or, reversed, the sun elevation from a known height: `sun.py ratio`) |

Limits: glare needs a flat, vertical or horizontal glass face; curved facades and tinted glass smear it. Reflections in water at grazing angles show the opposite bank, so a mirrored skyline in a lake is a second view of the same shore, not a second place. A reflection in a window shows what stands in front of that window: read it as a photo of the photographer's side of the street.
