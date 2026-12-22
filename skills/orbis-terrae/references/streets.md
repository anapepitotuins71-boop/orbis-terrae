# Streets with sparse clues

Use this protocol automatically for generic street scenes without a readable place name or distinctive landmark, with or without network access. Apply it within observation, candidate comparison and falsification; it does not replace the board or the verification rules.

1. Inspect foreground, both street sides and background. Mark details as visible, uncertain or unavailable. Occluded, blurred or out-of-frame is not absent. If tools permit, inspect up to three useful crops alongside the original. Enlargement cannot recover missing text; generative reconstruction is not evidence.
2. Record street structure: apparent slope, bends, T-junctions or crossroads, alleys, medians, sidewalks, building setbacks and facade sequence. Preserve relations such as junction beyond corner building, pole in front, ridge behind. Perspective, focal length and camera tilt make apparent distances and slopes uncertain. Parked cars alone do not establish driving side.
3. Inspect small fixtures: curb profile, drainage, pavement texture, covers, lamp bases and arms, pole and wire arrangements, sign supports, fences, roof and window forms. Describe visible shapes before assigning geography. A common lamp, palm or red roof has little discriminating power alone. Use the existing pattern catalog with its counterexamples rather than inventing country-specific rules.
4. Group support by layout, infrastructure, architecture, environment and text/traffic. Several details on one pole or houses built in one style are correlated, not independent confirmations. Several weak widespread features can remain ambiguous. Consider renovation, ornamental plants, imported vehicles and mirroring. Record uncertainty honestly in the board; do not promote inferred clues to computed evidence.
5. Compare candidates at the supported geographic level using the same features. If web/maps are available and a plausible search area exists, compare junction sequence, bends and building arrangement, then accessible ground images with their date and view direction. Search similarity only proposes a candidate. If imagery is unavailable, mark comparison as not done. Never claim access to maps or street view from a generated link alone.
6. Before naming a confirmed street, match at least three stable features in the same relative order and arrangement in accessible comparison imagery, and consider a competing street. Existing coordinate and camera-position requirements still apply. Document mismatches without excluding an entire district based on one street. After two targeted comparisons add no distinguishing evidence, or while alternatives remain tied, stop at the supported area or report location undetermined; never invent a point, radius or percentage.
7. Give the first assessment before requesting help. If needed, request just the most discriminating input: the original when compression hides detail, a crop of a sign actually present, or a second view of a junction. Do not ask the user to guess a country. Combine multiple photos only when they are established to belong to the same scene or route.

Report street status as confirmed, candidate or undetermined, separately from country/region confidence. Give observable clues, completed checks and what would distinguish the alternatives, not private reasoning. Accuracy gains from this protocol have not been measured.

## From the ground to the sky: OSM plan, then one by one

For a street scene without readable text once the area is small (a radius of 2 km at most, 400–800 m works better) or there is a list of candidate points.

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/groundsky.py kinds                                   # things it knows and their default distances
uv run ${CLAUDE_SKILL_DIR}/scripts/groundsky.py match --area <lat,lon,radius> --photo photo.jpg --fov 67 \
    --see road@0 --see building@-25:5-20 --see open@30:0-60 --see junction@5:20-60 --see church@-10:40-200 --out trials.json
uv run ${CLAUDE_SKILL_DIR}/scripts/groundsky.py test --trials trials.json --out-dir trials/          # one after another until one matches
uv run ${CLAUDE_SKILL_DIR}/scripts/groundsky.py verdict T3 reject --why "four storeys, the photo has two" --trials trials.json
uv run ${CLAUDE_SKILL_DIR}/scripts/groundsky.py verdict T5 confirm --feature "round corner" --feature "iron fence" --feature "roof line" --trials trials.json
```

1. **Describe** at least five things, from both sides of the picture. Buildings, open directions, streets and junctions are the most reliable; trees, lamps and bollards are often not mapped and count little. A wrong direction hides the right place, so leave out what you can't place.
2. **match** gives a search order, not an answer. When several places fit, that is normal: go on to `test`.
3. **test** compares each place with Street View in all directions and stops at the first geometric match (≥15 inliers). The rest are left as "look".
4. **Look at every "look" sheet**, in the order it prints. Few inliers are not a rejection: trees, years and the camera side cause them too. The bottom rows show the street all around, because the view picked as most similar can face the wrong way. Reject with a reason you can see; confirm with three fixed features.
5. After a wrong machine match, `verdict … reject` and run `test` again: it goes on with the next one. A place whose service failed stays untested. When all are rejected, the place isn't among them: widen the area or review the list, don't keep the least bad one.

Measured on 12 photos not used for tuning (old Street View captures in six cities, known 400 m radius): the right spot, within 50 m, was among the first 8 in 3, among the first 30 in 5, and not listed in 7. Of those 5, the one-by-one test matched 2 by itself; a third was recognizable by eye on its sheet. None of about 60 wrong places reached 15 inliers (at most 10). So a miss says nothing about the area, and `match.py rank` over every panorama (`gsv.py cover`) is the alternative when the area is small enough to render whole.
