# Studio Visual Representation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every Film-created entity actually visible in the Studio 3D viewport — procedural glTF that carries its real colors, a server-side placeholder representation with honest asset lineage, a client-side placeholder for any node without a loadable asset, and a one-click approved way to turn a name from plain Turkish text into a canonical entity.

**Architecture:** Four independent slices. (10) The existing procedural glTF writer starts emitting a `materials` array so the colors it already computes reach the screen. (11) A new `agent_app/film_visual.py` turns a `WorldEntity`'s canonical state into box primitives, writes them as a `SceneAsset` + `WorldAsset` pair and binds them to the entity's scene node — without touching `entity.state["model"]["primary_asset_id"]`. (12) The Studio viewer draws a placeholder mesh for every scene node that has no loadable glTF. (13) The plan schema gains a closed, advisory `suggestions` key that the offline fallback fills with candidate names; a new guarded endpoint applies one suggestion on explicit user approval and the composer renders an approve button per suggestion.

**Tech Stack:** Django 5.x, Python 3, SQLite/dev DB, Django `TestCase`/`SimpleTestCase`, existing Studio HTML/CSS/vanilla JS + three.js, existing `entity_system.py`, `film_planner.py`, `film_views.py`, `media_validation.py`, Node.js behavioural harness in `agent_app/tests_studio_scene_api.py`.

**Spec:** `docs/superpowers/specs/2026-12-06-studio-visual-representation-design.md` (binding). The parent spec `docs/superpowers/specs/2026-12-03-studio-film-world-design.md` still applies where it does not conflict.

## Global Constraints

- The canonical continuity DB stays authoritative: `entity.state["model"]["primary_asset_id"]` keeps meaning *the user/AI-provided primary asset*. A generated placeholder is a **stand-in**, recorded through `node.asset` + `SceneBinding.world_asset` + the `WorldAsset`/`SceneAsset` pair — it is **never** written into canonical state.
- The plan schema stays closed: `PLAN_SCHEMA.additionalProperties` stays `False`. A new key must be explicitly declared, closed, and optional. Unknown keys are still rejected with 4xx and **no DB mutation**.
- `apply_plan` must never apply a suggestion. Suggestions are advisory until the user approves one through the dedicated endpoint.
- Plain Turkish text must never **automatically** create a canonical entity. Only the explicit `"Karakter <name>"` context may create one without approval.
- New endpoints require auth and enforce object ownership: a foreign shot/project/entity/asset id returns **404**.
- Visual generation failures must never fail a plan. A describe/edit that cannot produce a representation still returns 200 with the continuity write intact; the client placeholder covers the gap.
- Preserve existing Studio 3D/Media behavior and existing `/api/scenes/*`, `/api/3d-jobs/*`, media endpoints. Asset-backed nodes must render exactly as before.
- No new third-party dependency, framework, font, stock image or external asset fetch. No network calls.
- Never weaken or delete an existing assertion. Never delete `db.sqlite3`, `db.sqlite3-shm`, `db.sqlite3-wal`.
- Full-suite baseline: the same 6 unrelated admin/middleware/neural failures as before. No new failure is acceptable.

## Review Focus

- **A referenced real asset must reach the viewport.** A Film upload or a 2D→3D conversion stores its asset in the Film **library** scene; the shot scene's payload must still carry it, otherwise the user's own model is silently replaced by a gray placeholder box.
- **A Film entity with no user asset must still be visible.** A describe that creates "Arda" must leave at least one drawable object bound to Arda's node; otherwise the viewport shows only background/grid again.
- **The colors a prompt states must survive to the pixels.** "kırmızı tişört" must end up as a `baseColorFactor`/`material.color` that is actually red-ish, not the loader's default flat color and not the skin tone of every other part.
- **A canonical state field must not be hijacked by a placeholder.** After a describe, `entity.state["model"]["primary_asset_id"]` must still be `null` for a placeholder-backed entity, and the entity's real asset (once uploaded/converted) must take over the node.
- **An approved suggestion must be exactly one entity.** Clicking "Arda'yı sahneye ekle" creates one `WorldEntity` named Arda with one node, one representation, and one revision — never two, never a duplicate on a second click.
- **Nothing may be drawn for a node the user hid.** `visible: false` nodes, camera nodes, light nodes and non-visual entity kinds (`sound`, `image`) must produce neither a glTF object nor a placeholder mesh.

---

## File Structure

- Modify: `agent_app/entity_system.py` — `_make_gltf` (emit `materials` + `primitive.material`), new public `build_boxes_gltf`.
- Create: `agent_app/film_visual.py` — **new, single responsibility:** canonical `WorldEntity` state → box primitives → glTF, and the DB helper that creates and records the placeholder representation. Pure color/geometry rules live here, DB writes live in `ensure_entity_representation`.
- Modify: `agent_app/film_planner.py` — `_upsert_entity_node` (call `film_visual`, grid placement), `PLAN_SCHEMA` (+ `suggestions`), `build_fallback_plan` (+ candidate detection), `apply_plan` (return `suggestions`).
- Modify: `agent_app/film_views.py` — new `film_shot_suggestion_apply_api` view; describe/edit envelope carries `suggestions`.
- Modify: `agent_app/urls.py` — register `/api/film/shots/<shot_id>/suggestions/apply/`.
- Modify: `agent_app/templates/agent_app/studio.html` — `state.placeholderObjectMap`, `buildScenePlaceholder`, `loadAssetsForScene`, `applyNodeTransformToViewer`, `syncPhysicsBodiesFromScene`, composer suggestion container + handler.
- Create: `agent_app/tests_entity_gltf.py` — glTF material tests (Task 10).
- Create: `agent_app/tests_film_visual.py` — representation + placement + lineage tests (Task 11).
- Modify: `agent_app/tests_film_planner.py` — `suggestions` schema + fallback detection tests (Task 13).
- Modify: `agent_app/tests_film_world_api.py` — suggestion apply endpoint tests (Task 13).
- Modify: `agent_app/tests_studio_scene_api.py` — placeholder harness scenario + composer suggestion scenario (Tasks 12 and 13).

---

### Task 10: Procedural glTF carries its colors

**Files:**
- Modify: `agent_app/entity_system.py` (`_make_gltf`, currently lines 256-395; add `build_boxes_gltf` next to it)
- Test: `agent_app/tests_entity_gltf.py` (new)

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces:
  ```python
  # agent_app/entity_system.py
  def build_boxes_gltf(boxes: list[dict], name: str = "Model") -> dict:
      """Build a glTF 2.0 dict from explicit box primitives.

      boxes: [{"center": [x,y,z], "size": [sx,sy,sz],
               "color": [r,g,b,a],  # optional, default [0.8, 0.8, 0.85, 1.0]
               "name": str}]        # optional
      """
  ```
  The returned dict has a top-level `materials` array; every mesh primitive
  carries `"material": <index into that array>`.

- [ ] **Step 1: Write the failing tests**

Create `agent_app/tests_entity_gltf.py`:

```python
"""Procedural glTF material coverage.

The procedural writer used to emit POSITION/NORMAL only, so every computed
part color was dropped and the loader painted the whole model with one flat
default material. These tests pin the colors to the glTF.
"""

from django.test import SimpleTestCase

from agent_app import entity_system
from agent_app.media_validation import _validate_gltf_json_obj


class GltfMaterialTests(SimpleTestCase):
    def test_materials_are_emitted_and_referenced_by_every_primitive(self):
        gltf = entity_system.build_boxes_gltf(
            [
                {"name": "head", "center": [0, 1.7, 0], "size": [0.22, 0.24, 0.22],
                 "color": [0.86, 0.76, 0.68, 1.0]},
                {"name": "chest", "center": [0, 1.2, 0], "size": [0.34, 0.28, 0.20],
                 "color": [0.8, 0.1, 0.1, 1.0]},
            ],
            name="Arda",
        )
        self.assertTrue(_validate_gltf_json_obj(gltf))
        self.assertEqual(len(gltf["materials"]), 2)
        colors = [
            tuple(m["pbrMetallicRoughness"]["baseColorFactor"])
            for m in gltf["materials"]
        ]
        self.assertIn((0.86, 0.76, 0.68, 1.0), colors)
        self.assertIn((0.8, 0.1, 0.1, 1.0), colors)
        for mesh in gltf["meshes"]:
            for primitive in mesh["primitives"]:
                self.assertIn(primitive["material"], range(len(gltf["materials"])))

    def test_identical_colors_share_a_single_material(self):
        gltf = entity_system.build_boxes_gltf(
            [
                {"name": "a", "color": [0.8, 0.1, 0.1, 1.0]},
                {"name": "b", "color": [0.8, 0.1, 0.1, 1.0]},
                {"name": "c", "color": [0.1, 0.8, 0.1, 1.0]},
            ],
            name="Props",
        )
        self.assertEqual(len(gltf["materials"]), 2)

    def test_zero_to_255_colors_are_normalized_to_zero_to_one(self):
        gltf = entity_system.build_boxes_gltf(
            [{"name": "a", "color": [255, 0, 0, 255]}], name="Red"
        )
        factor = gltf["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"]
        self.assertEqual([round(v, 4) for v in factor], [1.0, 0.0, 0.0, 1.0])

    def test_out_of_range_components_are_clamped(self):
        gltf = entity_system.build_boxes_gltf(
            [{"name": "a", "color": [1.5, -0.2, 0.3, 2.0]}], name="Odd"
        )
        factor = gltf["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"]
        self.assertEqual([round(v, 4) for v in factor], [1.0, 0.0, 0.3, 1.0])

    def test_materials_are_matte(self):
        gltf = entity_system.build_boxes_gltf(
            [{"name": "a", "color": [0.5, 0.5, 0.5, 1.0]}], name="Grey"
        )
        pbr = gltf["materials"][0]["pbrMetallicRoughness"]
        self.assertEqual(pbr["metallicFactor"], 0.0)
        self.assertEqual(pbr["roughnessFactor"], 0.85)

    def test_humanoid_boxes_keep_their_skin_tone_in_a_material(self):
        skeleton = {
            "bones": [
                {"name": "head", "head": [0, 1.7, 0], "tail": [0, 1.9, 0]},
                {"name": "chest", "head": [0, 1.3, 0], "tail": [0, 1.1, 0]},
            ]
        }
        boxes = entity_system.humanoid_boxes_from_skeleton(skeleton)
        gltf = entity_system.build_boxes_gltf(boxes, name="Human")
        self.assertGreaterEqual(len(gltf["materials"]), 1)
        factor = gltf["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"]
        self.assertEqual([round(v, 4) for v in factor], [0.86, 0.76, 0.68, 1.0])
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_entity_gltf -v 2
```
Expected: ERROR/FAIL — `AttributeError: module 'agent_app.entity_system' has no attribute 'build_boxes_gltf'`.

- [ ] **Step 3: Implement `build_boxes_gltf` and the material emission**

In `agent_app/entity_system.py`:

1. Add a module-level color normalizer next to `_make_gltf`:

```python
def _normalize_gltf_color(color):
    """Return an RGBA color in the 0..1 range accepted by glTF.

    A color whose components all sit in 0..1 is used as is. A color whose
    components all sit in 0..255 and where at least one is above 1 is a byte
    color and is divided by 255. Anything else (a negative component, a value
    above 255, a non-numeric component) is garbage and is clamped component
    by component instead of being rescaled.
    """
    values = []
    for value in list(color or [])[:4]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = 0.0
        values.append(number)
    while len(values) < 3:
        values.append(0.0)
    if len(values) == 3:
        values.append(1.0)
    if all(0.0 <= value <= 1.0 for value in values):
        return [min(1.0, max(0.0, value)) for value in values]
    if all(0.0 <= value <= 255.0 for value in values) and any(value > 1.0 for value in values):
        return [min(1.0, max(0.0, value / 255.0)) for value in values]
    return [min(1.0, max(0.0, value)) for value in values]
```

With this rule the three pinned cases are:
- `[0.86, 0.76, 0.68, 1.0]` → unchanged (all in 0..1).
- `[255, 0, 0, 255]` → `[1.0, 0.0, 0.0, 1.0]` (byte color).
- `[1.5, -0.2, 0.3, 2.0]` → `[1.0, 0.0, 0.3, 1.0]` (garbage → clamped, not rescaled).

2. Inside `_make_gltf`, add a `materials` list next to `buffer_views, accessors, meshes`, and a helper that interns a color into a material index:

```python
materials = []
material_index_by_color = {}

def material_index_for(color):
    normalized = _normalize_gltf_color(color or [0.8, 0.8, 0.85, 1.0])
    key = tuple(round(value, 6) for value in normalized)
    existing = material_index_by_color.get(key)
    if existing is not None:
        return existing
    index = len(materials)
    materials.append(
        {
            "name": "material_%d" % index,
            "pbrMetallicRoughness": {
                "baseColorFactor": normalized,
                "metallicFactor": 0.0,
                "roughnessFactor": 0.85,
            },
        }
    )
    material_index_by_color[key] = index
    return index
```

3. In `add_mesh_for_box`, set the primitive material:

```python
meshes.append(
    {
        "name": box.get("name", "mesh_%d" % mesh_idx),
        "primitives": [
            {
                "attributes": {"POSITION": acc_pos, "NORMAL": acc_nor},
                "material": material_index_for(box.get("color")),
                "mode": 4,
            }
        ],
    }
)
```

4. Add `"materials": materials` to the returned glTF dict. When `primitive_boxes` is empty the default box still gets the default material, so `materials` is never empty.

5. Add the public helper:

```python
def build_boxes_gltf(boxes, name="Model"):
    """Build a glTF 2.0 dict from explicit box primitives.

    Each box is ``{"center": [x,y,z], "size": [sx,sy,sz], "color": [r,g,b,a],
    "name": str}``; ``color`` and ``name`` are optional.
    """
    return _make_gltf(list(boxes or []), name=name or "Model")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_entity_gltf -v 2
```
Expected: PASS — 6 tests OK.

- [ ] **Step 5: Run the regression suites that touch the procedural writer**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_entity_jobs_api agent_app.tests_scene_features agent_app.tests_film_assets_api agent_app.tests_studio_security -v 1
```
Expected: PASS — all OK, no failures.

- [ ] **Step 6: Commit**

```bash
git add agent_app/entity_system.py agent_app/tests_entity_gltf.py
git commit -m "fix(entity): carry procedural glTF colors in materials"
```

---

### Task 11: Server-side Film entity representation

**Files:**
- Create: `agent_app/film_visual.py`
- Modify: `agent_app/film_planner.py` (`_upsert_entity_node`, currently lines 1135-1183)
- Modify: `agent_app/film_world.py` (`project_entity_to_node_components`, currently lines 329-389) — project the entity kind into `components.identity.kind` so the client can tell a sound node from a visible one
- Modify: `agent_app/scene_views.py` (`_serialize_scene`, currently lines 355-368) — deliver the assets the scene's nodes actually reference
- Test: `agent_app/tests_film_visual.py` (new)

**Interfaces:**
- Consumes: `entity_system.build_boxes_gltf(boxes, name) -> dict` and `entity_system.write_gltf_asset(gltf_dict, user, scene, base_name) -> SceneAsset` from Task 10. `build_boxes_gltf` takes boxes shaped `{"name": str, "center": [x,y,z], "size": [sx,sy,sz], "color": [r,g,b,a]}`.
- Produces (all in `agent_app/film_visual.py`):
  ```python
  COLOR_NAMES: dict[str, list[float]]   # canonical color name -> RGBA 0..1

  def resolve_entity_colors(entity) -> tuple[list[float], list[float]]:
      """Return (outfit_color, skin_color) as RGBA 0..1."""

  def build_entity_boxes(entity) -> list[dict]:
      """Return box primitives for the entity; [] when it has no visual form."""

  def build_entity_gltf(entity) -> dict | None:
      """Return a glTF dict for the entity, or None when it has no visual form."""

  def ensure_entity_representation(entity, scene, project, user):
      """Return the stand-in WorldAsset for the entity, or None.

      Returns the entity's existing generated stand-in when it already has
      one, otherwise creates the SceneAsset + WorldAsset pair. Returns None
      when the entity already has a primary asset, has no visual form, or
      the representation cannot be written. Never raises for a write failure.
      """
  ```
- Produces (in `agent_app/film_planner.py`): `canonical_color_name(name) -> str` — the public wrapper over the existing Turkish → English color vocabulary.

- [ ] **Step 1: Write the failing unit tests for the pure rules**

Create `agent_app/tests_film_visual.py` with the pure-rule tests first (the
DB-backed tests come in Step 6):

```python
"""Film entity visual representation coverage."""

from django.test import SimpleTestCase

from agent_app import film_visual


class FilmVisualRuleTests(SimpleTestCase):
    def test_character_gets_a_box_mannequin_with_skin_and_outfit_parts(self):
        entity = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": "red"}},
        })
        boxes = film_visual.build_entity_boxes(entity)
        self.assertEqual(len(boxes), 7)
        names = {box["name"] for box in boxes}
        self.assertIn("head", names)
        self.assertIn("torso", names)
        colors = {tuple(box["color"]) for box in boxes}
        self.assertEqual(len(colors), 2)

    def test_prop_gets_a_single_box(self):
        entity = _Entity(kind="prop", state={})
        boxes = film_visual.build_entity_boxes(entity)
        self.assertEqual(len(boxes), 1)

    def test_sound_and_image_have_no_visual_form(self):
        self.assertEqual(film_visual.build_entity_boxes(_Entity(kind="sound", state={})), [])
        self.assertEqual(film_visual.build_entity_boxes(_Entity(kind="image", state={})), [])
        self.assertIsNone(film_visual.build_entity_gltf(_Entity(kind="sound", state={})))

    def test_outfit_color_name_is_resolved_to_rgba(self):
        entity = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": "red"}},
        })
        outfit, skin = film_visual.resolve_entity_colors(entity)
        self.assertGreater(outfit[0], outfit[1])
        self.assertGreater(outfit[0], outfit[2])
        self.assertEqual([round(v, 2) for v in skin], [0.86, 0.76, 0.68])

    def test_explicit_render_material_color_wins(self):
        entity = _Entity(kind="prop", state={
            "render": {"material": {"color": [0.1, 0.2, 0.3, 1.0]}},
            "appearance": {"outfit": {"tshirt": "red"}},
        })
        outfit, _skin = film_visual.resolve_entity_colors(entity)
        self.assertEqual([round(v, 3) for v in outfit], [0.1, 0.2, 0.3, 1.0])

    def test_unknown_color_name_falls_back_to_the_default_outfit(self):
        entity = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": "turkuaz"}},
        })
        outfit, _skin = film_visual.resolve_entity_colors(entity)
        self.assertEqual(outfit, film_visual.DEFAULT_OUTFIT)

    def test_a_turkish_color_alias_resolves_to_the_same_rgba(self):
        turkish = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": "kırmızı"}},
        })
        english = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": "red"}},
        })
        self.assertEqual(
            film_visual.resolve_entity_colors(turkish)[0],
            film_visual.resolve_entity_colors(english)[0],
        )

    def test_outfit_object_with_a_color_key_is_unwrapped(self):
        entity = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": {"color": "red", "material": "cotton"}}},
        })
        outfit, _skin = film_visual.resolve_entity_colors(entity)
        self.assertGreater(outfit[0], outfit[1])
        self.assertGreater(outfit[0], outfit[2])

    def test_outfit_rgb_array_is_used_as_is(self):
        entity = _Entity(kind="character", state={
            "appearance": {"outfit": {"tshirt": [0.1, 0.2, 0.3, 1.0]}},
        })
        outfit, _skin = film_visual.resolve_entity_colors(entity)
        self.assertEqual([round(v, 3) for v in outfit], [0.1, 0.2, 0.3, 1.0])

    def test_appearance_colors_map_is_a_color_source(self):
        entity = _Entity(kind="character", state={
            "appearance": {"colors": {"shirt": "blue"}},
        })
        outfit, _skin = film_visual.resolve_entity_colors(entity)
        self.assertGreater(outfit[2], outfit[0])

    def test_appearance_skin_overrides_the_default_skin(self):
        entity = _Entity(kind="character", state={
            "appearance": {"skin": {"color": [0.2, 0.1, 0.1, 1.0]}},
        })
        _outfit, skin = film_visual.resolve_entity_colors(entity)
        self.assertEqual([round(v, 3) for v in skin], [0.2, 0.1, 0.1, 1.0])
```

The `_Entity` helper is a tiny stand-in with the attributes `film_visual`
reads (`kind`, `state`, `components`, `canonical_name`):

```python
class _Entity:
    def __init__(self, kind="character", state=None, components=None, name="Arda"):
        self.kind = kind
        self.state = state or {}
        self.components = components or {}
        self.canonical_name = name
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_visual -v 2
```
Expected: ERROR — `ModuleNotFoundError: No module named 'agent_app.film_visual'`.

- [ ] **Step 3: Implement `agent_app/film_visual.py`**

Create the module with exactly these members:

```python
"""Procedural visual representation for canonical Film world entities.

A Film entity is a canonical ``WorldEntity``; it has no ``EntityClass`` and
no model file. This module turns its canonical state into box primitives so
the Studio viewport can draw it, and records the result as a real
``SceneAsset`` / ``WorldAsset`` pair.

The generated representation is a *stand-in*. It is bound to the scene node
and to the scene binding, but it is never written into
``entity.state["model"]["primary_asset_id"]``: that field keeps meaning the
user/AI provided primary asset.
"""

import logging

from . import entity_system
from .models import WorldAsset

logger = logging.getLogger(__name__)

# Canonical color names -> RGBA 0..1. The names match the canonical values
# produced by ``film_planner._COLORS`` ("kirmizi" -> "red").
COLOR_NAMES = {
    "red": [0.85, 0.15, 0.15, 1.0],
    "blue": [0.20, 0.35, 0.85, 1.0],
    "green": [0.20, 0.70, 0.30, 1.0],
    "yellow": [0.95, 0.80, 0.15, 1.0],
    "black": [0.08, 0.08, 0.08, 1.0],
    "white": [0.92, 0.92, 0.92, 1.0],
    "purple": [0.55, 0.25, 0.75, 1.0],
    "orange": [0.95, 0.50, 0.15, 1.0],
    "pink": [0.95, 0.55, 0.70, 1.0],
    "gray": [0.55, 0.55, 0.58, 1.0],
}

DEFAULT_SKIN = [0.86, 0.76, 0.68, 1.0]
DEFAULT_OUTFIT = [0.35, 0.42, 0.62, 1.0]
DEFAULT_PROP = [0.70, 0.70, 0.75, 1.0]
DEFAULT_SET = [0.30, 0.33, 0.36, 1.0]

NON_VISUAL_KINDS = {"sound", "image"}
```

`resolve_entity_colors(entity)` reads, in this order:
1. `state["render"]["material"]["color"]` → the outfit color;
2. the first `state["appearance"]["outfit"]` entry, in the key priority order `tshirt, shirt, coat, jacket, dress, skirt, pants, shoes, hat, accessories` → the outfit color;
3. the first `state["appearance"]["colors"]` entry, keys in alphabetical order → the outfit color;
4. `state["appearance"]["material"]["color"]` → the outfit color;
5. otherwise the kind default (`DEFAULT_OUTFIT` for character, `DEFAULT_PROP` for prop/vehicle/other, `DEFAULT_SET` for set).

The skin color is `state["appearance"]["skin"]` when present, otherwise `DEFAULT_SKIN`.

**Every color value in the canonical schema has one of three shapes**, and all three must resolve:
- a **color name string** (`"red"`, `"kırmızı"`) → looked up case-insensitively in `COLOR_NAMES`; an unknown name falls through to the next source;
- an **RGB(A) array** (`[0.8, 0.1, 0.1, 1.0]`) → used as is;
- an **object with a `color` key** (`{"color": "red", "material": "cotton"}`) → the `color` value is resolved with the two rules above.

The outfit entry itself may be any of the three shapes, so the resolver must unwrap an object before looking at its `color`. The same three-shape rule applies to `state["appearance"]["skin"]`.

**Color names may be Turkish.** `film_planner._COLORS` already owns the Turkish → English color vocabulary (`"kırmızı" -> "red"`, `"kirmizi" -> "red"`, `"mavi" -> "blue"`, …) and a real planner may write either spelling into the canonical state. Do **not** duplicate that table in `film_visual`. Instead:

1. Add a small public helper to `agent_app/film_planner.py` next to `_COLORS`:

   ```python
   def canonical_color_name(name):
       """Return the canonical English color name for a color word.

       Unknown words are returned case-folded and unchanged, so the caller
       can decide what to do with them.
       """
       key = str(name or "").strip().casefold()
       return _COLORS.get(key, key)
   ```

2. In `film_visual`, resolve a color name through it with a **deferred** import (the module-level import would be circular because `film_planner` imports `film_visual`):

   ```python
   def _canonical_color_name(name):
       """Map a color word to a key of ``COLOR_NAMES`` ("" when unknown)."""
       key = str(name or "").strip().casefold()
       if not key:
           return ""
       if key in COLOR_NAMES:
           return key
       from . import film_planner  # deferred: film_planner imports film_visual
       return film_planner.canonical_color_name(key)
   ```

   A name that resolves to a key outside `COLOR_NAMES` (for example `"turkuaz"`) is **unknown**: the resolver falls through to the next color source.

`build_entity_boxes(entity)` returns:
- `character`: **exactly 7 boxes** with these names: `head`, `torso`, `hips`, `arm_l`, `arm_r`, `leg_l`, `leg_r`. The `head` box uses the skin color; the other six use the outfit color. Geometry: `head` is 0.22×0.24×0.22 centered at y=1.70; `torso` is 0.34×0.28×0.20 centered at y=1.20; `hips` is 0.32×0.16×0.20 centered at y=0.92; `arm_l`/`arm_r` are 0.10×0.45×0.10 centered at x=-0.27 / +0.27, y=1.20; `leg_l`/`leg_r` are 0.12×0.80×0.12 centered at x=-0.09 / +0.09, y=0.40. Every box starts at or above y=0 so it stands on the ground.
- `prop` / `vehicle` / `other`: one box, size 0.6×0.6×0.6, centered at y=0.30, using the outfit color.
- `set`: one box, size 4×0.2×4, centered at y=0.10, using the outfit color.
- `sound` / `image`: `[]`.

`build_entity_gltf(entity)` returns `entity_system.build_boxes_gltf(boxes, name=entity.canonical_name)` or `None` when `build_entity_boxes` returns `[]`.

`ensure_entity_representation(entity, scene, project, user)`:
1. Return `None` when `entity.state.get("model", {}).get("primary_asset_id")` is set (a real asset already exists).
2. Return `None` when the entity kind has no visual form.
3. **Reuse an existing stand-in** before creating anything: if the entity already has a `WorldAsset` with `source="generated"` that still has a `scene_asset`, return that one instead of creating a second file. This makes the function idempotent even if the caller reaches it before the scene-binding fallback has run.
4. Build the glTF; return `None` when there is none.
5. `scene_asset = entity_system.write_gltf_asset(gltf, user=user, scene=scene, base_name=entity.canonical_name)`; then set `scene_asset.metadata = {**(scene_asset.metadata or {}), "placeholder": True, "generator": "film_visual"}` and save it.
6. Create the `WorldAsset`:
   ```python
   WorldAsset.objects.create(
       project=project,
       world_entity=entity,
       scene_asset=scene_asset,
       name=entity.canonical_name,
       kind="3d_model",
       source="generated",
       status="ready",
       analysis={"placeholder": True, "generator": "film_visual"},
   )
   ```
7. Wrap steps 5-6 in `try/except Exception`; on failure log a warning and return `None`. **Never raise.**

Notes:
- `entity.state` may be any JSON value; read it defensively (`state = entity.state if isinstance(entity.state, dict) else {}`).
- The stand-in is stored in the **shot scene** (`scene`), so the scene payload carries it without any extra work. The canonical `entity.state["model"]["primary_asset_id"]` is never touched.
- A real asset that arrives later wins: the caller resolves `model.primary_asset_id` **before** asking for a stand-in.

- [ ] **Step 4: Run the rule tests to verify they pass**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_visual -v 2
```
Expected: PASS — every rule test OK (there are 12 of them).

- [ ] **Step 5: Write the failing DB-backed tests**

Add to `agent_app/tests_film_visual.py` a `FilmVisualDatabaseTests(TestCase)` class that exercises the real endpoints. It must create an authenticated user (the app's own `agent_app.models.User` with `email`/`username`), a `FilmProject`, a `FilmSequence`, a `FilmShot`, and then call the describe endpoint with the JWT access cookie, following the pattern of `agent_app/tests_film_world_api.py` (`_auth` sets `client.cookies["emog_at"] = tokens.create_access_token(user)`).

Tests to add:

1. `test_describe_creates_a_placeholder_asset_and_binds_it_to_the_node`
   - Describe with the message `"Karakter Arda kirmizi tişört giyiyor"`.
   - Assert the response is 200 and the scene has exactly one node named `Arda`.
   - Assert `SceneAsset.objects.filter(scene=scene).count() == 1` and its `file_type == "gltf"`.
   - Assert the node's `asset_id` equals that `SceneAsset.id`.
   - Assert the glTF file parses as JSON and contains a `materials` array with at least one entry whose `baseColorFactor` is red-dominant (`r > g and r > b`).
2. `test_placeholder_is_recorded_as_a_world_asset_with_lineage`
   - Assert exactly one `WorldAsset` for the entity with `kind == "3d_model"`, `source == "generated"`, `status == "ready"`, `world_entity_id == entity.id`, `scene_asset_id == scene_asset.id`, and `analysis["placeholder"] is True`.
3. `test_placeholder_never_writes_the_canonical_primary_asset`
   - Assert `entity.state.get("model", {}).get("primary_asset_id")` is still `None` after the describe.
4. `test_reapplying_the_same_plan_does_not_create_a_second_asset`
   - Describe the same message again (same shot) and assert `SceneAsset.objects.filter(scene=scene).count() == 1` and `WorldAsset.objects.filter(world_entity=entity).count() == 1`.
5. `test_entity_with_a_real_primary_asset_gets_no_placeholder`
   - Create a `WorldAsset` (kind `3d_model`, source `upload`, status `ready`) + `SceneAsset` for the entity, set `entity.state["model"]["primary_asset_id"]` to the WorldAsset id, then describe an edit that touches the entity; assert no additional `SceneAsset` was created and the node's `asset_id` is the real asset.
6. `test_sound_entity_gets_no_representation`
   - Apply a plan to the shot through `film_planner.apply_plan` (same ownership arguments as the API view). The plan must satisfy `PLAN_SCHEMA`, so it carries every required key:

     ```python
     plan = {
         "entities": [{"name": "Ruzgar", "kind": "sound", "state_patch": {}}],
         "scene_updates": {},
         "timeline_actions": [],
         "notes": [],
     }
     film_planner.apply_plan(plan, project=project, shot=shot, user=user, source="prompt")
     ```

   - Assert the `WorldEntity` of kind `sound` exists, its scene node has `asset_id is None`, and no `SceneAsset` was created for that entity.
7. `test_new_entities_are_placed_on_distinct_grid_slots`
   - Describe `"Karakter Arda kirmizi tişört giyiyor"` and then `"Karakter Elif mavi gömlek giyiyor"` on the same shot.
   - Assert the two nodes' `components["transform"]["position"]` differ, and that the first is `[-2.4, 0.0, -1.2]` and the second `[-0.8, 0.0, -1.2]`.
8. `test_a_manually_moved_node_keeps_its_position`
   - Describe once, set the node's `components["transform"]["position"]` to `[5.0, 0.0, 5.0]`, save it, then describe the same message again; assert the position is still `[5.0, 0.0, 5.0]` and no second `SceneAsset` was created.
9. `test_explicit_canonical_position_wins_over_the_grid`
   - Create an entity whose canonical state has `state["transform"]["position"] = [1.0, 0.0, 2.0]`, apply a plan touching it, and assert the node's projected position is `[1.0, 0.0, 2.0]`.
10. `test_node_identity_carries_the_entity_kind`
    - Describe a character, then assert the node's `components["identity"]["kind"]` is `"character"`.
11. `test_canonical_transform_overrides_a_manual_node_position`
    - Describe once, move the node to `[5.0, 0.0, 5.0]`, then set the entity's canonical `state["transform"]["position"]` to `[1.0, 0.0, 2.0]` and describe again; assert the node's position is `[1.0, 0.0, 2.0]`.
12. `test_scene_payload_delivers_the_asset_a_node_references`
    - Create a `SceneAsset` in the Film **library** scene (not the shot scene), bind it to the entity's node through a `WorldAsset`, then call `_serialize_scene(shot.scene, include_children=True)` and assert the asset id is in the payload's `assets` list.
13. `test_scene_payload_still_lists_the_scenes_own_assets`
    - Create a `SceneAsset` directly on the shot scene and assert it is in the payload's `assets` list together with the node-referenced one, with no duplicates.
14. `test_scene_payload_never_leaks_a_foreign_users_asset`
    - Create a node on the shot scene whose asset belongs to another user; assert the asset is **not** in the payload's `assets` list and the node keeps its `asset_id`.

- [ ] **Step 6: Run the DB tests to verify they fail**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_visual -v 2
```
Expected: FAIL — no `SceneAsset` is created for the Film entity (the node has no asset).

- [ ] **Step 7: Wire the representation into `_upsert_entity_node`**

In `agent_app/film_planner.py`, add `from . import film_visual` to the module imports and change `_upsert_entity_node`:

1. **Ask for a stand-in only after the real-asset resolution has finished.** The current code resolves `world_asset` in two places: the `model.primary_asset_id` lookup at the top, and the `binding.world_asset_id` fallback inside the `else:` branch of the binding lookup. Insert the new block **after that whole `if binding is None: ... else: ...` block** — immediately before `if world_asset is not None and world_asset.world_entity_id is None:` — so an entity that already has a stand-in bound to its scene binding is never given a second one:

```python
    if world_asset is None:
        # A Film entity has no model file of its own. Give it a procedural
        # stand-in so the viewport can draw it, and record the stand-in as a
        # real asset pair. The canonical primary asset stays untouched.
        world_asset = film_visual.ensure_entity_representation(
            entity, scene, project=project, user=user
        )
```

2. After `components = project_entity_to_node_components(entity)` and before `node.components = components`, add the deterministic placement:

```python
    if binding_created_now and _has_explicit_position(entity) is False:
        components["transform"]["position"] = _grid_slot(scene)
```

where `binding_created_now` is a local flag set to `True` in the `if binding is None:` branch and `False` in the `else:` branch, and the helpers are module-level functions in `film_planner.py`:

```python
def _has_explicit_position(entity):
    """True when the canonical state carries an explicit transform position."""
    state = entity.state if isinstance(entity.state, dict) else {}
    transform = state.get("transform")
    if not isinstance(transform, dict):
        return False
    position = transform.get("position")
    return isinstance(position, (list, tuple)) and len(position) == 3


def _explicit_transform_keys(entity):
    """Return the transform keys the canonical world sets explicitly.

    A key is explicit when either the entity's canonical state or its
    canonical components carry it. A key that is only a projection default
    is not explicit, so the node's own value survives.
    """
    keys = set()
    for source in (entity.components, entity.state):
        if not isinstance(source, dict):
            continue
        transform = source.get("transform")
        if isinstance(transform, dict):
            keys.update(key for key in transform if key in DEFAULT_TRANSFORM)
    return keys


def _grid_slot(scene):
    """Return the deterministic grid position for a newly bound entity."""
    index = SceneBinding.objects.filter(scene=scene).count()
    return [
        (index % 4) * 1.6 - 2.4,
        0.0,
        (index // 4) * 1.6 - 1.2,
    ]
```

Note: the slot index is the number of **existing** bindings of the scene at the moment the new one is created, so the first entity gets index 0 (`[-2.4, 0.0, -1.2]`) and the second index 1 (`[-0.8, 0.0, -1.2]`). `_grid_slot` is called **before** the new binding is saved, so the new binding is not counted.

`DEFAULT_TRANSFORM` lives in `agent_app/film_world.py` — add it to the existing `from .film_world import (...)` list.

3. Keep everything else in `_upsert_entity_node` unchanged: `node.asset = world_asset.scene_asset if world_asset is not None else None`, `binding.world_asset = world_asset`, the `world_entity` back-fill and the binding save.

4. **Preserve a manual node transform.** `_upsert_entity_node` replaces `node.components` wholesale, so a node the user moved would lose its position on the next plan. Capture the previous node transform before the replacement and carry it over. The precedence is **per transform key**: a key the canonical world sets explicitly wins; otherwise the node's own value survives; otherwise the projection default is used.

```python
    previous_transform = (
        copy.deepcopy(node.components.get("transform"))
        if isinstance(node.components, dict) and isinstance(node.components.get("transform"), dict)
        else None
    )
    components = project_entity_to_node_components(entity)
    ...
    if previous_transform:
        explicit = _explicit_transform_keys(entity)
        merged = dict(previous_transform)
        for key, value in (components.get("transform") or {}).items():
            if key in explicit or key not in merged:
                merged[key] = copy.deepcopy(value)
        components["transform"] = merged
```

(`copy` is already imported in `film_planner.py`.) This runs **after** the grid placement of item 2: a **newly created** node has no previous transform, so it keeps the grid slot, while an existing node keeps the position the user gave it. The canonical transform still wins when it is explicit.

- [ ] **Step 7b: Project the entity kind into the node components**

In `agent_app/film_world.py`, in `project_entity_to_node_components`, add one line after `identity["world_entity_id"] = str(entity.id)`:

```python
    identity["kind"] = entity.kind
```

The client uses it to avoid drawing a placeholder box for a `sound` or `image` entity. `film_planner._validate_scene_bindings` only checks `stable_id` and `world_entity_id`, so this addition is safe. Do **not** change any other key of the projected identity.

- [ ] **Step 7c: Deliver the assets a scene's nodes reference**

In `agent_app/scene_views.py`, `_serialize_scene(scene, request=None, include_children=False)` currently returns only `scene.assets` (the assets whose scene FK is this scene). A Film upload or 2D→3D conversion stores its asset in the Film **library** scene, so the referenced asset never reaches the viewport (proven by `.superpowers/sdd/2026-12-06-studio-visual-representation-plan/asset_delivery_probe_report.txt`: the shot scene's payload had `assets: []` while the node pointed at a library asset).

Change the `include_children` branch so the payload carries the scene's own assets **and** the assets its nodes reference, deduped by id and filtered by ownership:

```python
    if include_children:
        nodes = list(scene.nodes.all().order_by("sort_order", "created_at"))
        assets = {}
        for asset in scene.assets.all().order_by("-created_at"):
            assets[asset.id] = asset
        for node in nodes:
            asset = getattr(node, "asset", None)
            if asset is None:
                continue
            if asset.user_id != scene.user_id:
                continue
            assets.setdefault(asset.id, asset)
        data["assets"] = [
            _serialize_asset(asset, request)
            for asset in sorted(assets.values(), key=lambda item: item.created_at, reverse=True)
        ]
        data["nodes"] = [_serialize_node(n, request) for n in nodes]
```

Rules:
- an asset whose `user_id` differs from the scene owner is **never** delivered (test 14);
- an asset that is already one of the scene's own assets is not duplicated (test 13);
- the ordering stays "newest first", matching the current `-created_at` ordering;
- the `include_children=False` branch is untouched.

Run the existing scene API tests after this change:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_scene_api agent_app.tests_scene_features -v 1
```
Expected: PASS. If an existing test asserted the exact asset list of a scene payload, update it to the new contract — never delete it.

- [ ] **Step 8: Run the DB tests to verify they pass**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_visual -v 2
```
Expected: PASS — all tests OK.

- [ ] **Step 9: Run the Film regression suites**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_world_api agent_app.tests_film_planner agent_app.tests_film_assets_api -v 1
```
Expected: PASS — no failures. Any test that asserted "a Film entity has no scene asset" must be updated to the new contract (a placeholder asset now exists) — update the assertion, never delete the test.

- [ ] **Step 10: Commit**

```bash
git add agent_app/film_visual.py agent_app/film_planner.py agent_app/film_world.py agent_app/scene_views.py agent_app/tests_film_visual.py
git commit -m "feat(film): give world entities a procedural representation"
```

---

### Task 12: The viewer draws a placeholder for every asset-less node

**Files:**
- Modify: `agent_app/templates/agent_app/studio.html`
  - `state` object (~line 626) — add `placeholderObjectMap`
  - `clearCurrentRoot()` (~line 778)
  - `applyNodeTransformToViewer(nodeId, components)` (~line 847)
  - `syncPhysicsBodiesFromScene()` (~line 535)
  - `loadAssetsForScene(sceneData, guard=null)` (~line 876)
  - new `buildScenePlaceholder(node)` next to `loadAssetsForScene`
- Test: `agent_app/tests_studio_scene_api.py` (extend the Node harness)

**Interfaces:**
- Consumes: nothing from earlier tasks (independent of Task 11).
- Produces (in `agent_app/templates/agent_app/studio.html`):
  ```js
  // state gains: placeholderObjectMap: {},   // nodeId -> THREE.Object3D

  function buildScenePlaceholder(node) {
      // Returns a THREE.Mesh (BoxGeometry(1,1,1) + MeshStandardMaterial) for a
      // node that has no loadable glTF, or null when the node must not be drawn.
      // Returns null when: node is missing, node.visible === false,
      // node.node_type is 'camera' or 'light',
      // node.components.identity.kind is 'sound' or 'image',
      // or node.components is missing.
      // Color: node.components.render.material.color when it is an array,
      //         otherwise [0x8a/255, 0x8f/255, 0x98/255, 1].
      // Scale: node.components.transform.scale when present, otherwise 0.6.
      // Position/rotation come from node.components.transform.
      // The resolved RGBA color is also stored in mesh.userData.placeholderColor
      // so a test can read it without depending on THREE.Color internals.
  }
  ```

- [ ] **Step 1: Add the harness stubs and the failing scenario**

In `agent_app/tests_studio_scene_api.py`, inside `FILM_BEHAVIOUR_HARNESS`:

1. **Extend** the `THREE` stub with the geometry/material/mesh classes the placeholder needs. The harness already declares `class StubGroup` and `const THREE = { Group: StubGroup };` — **replace that existing block** with the one below. Do **not** declare `StubGroup` or `THREE` a second time: the harness is assembled as one module (`const moduleSource = harness + scenarios;`), so a duplicate declaration is a `SyntaxError` that breaks every scenario.

   The existing block to replace is:

   ```js
   class StubGroup {
     constructor() { this.name = ''; this.children = []; }
     add(...nodes) { this.children.push(...nodes); }
   }
   const THREE = { Group: StubGroup };
   ```

   Replace it with:

   ```js
   class StubVector3 {
     constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
     fromArray(arr) { if (Array.isArray(arr)) { this.x = Number(arr[0] || 0); this.y = Number(arr[1] || 0); this.z = Number(arr[2] || 0); } return this; }
     set(x, y, z) { this.x = x; this.y = y; this.z = z; return this; }
   }
   class StubEuler {
     constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
     set(x, y, z) { this.x = x; this.y = y; this.z = z; return this; }
   }
   class StubObject3D {
     constructor() {
       this.name = '';
       this.position = new StubVector3();
       this.rotation = new StubEuler();
       this.scale = new StubVector3(1, 1, 1);
       this.children = [];
       this.userData = {};
     }
     add(...nodes) { this.children.push(...nodes); }
   }
   class StubGroup extends StubObject3D {}
   class StubBoxGeometry { constructor(...args) { this.args = args; this.type = 'BoxGeometry'; } }
   class StubMaterial { constructor(params = {}) { Object.assign(this, params); this.type = 'MeshStandardMaterial'; } }
   class StubMesh extends StubObject3D {
     constructor(geometry, material) { super(); this.geometry = geometry; this.material = material; this.type = 'Mesh'; }
   }
   class StubColor {
     constructor(r = 0, g = 0, b = 0) { this.r = r; this.g = g; this.b = b; }
   }
   const THREE = {
     Group: StubGroup,
     Object3D: StubObject3D,
     BoxGeometry: StubBoxGeometry,
     MeshStandardMaterial: StubMaterial,
     Mesh: StubMesh,
     Color: StubColor,
   };
   ```

   The production `loadAssetsForScene` also calls `root.position.fromArray(...)` on the object the `GLTFLoader` stub returns, so the fixture the scenario installs must be a `StubObject3D` (or an object with the same `position`/`rotation`/`scale`/`userData` surface).

2. Extract the new production function next to the existing extractions:

```js
const buildScenePlaceholderSrc = extractFunction(raw, 'function buildScenePlaceholder(');
```
and include `${buildScenePlaceholderSrc}` in the harness body.

3. Add a scenario to the harness `SCENARIOS` map in the Python test class:

```python
"finding8_assetless_nodes_get_a_placeholder_mesh": (
    "finding8_assetless_nodes_get_a_placeholder_mesh"
),
```

The map is asserted by count in `test_every_finding_has_a_committed_behavioural_scenario` (`self.assertEqual(len(self.SCENARIOS), 14)`) — bump that number to **15** when you add the scenario.

4. Add the scenario implementation in the harness switch: it must call the real `loadAssetsForScene` with a scene that has one asset-backed node and three asset-less nodes (one visible character-ish node with a `render.material.color` array, one `visible: false` node, one node whose `components.identity.kind` is `"sound"`), then report:
   - `placeholder_count` — the number of entries in `state.placeholderObjectMap`
   - `placeholder_color` — the `userData.placeholderColor` array of the visible placeholder
   - `placeholder_position` — its position array
   - `hidden_placeholder` — whether the hidden node got a placeholder
   - `sound_placeholder` — whether the sound node got a placeholder
   - `assetless_placeholder_ids` — the node ids that got a placeholder
   - `asset_node_has_placeholder` — whether the asset-backed node got one

   The scenario must install a `gltfHandler` that returns `{ scene: new StubObject3D() }` for the asset-backed node's URL, so the real loader path populates `state.assetObjectMap` and the asset-backed node is correctly skipped. A scene payload without that fixture would leave the map empty and the asset-backed node would wrongly receive a placeholder.

- [ ] **Step 2: Write the failing Python test**

Add to `StudioFilmConsoleBehaviourTests`:

```python
    def test_finding8_assetless_nodes_get_a_placeholder_mesh(self):
        details = self._run_scenario("finding8_assetless_nodes_get_a_placeholder_mesh")
        self.assertEqual(details.get("placeholder_count"), 1)
        self.assertEqual(details.get("assetless_placeholder_ids"), ["node-visible"])
        self.assertEqual(details.get("hidden_placeholder"), False)
        self.assertEqual(details.get("sound_placeholder"), False)
        self.assertEqual(details.get("asset_node_has_placeholder"), False)
        self.assertEqual(details.get("placeholder_color"), [0.2, 0.4, 0.9, 1.0])
        self.assertEqual(details.get("placeholder_position"), [1.5, 0.0, -2.0])
```

Also add the matching structural guard to `StudioFilmConsoleRound3GuardTests` (or a new `StudioFilmConsoleRound4GuardTests` class) asserting that the template contains `function buildScenePlaceholder(`, `placeholderObjectMap` and that `loadAssetsForScene` references it — so the invariant is still checked when no Node runtime is available.

- [ ] **Step 3: Run the test to verify it fails**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_scene_api -v 2
```
Expected: FAIL — `missing function buildScenePlaceholder(` from the harness.

- [ ] **Step 4: Implement the placeholder in the template**

In `agent_app/templates/agent_app/studio.html`:

1. In the `state` object, add `placeholderObjectMap: {}, // nodeId -> THREE.Object3D` next to `assetObjectMap`.

2. Add the production function next to `loadAssetsForScene`:

```js
function buildScenePlaceholder(node) {
  if (!node || node.visible === false) return null;
  const nodeType = String(node.node_type || 'object').toLowerCase();
  if (nodeType === 'camera' || nodeType === 'light') return null;
  if (!node.components) return null;
  const comps = node.components;
  const identity = comps.identity || {};
  const entityKind = String(identity.kind || '').toLowerCase();
  if (entityKind === 'sound' || entityKind === 'image') return null;
  const render = comps.render || {};
  const material = render.material || {};
  const raw = Array.isArray(material.color) ? material.color : null;
  const color = raw && raw.length >= 3
    ? [Number(raw[0]) || 0, Number(raw[1]) || 0, Number(raw[2]) || 0, raw.length > 3 ? Number(raw[3]) : 1]
    : [0x8a / 255, 0x8f / 255, 0x98 / 255, 1];
  const geometry = new THREE.BoxGeometry(1, 1, 1);
  const mesh = new THREE.Mesh(
    geometry,
    new THREE.MeshStandardMaterial({ color: new THREE.Color(color[0], color[1], color[2]), roughness: 0.85, metalness: 0 })
  );
  mesh.name = node.name || 'Node';
  mesh.userData.nodeId = node.id;
  mesh.userData.placeholder = true;
  mesh.userData.placeholderColor = color;
  const transform = comps.transform || {};
  if (Array.isArray(transform.position)) mesh.position.fromArray(transform.position);
  if (Array.isArray(transform.rotation)) mesh.rotation.set(transform.rotation[0] || 0, transform.rotation[1] || 0, transform.rotation[2] || 0);
  const scale = Array.isArray(transform.scale) ? transform.scale : null;
  if (scale) mesh.scale.fromArray(scale);
  else mesh.scale.set(0.6, 0.6, 0.6);
  return mesh;
}
```

The harness stub must provide `THREE.Color` with a `(r, g, b)` constructor that keeps the three components (see the `StubColor` class in Step 1).

3. In `loadAssetsForScene`, reset the map next to `state.assetObjectMap = {}`:
   `state.placeholderObjectMap = {};`

   Then **restructure** the function so the placeholder loop runs **after** the glTF loading loop. This ordering is the point of the task: the loop skips a node whose asset actually loaded (`state.assetObjectMap[aid]`), and at that moment the map is populated. Running the loop *before* the loader would give every asset-backed node a placeholder box on top of its real model.

   The current body is:

   ```js
     const assets = (sceneData.assets || []).filter(a => a.file_type === 'gltf' && a.url);
     if (!assets.length) {
       setStatus('Sahne yüklendi (glTF varlık yok). Bir glTF/glb yükleyin.');
       return true;
     }

     const loader = new GLTFLoader();
     let loaded = 0;
     for (const asset of assets) { ... }
     if (typeof guard === 'function' && !guard(sceneId)) return false;
     if (loaded > 0) {
       frameObject(group);
       setStatus(`Sahne yüklendi: ${loaded} glTF varlık görüntüleniyor.`);
     } else {
       setStatus('glTF varlıkları yüklenemedi (dosya erişimi/CORS/format kontrol edin).');
     }
     return true;
   ```

   Change it to:

   ```js
     const assets = (sceneData.assets || []).filter(a => a.file_type === 'gltf' && a.url);
     const loader = new GLTFLoader();
     let loaded = 0;
     for (const asset of assets) { ...unchanged... }
     if (typeof guard === 'function' && !guard(sceneId)) return false;

     // Every node that has no loaded glTF still gets a visible stand-in.
     let placeholderCount = 0;
     for (const node of (sceneData.nodes || [])) {
       const aid = node.asset_id || node.components?.mesh?.asset_id;
       if (aid && state.assetObjectMap[aid]) continue;
       const placeholder = buildScenePlaceholder(node);
       if (!placeholder) continue;
       state.placeholderObjectMap[node.id] = placeholder;
       group.add(placeholder);
       placeholderCount++;
     }

     if (loaded > 0) {
       frameObject(group);
       setStatus(`Sahne yüklendi: ${loaded} glTF varlık görüntüleniyor` + (placeholderCount ? `, ${placeholderCount} geçici temsil` : '') + '.');
     } else if (assets.length) {
       setStatus('glTF varlıkları yüklenemedi (dosya erişimi/CORS/format kontrol edin).');
     } else {
       setStatus('Sahne yüklendi (glTF varlık yok). Bir glTF/glb yükleyin.');
     }
     return true;
   ```

   Notes:
   - the old `if (!assets.length) { ...; return true; }` **early return is removed** — otherwise a scene with no glTF asset would never draw its placeholders. Its status text moves into the final `else` branch, so the message the user sees for an asset-less scene is unchanged.
   - the asset-loading loop and the `guard` checks stay exactly as they are, including the stale-loader guard before the placeholder loop.
   - `frameObject(group)` still runs only when at least one glTF loaded, so a placeholder-only scene is not auto-framed. Leave that as is.
   - `state.placeholderObjectMap` is keyed by **node id**, while `state.assetObjectMap` is keyed by **asset id**.

4. In `applyNodeTransformToViewer`, resolve the object through both maps:

```js
function applyNodeTransformToViewer(nodeId, components) {
  if (!currentRoot || !state.currentScene) return;
  const node = (state.currentScene.nodes || []).find(n => n.id === nodeId);
  if (!node) return;
  const aid = node.asset_id || components?.mesh?.asset_id;
  const obj = (aid ? state.assetObjectMap[aid] : null) || state.placeholderObjectMap[nodeId] || null;
  if (!obj) return;
  ...
}
```

(the rest of the function body stays as is).

5. In `clearCurrentRoot`, add `state.placeholderObjectMap = {};` next to `currentRoot = null;`.

6. In `syncPhysicsBodiesFromScene`, resolve the object the same way:

```js
    const obj = (node.asset_id ? state.assetObjectMap[node.asset_id] : null) || state.placeholderObjectMap[node.id] || null;
```

- [ ] **Step 5: Run the test to verify it passes**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_scene_api -v 2
```
Expected: PASS — the new test OK and all 14 existing Film console scenarios still OK.

- [ ] **Step 6: Run the Studio regression suites and the JS syntax check**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_scene_api agent_app.tests_studio_security agent_app.tests_scene_features agent_app.tests_text_encoding -v 1
```
Expected: PASS — no failures.

JS syntax check: extract the module script and run `node --check` on it, or run the existing checker
`node C:\Users\Administrator\AppData\Local\Temp\2\opencode\check_studio_js.mjs agent_app\templates\agent_app\studio.html`
if that file still exists. Expected: no syntax errors.

- [ ] **Step 7: Commit**

```bash
git add agent_app/templates/agent_app/studio.html agent_app/tests_studio_scene_api.py
git commit -m "feat(studio): draw placeholders for asset-less scene nodes"
```

---

### Task 13: One-click approved entity from plain text

**Files:**
- Modify: `agent_app/film_planner.py` — `PLAN_SCHEMA` (~line 462), `build_fallback_plan` (~line 923), `apply_plan` return dict (~line 1486), new `_fallback_suggestions`
- Modify: `agent_app/film_views.py` — new `film_shot_suggestion_apply_api`, describe/edit envelope
- Modify: `agent_app/urls.py` — register the route
- Modify: `agent_app/templates/agent_app/studio.html` — suggestion container, render + apply
- Test: `agent_app/tests_film_planner.py`, `agent_app/tests_film_world_api.py`, `agent_app/tests_studio_scene_api.py`

**Interfaces:**
- Consumes: `film_planner.apply_plan(plan, *, project, shot, user, source, message)` and `film_views._shot_for_user(shot_id, user)`.
- Produces:
  ```python
  # agent_app/film_planner.py
  def build_fallback_suggestions(message: str, snapshot: dict) -> list[dict]:
      """Return advisory entity suggestions.

      Each suggestion is {"name": str, "kind": str, "label": str}.
      kind is always "character"; label is "<name> karakterini sahneye ekle".
      At most 3 suggestions, in first-mention order.
      """
  ```
  ```python
  # agent_app/film_views.py
  def film_shot_suggestion_apply_api(request, shot_id):
      """POST /api/film/shots/<shot_id>/suggestions/apply/

      Body: {"name": str, "kind": str}.  Returns the same envelope as
      describe/edit: {"ok": True, "shot": ..., "scene": ..., "timeline": ...,
      "camera": ..., "continuity": ..., "updated_entity_ids": [...],
      "notes": [...], "suggestions": [...]}.
      """
  ```

- [ ] **Step 1: Write the failing planner tests**

Add to `agent_app/tests_film_planner.py`:

1. `test_plan_schema_accepts_a_closed_optional_suggestions_array`:
   - `validate_plan({**empty_plan(), "suggestions": [{"name": "Arda", "kind": "character", "label": "x"}]})` succeeds.
   - `validate_plan({**empty_plan(), "suggestions": [{"name": "Arda", "kind": "character", "extra": 1}]})` raises `ValueError`.
   - `validate_plan({**empty_plan(), "suggestions": [{"name": "Arda", "kind": "nope"}]})` raises `ValueError`.
   - `validate_plan({**empty_plan(), "surprise": []})` still raises `ValueError` (the schema stays closed).
2. `test_fallback_suggests_a_candidate_name_without_creating_an_entity`:
   - `build_fallback_plan("Arda bahçede duruyor", snapshot, shot)` returns a plan whose `entities` list is **empty** and whose `suggestions` list contains `{"name": "Arda", "kind": "character", ...}`.
   - The snapshot used here must not contain an entity named `Arda` — otherwise `_fallback_name` treats the word as an edit of a known entity and creates one.
3. `test_fallback_does_not_suggest_stopwords_colors_or_existing_entities`:
   - For the message `"The Bright ışık Kırmızı tişört Arda"` with a snapshot that already contains an entity named `Arda`, the suggestions contain no `The`, `Bright`, `Kırmızı` or `Arda`.
4. `test_fallback_suggestions_are_capped_at_three`:
   - A message with five capitalized names yields at most three suggestions, in first-mention order.
5. `test_fallback_suggestions_are_empty_for_a_message_without_candidates`:
   - `"telefonu açık"` yields no suggestions.
6. `test_a_configured_planner_also_gets_advisory_suggestions`:
   - Call `build_plan_or_fallback(message="Arda bahçede duruyor", snapshot=<empty>, shot=shot, user=user)` with `settings.FILM_PLANNER` set to a callable that returns a valid plan **without** a `suggestions` key; assert the returned plan carries the `Arda` suggestion.

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_planner -v 2
```
Expected: FAIL — the `suggestions` key is rejected by the closed schema.

- [ ] **Step 3: Add the closed `suggestions` key to the plan schema**

In `agent_app/film_planner.py`, add to `PLAN_SCHEMA["properties"]` (and **not** to `required`):

```python
        "suggestions": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "kind"],
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 200},
                    "kind": {"type": "string", "enum": [choice[0] for choice in WorldEntity.KIND_CHOICES]},
                    "label": {"type": "string", "maxLength": 200},
                },
            },
        },
```

The manual validator (`_manual_schema_validate`) must support `maxItems` for arrays — if it does not, add it; otherwise the `jsonschema` path and the manual path would disagree.

- [ ] **Step 4: Implement the candidate detection**

In `agent_app/film_planner.py`, add:

```python
_SUGGESTION_STOPWORDS = frozenset({
    "the", "a", "an", "in", "on", "at", "i", "im", "my", "and", "but", "then",
    "when", "while", "after", "before", "bright", "light", "dark", "camera",
    "scene", "shot", "film", "studio", "render", "model", "asset", "ok",
    "hayir", "evet", "bir", "bu", "su", "ve", "ile", "icin", "da", "de",
    "dolayi", "sonra", "once", "yani", "gibi", "kadar", "hangi", "her",
    "bazi", "tamam", "lutfen", "istersen",
})


def build_fallback_suggestions(message, snapshot):
    """Return advisory entity suggestions for names the offline fallback saw.

    A suggestion is never applied on its own: the user has to approve it.
    """
    if not isinstance(message, str) or not isinstance(snapshot, dict):
        return []
    existing = {name.casefold() for name in _snapshot_entity_names(snapshot)}
    blocked = set(_SUGGESTION_STOPWORDS)
    blocked.update(str(key).casefold() for key in _COLORS)
    blocked.update(str(value).casefold() for value in _COLORS.values())
    blocked.update(str(target).casefold() for target in _COLOR_TARGETS)
    blocked.discard("")
    suggestions = []
    seen = set()
    for token in re.findall(r"[^\W\d_]+", message, flags=re.UNICODE):
        if len(token) < 3 or not token[0].isupper():
            continue
        if len(token) > 1 and token.isupper():
            continue
        folded = token.casefold()
        if folded in blocked or folded in existing or folded in seen:
            continue
        seen.add(folded)
        suggestions.append(
            {"name": token, "kind": "character", "label": "%s karakterini sahneye ekle" % token}
        )
        if len(suggestions) >= 3:
            break
    return suggestions
```

`re` must be imported in `film_planner.py` (add it if it is not already).

- [ ] **Step 5: Return the suggestions from the fallback and from `apply_plan`**

1. In `build_fallback_plan`, add `"suggestions": build_fallback_suggestions(message, snapshot)` to the dict passed to `validate_plan`.
2. In `build_plan_or_fallback`, attach the same advisory suggestions when a **configured** planner is used, so the composer shows them no matter which planner produced the plan. A planner that already returned its own `suggestions` keeps them:

   ```python
       plan = build_fallback_plan(message, snapshot, shot)
       ...
       plan = validate_plan(plan)
       if not plan.get("suggestions"):
           suggestions = build_fallback_suggestions(message, snapshot)
           if suggestions:
               plan = validate_plan({**plan, "suggestions": suggestions})
       return plan
   ```

   The suggestions stay **advisory**: they are returned to the caller and never written into the canonical world.
3. In `apply_plan`, add `"suggestions": copy.deepcopy(clean.get("suggestions") or [])` to the returned result dict. `apply_plan` must **not** write anything for a suggestion.

- [ ] **Step 6: Run the planner tests to verify they pass**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_planner -v 2
```
Expected: PASS — all tests OK.

- [ ] **Step 7: Write the failing endpoint tests**

Add to `agent_app/tests_film_world_api.py`:

1. `test_suggestion_apply_creates_the_entity_node_and_representation`
   - POST `/api/film/shots/<shot_id>/suggestions/apply/` with `{"name": "Arda", "kind": "character"}`.
   - Assert 200, `ok` is true, exactly one `WorldEntity` named `Arda` exists, the scene has one node named `Arda`, and the node has a `SceneAsset` (the Task 11 placeholder).
2. `test_suggestion_apply_rejects_an_unknown_kind`
   - POST with `{"name": "Arda", "kind": "dragon"}` → 400 and no entity created.
3. `test_suggestion_apply_requires_auth`
   - POST without the access cookie → 401 and no entity created.
4. `test_suggestion_apply_returns_404_for_a_foreign_shot`
   - POST with another user's shot id → 404 and no entity created.
5. `test_suggestion_apply_is_idempotent_for_the_same_name`
   - POST twice with the same name → exactly one `WorldEntity`, one node, one `SceneAsset`.
6. `test_describe_response_carries_suggestions_without_creating_entities`
   - POST describe with `"Arda bahçede duruyor"` → 200, `suggestions` contains `Arda`, and no `WorldEntity` named `Arda` exists.
7. `test_suggestion_apply_reuses_an_existing_same_kind_entity`
   - Create a `WorldEntity` named `Arda` of kind `character` in the project, then POST the suggestion `{"name": "Arda", "kind": "character"}`.
   - Assert 200, still exactly **one** `WorldEntity` named `Arda` (no duplicate), and the shot's scene has a node named `Arda`.
8. `test_suggestion_apply_rejects_an_existing_entity_of_a_different_kind`
   - Create a `WorldEntity` named `Arda` of kind `prop`, then POST `{"name": "Arda", "kind": "character"}`.
   - Assert 400 and that the existing entity's kind is still `prop` (no silent rebind).

- [ ] **Step 8: Run the endpoint tests to verify they fail**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_world_api -v 2
```
Expected: FAIL — 404 (the route does not exist yet).

- [ ] **Step 9: Implement the endpoint**

1. In `agent_app/film_views.py`, add:

```python
@require_http_methods(["POST"])
def film_shot_suggestion_apply_api(request, shot_id):
    """Apply one approved entity suggestion to an owned shot."""
    user, err = _require_user(request)
    if err:
        return err
    shot = _shot_for_user(shot_id, user)

    data, err = _read_json(request, error_code="invalid_request")
    if err:
        return err
    if not isinstance(data, dict):
        return _json_error("suggestion must be a JSON object", status=400, code="invalid_request")
    name = data.get("name")
    kind = data.get("kind") or "character"
    if not isinstance(name, str) or not name.strip():
        return _json_error("suggestion name must be a non-empty string", status=400, code="invalid_request")
    name = name.strip()[:200]
    if kind not in {choice[0] for choice in WorldEntity.KIND_CHOICES}:
        return _json_error("unsupported suggestion kind", status=400, code="invalid_request")

    plan = {
        "entities": [{"name": name, "kind": kind, "state_patch": {}}],
        "scene_updates": {},
        "timeline_actions": [],
        "notes": [],
    }
    try:
        with transaction.atomic():
            result = apply_plan(
                plan,
                project=shot.project,
                shot=shot,
                user=user,
                source="edit",
                message=None,
            )
            shot.refresh_from_db()
            payload = {"ok": True, "shot": _serialize_shot(shot), **result}
            response = JsonResponse(payload)
    except ValueError as exc:
        logger.info("Film suggestion could not be applied: %s", exc)
        return _json_error("Suggestion could not be applied", status=400, code="invalid_plan")
    return response
```

Use the same imports the describe/edit view already uses (`transaction`, `JsonResponse`, `WorldEntity`, `apply_plan`, `_serialize_shot`, `_json_error`, `_require_user`, `_shot_for_user`, `require_http_methods`). If `WorldEntity` is not imported in `film_views.py`, import it.

2. In `agent_app/urls.py`, register the route next to the existing film shot routes:

```python
path('api/film/shots/<str:shot_id>/suggestions/apply/', film_views.film_shot_suggestion_apply_api, name='film_shot_suggestion_apply_api'),
```

- [ ] **Step 10: Run the endpoint tests to verify they pass**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_world_api -v 2
```
Expected: PASS — all tests OK.

- [ ] **Step 11: Write the failing composer tests**

In `agent_app/tests_studio_scene_api.py`:

1. Add a harness scenario `finding9_suggestion_button_creates_the_entity` that drives the real Film console code: it renders a suggestion button for `Arda`, clicks it, and reports the request URL, method, body, the resulting scene node count and the remaining suggestion count.

   Harness facts the scenario must respect:
   - the harness `StubNode` has **no** `click()` method — dispatch the event with `button.dispatch('click', { preventDefault() {} })`;
   - find the button through `filmEl('film-suggestions').children` and pick the child whose `dataset.name === 'Arda'`;
   - the harness `api` stub records `opts.body` **as it is**, and the production `filmApi` JSON-stringifies the body, so the recorded body is a **string** — the Python test has to parse it;
   - `state.currentScene` / the scene payload come from the `apiHandler` the scenario installs.

2. Add the Python test:

```python
    def test_finding9_suggestion_button_creates_the_entity(self):
        details = self._run_scenario("finding9_suggestion_button_creates_the_entity")
        self.assertEqual(details.get("method"), "POST")
        self.assertTrue(details.get("url", "").endswith("/suggestions/apply/"))
        body = json.loads(details.get("body") or "{}")
        self.assertEqual(body.get("name"), "Arda")
        self.assertEqual(details.get("suggestions_after"), 0)
```

3. Add a structural guard asserting the template contains `film-suggestions`, `suggestions/apply/` and `function filmRenderSuggestions(`.
4. The `SCENARIOS` map assertion (`self.assertEqual(len(self.SCENARIOS), 14)`) goes to **15** for this scenario, and the **16** for the one Task 12 added — check the current number in the file and set it to the real total.

- [ ] **Step 12: Run the composer tests to verify they fail**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_scene_api -v 2
```
Expected: FAIL — the composer has no suggestion UI.

- [ ] **Step 13: Implement the composer UI**

In `agent_app/templates/agent_app/studio.html`:

1. Add the container inside the composer form, after the `#film-status` paragraph and before `#film-notes`:

```html
          <div id="film-suggestions" class="film-suggestions" aria-live="polite"></div>
```

2. Extend `filmState` with `suggestions: []` and `suggestionPending: false` and `suggestionRequest: 0`.

3. Add the render function (no `innerHTML` — build the buttons with `document.createElement` and `textContent`):

```js
function filmRenderSuggestions(suggestions) {
  const host = filmEl('film-suggestions');
  if (!host) return;
  const clean = Array.isArray(suggestions) ? suggestions.filter(item => item && item.name) : [];
  filmState.suggestions = clean;
  host.replaceChildren();
  if (!clean.length) return;
  const label = document.createElement('span');
  label.className = 'film-suggestions-label';
  label.textContent = 'Sahnede olabilir:';
  host.appendChild(label);
  for (const suggestion of clean) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn-secondary btn-sm';
    button.textContent = suggestion.label || (suggestion.name + ' karakterini sahneye ekle');
    button.dataset.name = suggestion.name;
    button.dataset.kind = suggestion.kind || 'character';
    button.addEventListener('click', () => applyFilmSuggestion(suggestion.name, suggestion.kind || 'character'));
    host.appendChild(button);
  }
}
```

4. Add the apply handler:

```js
async function applyFilmSuggestion(name, kind) {
  if (!filmState.shot || filmState.suggestionPending) return;
  const shotId = filmState.shot.id;
  const projectId = filmState.project?.id || null;
  const shotRequest = filmState.shotRequest;
  const request = ++filmState.suggestionRequest;
  const guard = () => request === filmState.suggestionRequest
    && shotRequest === filmState.shotRequest
    && filmState.shot?.id === shotId
    && (!projectId || filmState.project?.id === projectId);
  filmState.suggestionPending = true;
  filmStatus('film-status', name + ' sahneye ekleniyor…', 'pending');
  try {
    const data = await filmApi('/api/film/shots/' + encodeURIComponent(shotId) + '/suggestions/apply/', {
      method: 'POST',
      body: { name, kind },
    });
    if (!guard()) return;
    filmRenderSuggestions([]);
    const applied = await applyFilmPlayableResponse(data, guard);
    if (!applied || !guard()) return;
    await refreshFilmEntities((data.updated_entity_ids || [])[0] || null, guard);
    if (!guard()) return;
    filmRenderShot();
    filmRenderAssets();
    filmRenderContinuity();
    filmStatus('film-status', name + ' sahneye eklendi; sahne ve continuity güncellendi.', 'success');
  } catch (error) {
    if (guard()) filmStatus('film-status', 'Öneri uygulanamadı: ' + filmError(error), 'error');
  } finally {
    if (request === filmState.suggestionRequest) filmState.suggestionPending = false;
  }
}
```

5. Call `filmRenderSuggestions(data.suggestions || [])` in `submitFilmComposer` right after `filmRenderNotes(data.notes);`, and clear the suggestions when the project/shot changes (`filmClearProjectSelection`, `filmClearShotSelection`, `selectFilmProject`, `selectFilmShot`).

6. Add the CSS for `.film-suggestions` / `.film-suggestions-label` in `agent_app/static/css/studio.css` — a flex row with a gap, consistent with the existing Film console styles. **No new font, no stock image.**

- [ ] **Step 14: Run the composer tests to verify they pass**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_studio_scene_api -v 2
```
Expected: PASS — the new test OK and every existing Film console scenario still OK.

- [ ] **Step 15: Run the full Film + Studio regression set**

Run:
```
& "C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe" manage.py test agent_app.tests_film_world_api agent_app.tests_film_planner agent_app.tests_film_assets_api agent_app.tests_studio_scene_api agent_app.tests_studio_security agent_app.tests_studio_entity_jobs_api agent_app.tests_scene_features agent_app.tests_entity_gltf agent_app.tests_film_visual agent_app.tests_text_encoding -v 1
```
Expected: PASS — no failures.

Also run `manage.py check` → `System check identified no issues (0 silenced).` and `git diff --check` → clean.

- [ ] **Step 16: Commit**

```bash
git add agent_app/film_planner.py agent_app/film_views.py agent_app/urls.py agent_app/templates/agent_app/studio.html agent_app/static/css/studio.css agent_app/tests_film_planner.py agent_app/tests_film_world_api.py agent_app/tests_studio_scene_api.py
git commit -m "feat(film): approve entity suggestions with one click"
```

---

## Execution notes

- Tasks 10 → 11 are strictly ordered (Task 11 needs `build_boxes_gltf`).
- Task 12 is independent of Tasks 10-11 and may run in parallel with them, but it shares `agent_app/templates/agent_app/studio.html` with Task 13 — keep them sequential.
- Task 13 depends on Task 11 only for its endpoint test (the applied suggestion produces a placeholder representation); if Task 11 is not yet merged, that single assertion may be deferred, but the endpoint must still create the entity and the node.
- Environment for every command:
  ```
  $env:NVIDIA_API_KEY="nvapi-test-local"; $env:OPENAI_API_KEY="sk-test-local"; $env:SECRET_KEY="test-secret-key"; $env:EMOG_JWT_SECRET="test-jwt-secret"; $env:DEBUG="true"
  ```
  Python: `C:\Users\Administrator\Desktop\emog\.venv\Scripts\python.exe` (the worktree has no `.venv`). Run from the worktree root `C:\Users\Administrator\AppData\Local\Temp\2\opencode\emog-film-world`.
- No live provider is configured, so the real LLM planner round-trip and a successful 2D→3D conversion stay unverified; the `not_configured` path is what the tests cover. Headless Chrome has no WebGL, so the rendered frame is verified through the glTF content and the DOM/harness state, not through a screenshot.
