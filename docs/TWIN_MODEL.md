# Modelling your own site

`web/data/twin_model.json` is the single source of truth for the 3D scene. The
browser builds geometry from it and the backend uses it to resolve which node a
device is mounted on and which zone an alert belongs to — there is no second
copy to keep in sync.

Change the file, then either restart or `POST /api/twin/reload`.

## Coordinates

* Units are metres.
* `x` runs west→east, `z` runs north→south, both starting at the site's
  north-west corner: `0 ≤ x ≤ width`, `0 ≤ z ≤ depth`.
* `y` is **height above the containing floor's `elevation`**, not above ground.

The renderer translates everything by `(-width/2, 0, -depth/2)` so the site
centre sits at the world origin.

## Schema

```jsonc
{
  "site": { "name": "Aether Demo Plant", "units": "meters", "size": [60, 40] },

  "floors": [
    { "id": "F1", "name": "Production floor", "elevation": 0, "height": 7 },
    { "id": "F2", "name": "Mezzanine",        "elevation": 7, "height": 3.5 }
  ],

  "zones": [
    { "id": "Z-PRODUCTION", "name": "Production hall", "floor": "F1",
      "rect": [2, 2, 32, 22],        // x, z, width, depth
      "color": "#2f6f9f", "kind": "production" }
  ],

  "nodes": [
    { "id": "N-CLIMATE-A", "name": "Hall climate north", "floor": "F1",
      "zone": "Z-PRODUCTION",         // optional; inferred from geometry if omitted
      "position": [12, 3.2, 8],       // x, y (above floor), z
      "kind": "climate",
      "metrics": ["temp", "humidity", "co2", "pressure"] }
  ],

  "assets": [
    { "id": "A-PRESS-01", "name": "Press 1 frame", "floor": "F1",
      "position": [8, 1.4, 7],        // centre of the box
      "size": [3.2, 2.8, 3.2],        // width, height, depth
      "color": "#4a5568", "rotation": 0 }   // rotation in degrees about y
  ]
}
```

Only `site.size` and the ids are load-bearing. Every other field has a default,
and a model with no `floors` gets a single ground floor called `F1`.

## Nodes vs devices

A **node** is a physical mounting point in the building; a **device** is the
hardware currently reporting from it. They are linked by `device.twin_node`:

```bash
curl -X PATCH http://127.0.0.1:8000/api/devices/ESP-CLIMATE-01 \
     -H "Content-Type: application/json" \
     -d '{"twin_node": "N-CLIMATE-A"}'
```

or in the dashboard by selecting the device and editing it. Swapping a failed
sensor means re-pointing one field — the node, its history and any rules keyed
on position stay put.

Devices with no `twin_node` (or a stale one) still appear in the device list and
charts; they are simply not drawn in the 3D scene.

## Validation

`GET /api/twin` returns an `issues` array, and `aether.cli doctor` prints the
same list. Checks performed:

* duplicate floor / zone / node ids
* zones, nodes and assets referencing a floor that does not exist
* nodes referencing a zone that does not exist
* nodes sitting outside the site footprint

Issues are warnings, not failures — a model with problems still loads, so a typo
in one node does not black out the whole dashboard. Structural damage (missing
file, malformed JSON, a `position` that is not three numbers) is fatal and
returns 503 with the reason.

## Practical workflow

1. **Trace the floor plan.** Put the north-west corner at the origin and read
   off `size`. A rough rectangle beats a precise nothing.
2. **Block out zones.** These are the coloured pads on the floor; use them for
   areas you would name in conversation ("cold room", "loading dock").
3. **Add assets.** Boxes for machines, racking, cabinets. They exist for visual
   orientation — nobody needs a CAD-accurate press to recognise the shop floor.
4. **Place nodes** where sensors actually hang, with a realistic `y`. The stem
   drawn under each node makes mounting height readable from any angle.
5. **Bind devices**, then reload the page.

## Rendering notes

* Zone colour drives the floor pad and its outline; node colour is derived from
  live state (green / blue / amber / red / grey), not from the model.
* Firing nodes get a pulsing ground halo, sized so it stays visible when the
  camera is far out.
* The floor switch in the top bar isolates one level; "All" shows the whole
  building, with upper slabs drawn semi-transparent.
* Labels show the node name plus its headline reading, and hide automatically
  when a node is behind the camera.
