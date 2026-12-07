# content/

One folder per entry: `content/<slug>/entry.json` (+ optional `note.md`). This is the
single source for the frame and the website. The pictures are regenerated from it, so
everything here should be facts about the place, not about a rendering style.

## entry.json

```jsonc
{
  "id": "bay-area/dipsea",          // <collection>/<slug>. slug = folder name = URL: /trailframe/<slug>/
  "kind": "route",                  // route (one line); later maybe trip, place
  "collection": "bay-area",         // region; also the frame's collection. Keys in site.json "collections"
  "area": "Marin",                  // sub-region for filtering. Values in site.json "areas"
  "activity": "hike",               // hike | mtb | ski | bike-tour
  "title": "Dipsea Trail",
  "subtitle": "Mill Valley to Stinson Beach · Mt Tamalpais",
                                    // "<Start> to <End> · <park/area>" for point-to-point,
                                    // "<Loop name> loop · <park>" or "<Trailhead> · <park>" otherwise
  "loop": false,                    // true if it starts and ends at the same place
  "out_and_back": false,            // true if the route is drawn one way but walked/ridden both ways
  "difficulty": "hard",             // easy | moderate | hard | expert (ski: from piste:difficulty)
  "tags": ["coast", "redwoods", "views"],   // vocabulary in site.json "tags"; 1-4 per entry
  "route": { ... },                 // see below
  "days": 2,                        // optional, multi-day trips
  "links": [{"label": "Dipsea Trail on Wikipedia", "url": "https://..."}],  // checked to load
  "note": "",                       // personal note (or note.md)
  "source": "OSM relation 1709551 (Dipsea Race route); dipsea.org lists 7.4 mi"
                                    // how the route was defined + the published distance it was checked against
}
```

### route

- `{"relation": 1709551}`: an OSM route relation (best when it exists and is complete).
- `{"ways_named": "^Peak to Creek - (Upper|Lower)$", "bbox": [w, s, e, n]}`: all OSM ways
  whose name matches, inside the box.
- `{"via": [[lon, lat], ...], "profile": "hiking-mountain"}`: routed along OSM ways by
  BRouter through these points. Profiles: `hiking-mountain` (hikes), `mtb`, `trekking`
  (paved/gravel rides). Every point must come from OSM itself (a trailhead or parking
  node, a junction, a point on the named trail's way, a peak node), never from memory.
  For a loop, repeat the first point at the end.

Check every new or changed entry before committing:

```
cd renderer && uv run python tools/check_entry.py ../content/<slug>/entry.json
```

It prints distance, climb and endpoints, warns about routed ways closed to the
activity (BRouter's `mtb` profile does NOT avoid `bicycle=no`; add waypoints until
the warning is gone), and draws `out/check/<slug>.png`. The
distance should be within about 10% of the published figure named in `source`.
