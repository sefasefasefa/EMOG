# Studio Film World Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Film World first slice to Studio where users can describe a scene, get an immediately playable 3D viewport scene with canonical world entities, edit via a chat box below playback, and ingest/convert 2D-3D assets while preserving continuity across shots.

**Architecture:** Extend the existing Django `agent_app` with a film/world layer on top of `Scene`, `SceneNode`, `SceneAsset`, `EntityClass/Instance`, and `SceneGenerationJob`. A canonical `WorldEntity` stores identity/state/asset lineage; `FilmProject/Sequence/Shot/SceneBinding` connect shots to the same entities. Describe/edit requests go through a strict JSON planner/validator that mutates world state and scene graph, returning a viewport-ready payload. The Studio UI gets a Film mode that reuses the existing 3D viewer/timeline and adds project/shot/entity panels plus a bottom describe/edit chat.

**Tech Stack:** Django 5.x, Python 3, SQLite/dev DB, Django TestCase, existing Studio HTML/CSS/vanilla JS, existing `entity_system.py`, `scene_views.py`, `scene_generation.py`, `media_validation.py`.

**Spec:** `docs/superpowers/specs/2026-12-03-studio-film-world-design.md`

## Global Constraints

- First playback target is **live 3D Studio viewport**; real video render/export is a separate Render action and may be stub/limited in this slice.
- 2D->3D and similar transforms run as **async jobs**; when provider/config is unavailable return explicit not-configured/fallback status, preserving entity lineage.
- Describe/edit output is **schema-validated JSON plan only**; never apply free-form LLM text directly to world state.
- Canonical continuity is stored in DB models/revisions/snapshots, not only in prompt context.
- Same `WorldEntity` is reused across shots; identity-locked fields (`identity.locked_fields`) must not be overwritten by planner/asset conversion unless explicitly requested.
- Uploads must pass existing media validation/security rules; only public http(s) external input paths; no SSRF/private-network fetches.
- All new endpoints require auth and enforce object ownership (404 on foreign objects).
- Preserve existing Studio 3D/Media behavior and existing `/api/scenes/*`, `/api/3d-jobs/*`, media endpoints.

## Review Focus

- **Continuity drift across shots:** editing shot 2 must not silently fork or overwrite a canonical entity used by shot 1; expect same `world_entity_id` and revisioned state changes.
- **Invalid planner JSON / prompt injection:** model/planner output containing unknown actions, bad types, or extra fields must be rejected with 4xx and no DB mutation.
- **Asset conversion without provider/config:** "2D->3D" should create a tracked job/fallback result with clear status, not crash or fake success.
- **Unauthorized/cross-user access:** film project/entity/asset/shot IDs from another user must return 404, including download/convert/edit endpoints.
- **Large continuity prompts:** describe/edit must use bounded continuity context (entity snapshots + last N shot summaries), not unbounded whole-film prompt growth.

---

## File Structure

- Create: `agent_app/film_models.py` or add models in `agent_app/models.py` — Film/World canonical models. **Decision:** add to `agent_app/models.py` to match existing app pattern and migrations.
- Create: `agent_app/migrations/0021_film_world.py` — schema for FilmProject, WorldBible, WorldEntity, WorldAsset, WorldEntityStateRevision, FilmSequence, FilmShot, SceneBinding.
- Create: `agent_app/film_world.py` — world/entity resolve, state patch/revision, continuity snapshot, scene binding projection helpers.
- Create: `agent_app/film_planner.py` — strict plan schema, validation, rule-based fallback planner, LLM adapter hook, plan application.
- Create: `agent_app/film_views.py` — auth-scoped Film API endpoints (projects/entities/assets/sequences/shots/describe/edit/convert).
- Modify: `agent_app/scene_generation.py` — add helper to create/run 2D->3D conversion job for a `WorldAsset`/`WorldEntity` and persist lineage in result.
- Modify: `agent_app/urls.py` — register `/api/film/...` routes.
- Modify: `agent_app/templates/agent_app/studio.html` — add Film tab, project/shot/entity/asset panels, describe/edit chat box below viewport, continuity chips.
- Modify: `agent_app/static/css/studio.css` — Film tab layout styles.
- Create: `agent_app/tests_film_world_api.py` — model/API/continuity/permission tests.
- Create: `agent_app/tests_film_planner.py` — planner schema validation and patch application tests.
- Modify: `agent_app/tests_studio_scene_api.py` only if needed for shared helpers; avoid unrelated changes.
- Modify: `docs/superpowers/specs/2026-12-03-studio-film-world-design.md` — keep status/notes aligned if implementation reveals accepted constraints.

### Task 1: Canonical Film/World Models

**Files:**
- Modify: `agent_app/models.py`
- Create: `agent_app/migrations/0021_film_world.py`
- Test: `agent_app/tests_film_world_api.py`

**Interfaces:**
- Consumes: existing `User`, `Scene`, `SceneNode`, `SceneAsset`, `EntityClass`, `SceneGenerationJob`.
- Produces: `FilmProject`, `WorldBible`, `WorldEntity`, `WorldAsset`, `WorldEntityStateRevision`, `FilmSequence`, `FilmShot`, `SceneBinding` with stable string/UUID PKs, FK ownership through project/user, JSON fields for components/state/analysis/snapshot.

- [ ] **Step 1: Write the failing model tests**

```python
from django.test import TestCase
from agent_app.models import User, Scene, FilmProject, WorldEntity, FilmSequence, FilmShot

class FilmWorldModelTests(TestCase):
    def test_world_entity_defaults_and_project_scope(self):
        u = User.objects.create(email="f@example.com", username="f")
        p = FilmProject.objects.create(user=u, title="Film")
        e = WorldEntity.objects.create(project=p, canonical_name="Arda", kind="character", components={}, state={})
        self.assertEqual(e.project_id, p.id)
        self.assertEqual(e.kind, "character")
        self.assertTrue(e.id)

    def test_shot_belongs_to_sequence_and_scene(self):
        u = User.objects.create(email="f2@example.com", username="f2")
        p = FilmProject.objects.create(user=u, title="Film")
        seq = FilmSequence.objects.create(project=p, name="Seq 1", order=1)
        scene = Scene.objects.create(user=u, name="Shot Scene")
        shot = FilmShot.objects.create(project=p, sequence=seq, scene=scene, order=1, title="Shot 1")
        self.assertEqual(shot.sequence_id, seq.id)
        self.assertEqual(shot.scene_id, scene.id)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api.FilmWorldModelTests -v 2`
Expected: FAIL with import/model errors for FilmProject/WorldEntity/FilmSequence/FilmShot.

- [ ] **Step 3: Implement models in `agent_app/models.py`**

Add models near scene/entity section:

```python
class FilmProject(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="film_projects")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=24, default="draft", db_index=True)
    settings = models.JSONField(default=dict, blank=True)
    active_sequence = models.ForeignKey("FilmSequence", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

class WorldEntity(models.Model):
    KIND_CHOICES = [("character","Character"),("prop","Prop"),("vehicle","Vehicle"),("set","Set"),("sound","Sound"),("image","Image"),("other","Other")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(FilmProject, on_delete=models.CASCADE, related_name="world_entities")
    entity_class = models.ForeignKey(EntityClass, null=True, blank=True, on_delete=models.SET_NULL, related_name="world_entities")
    canonical_name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, blank=True, default="")
    kind = models.CharField(max_length=24, choices=KIND_CHOICES, default="other", db_index=True)
    components = models.JSONField(default=dict, blank=True)
    state = models.JSONField(default=dict, blank=True)
    identity_lock = models.JSONField(default=list, blank=True)
    created_from = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
```

Also add `WorldBible`, `WorldAsset`, `WorldEntityStateRevision`, `FilmSequence`, `FilmShot`, `SceneBinding` with indexes on `(project, -updated_at)`, `(project, kind)`, `(shot, order)` as appropriate. `WorldAsset` includes `kind`, `source`, `status`, `analysis`, `derived_from`, `transform_job` FK to `SceneGenerationJob`, `scene_asset` FK to `SceneAsset`. `WorldEntityStateRevision` stores `patch`, `snapshot`, `source`, optional `shot`.

- [ ] **Step 4: Create and apply migration**

Run: `.\.venv\Scripts\python.exe manage.py makemigrations agent_app -n film_world`
Expected: creates `agent_app/migrations/0021_film_world.py`.

Run: `.\.venv\Scripts\python.exe manage.py migrate`
Expected: migration applies successfully.

- [ ] **Step 5: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api.FilmWorldModelTests -v 2`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add agent_app/models.py agent_app/migrations/0021_film_world.py agent_app/tests_film_world_api.py
git commit -m "feat(film): add canonical film world models"
```

### Task 2: World State Helpers and Continuity Rules

**Files:**
- Create: `agent_app/film_world.py`
- Modify: `agent_app/models.py` (only if small helper properties needed)
- Test: `agent_app/tests_film_world_api.py`

**Interfaces:**
- Consumes: Film/World models, `Scene`, `SceneNode`, `entity_system.normalize_animation/normalize_physics`.
- Produces:
  - `ensure_world_entity(project, *, name, kind, defaults=None, source=None) -> tuple[WorldEntity, bool]`
  - `apply_world_entity_patch(entity, patch, *, source, shot=None, actor_user=None) -> WorldEntityStateRevision`
  - `build_continuity_snapshot(project, shot=None, entity_ids=None, last_n_shots=5) -> dict`
  - `project_entity_to_node_components(entity) -> dict`

- [ ] **Step 1: Write failing continuity tests**

```python
def test_apply_patch_creates_revision_and_preserves_locked_identity(self):
    from agent_app.film_world import apply_world_entity_patch
    # setup project/entity with identity_lock=["face"]
    rev = apply_world_entity_patch(entity, {"appearance":{"outfit":{"tshirt":"blue"}},"identity":{"face":"changed"}}, source="edit", shot=shot)
    entity.refresh_from_db()
    self.assertEqual(entity.state["appearance"]["outfit"]["tshirt"], "blue")
    self.assertNotEqual(entity.state.get("identity", {}).get("face"), "changed")
    self.assertEqual(rev.source, "edit")

def test_continuity_snapshot_is_bounded(self):
    from agent_app.film_world import build_continuity_snapshot
    snap = build_continuity_snapshot(project, shot=current_shot, last_n_shots=3)
    self.assertIn("entities", snap)
    self.assertLessEqual(len(snap.get("recent_shots", [])), 3)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api -v 2`
Expected: FAIL because `agent_app.film_world` helpers missing.

- [ ] **Step 3: Implement `agent_app/film_world.py`**

Implement pure-ish helpers. Keep patch application explicit:

```python
LOCKED_IDENTITY_KEYS = {"face", "body_proportions", "voice_id"}

def apply_world_entity_patch(entity, patch, *, source, shot=None, actor_user=None):
    patch = copy.deepcopy(patch or {})
    state = copy.deepcopy(entity.state or {})
    locked = set(entity.identity_lock or []) | set((state.get("identity") or {}).get("locked_fields") or [])
    # reject/ignore locked identity keys in patch["identity"]
    ...
    new_state = deep_merge(state, patch)
    entity.state = new_state
    entity.save(update_fields=["state", "updated_at"])
    return WorldEntityStateRevision.objects.create(...)
```

`build_continuity_snapshot` must include only selected entities and recent shot summaries (`id,title,order,summary,entity_state_digest`) capped by `last_n_shots`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api -v 2`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/film_world.py agent_app/tests_film_world_api.py agent_app/models.py
git commit -m "feat(film): add world state and continuity helpers"
```

### Task 3: Film Project/Entity/Shot API

**Files:**
- Create: `agent_app/film_views.py`
- Modify: `agent_app/urls.py`
- Test: `agent_app/tests_film_world_api.py`

**Interfaces:**
- Consumes: `current_user`, `require_auth`, `require_feature` if used by project convention; Film models; `film_world` helpers.
- Produces JSON endpoints:
  - `GET/POST /api/film/projects/`
  - `GET/PATCH /api/film/projects/<id>/`
  - `GET/POST /api/film/projects/<id>/entities/`
  - `PATCH /api/film/entities/<id>/`
  - `GET /api/film/entities/<id>/revisions/`
  - `GET/POST /api/film/projects/<id>/sequences/`
  - `GET/POST /api/film/sequences/<id>/shots/`
  All responses `{"ok": true, ...}`; ownership violations return 404.

- [ ] **Step 1: Write failing API tests**

```python
def test_project_entity_shot_crud_scoped_to_user(self):
    self._auth(self.user)
    p = self.client.post("/api/film/projects/", data={"title":"Film"}, content_type="application/json")
    self.assertEqual(p.status_code, 201)
    pid = p.json()["project"]["id"]
    e = self.client.post(f"/api/film/projects/{pid}/entities/", data={"canonical_name":"Arda","kind":"character"}, content_type="application/json")
    self.assertEqual(e.status_code, 201)
    # other user gets 404
    self._auth(self.other)
    r = self.client.get(f"/api/film/projects/{pid}/")
    self.assertEqual(r.status_code, 404)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api.FilmWorldApiTests -v 2`
Expected: FAIL with 404/NoReverseMatch for missing routes.

- [ ] **Step 3: Implement views and routes**

In `agent_app/film_views.py`, follow existing pattern from `scene_views.py`: `_json_error`, `_parse_json_body`, `_require_user/current_user`, `_project_for_user` helpers. Use `@require_http_methods` and `@require_auth` (or existing auth mechanism).

In `agent_app/urls.py`, add:

```python
from . import film_views
path('api/film/projects/', film_views.film_projects_api, name='film_projects_api'),
path('api/film/projects/<str:project_id>/', film_views.film_project_detail_api, name='film_project_detail_api'),
...
```

Entity patch endpoint must call `apply_world_entity_patch` and reject invalid payloads with 400.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api -v 2`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/film_views.py agent_app/urls.py agent_app/tests_film_world_api.py
git commit -m "feat(film): add project entity and shot APIs"
```

### Task 4: Asset Ingest and 2D->3D Conversion

**Files:**
- Modify: `agent_app/film_views.py`
- Modify: `agent_app/scene_generation.py`
- Modify: `agent_app/media_validation.py` (only if needed for image/3d asset kind detection helpers)
- Test: `agent_app/tests_film_world_api.py`

**Interfaces:**
- Consumes: `SceneAsset` upload/validation, `SceneGenerationJob`, `WorldAsset`, `WorldEntity`.
- Produces:
  - `POST /api/film/projects/<id>/assets/` multipart upload -> creates `SceneAsset` + `WorldAsset`, optional entity bind.
  - `POST /api/film/assets/<id>/analyze/` -> stores analysis metadata.
  - `POST /api/film/assets/<id>/convert/` body `{"target":"3d_model","provider":"...","mode":"image_to_3d"}` -> creates async job, returns job status; no provider => failed/not-configured with clear error.
  - `scene_generation.create_asset_conversion_job(...)` or equivalent helper returning `SceneGenerationJob`.

- [ ] **Step 1: Write failing asset/convert tests**

```python
def test_upload_2d_asset_creates_world_asset(self):
    # multipart upload png
    resp = self.client.post(f"/api/film/projects/{pid}/assets/", data={"file": SimpleUploadedFile("ref.png", png_bytes, content_type="image/png"), "kind":"2d_image"})
    self.assertEqual(resp.status_code, 201)
    self.assertEqual(resp.json()["asset"]["kind"], "2d_image")

def test_convert_without_provider_returns_clear_status(self):
    # asset exists; provider unavailable
    resp = self.client.post(f"/api/film/assets/{aid}/convert/", data={"target":"3d_model"}, content_type="application/json")
    self.assertEqual(resp.status_code, 202)
    self.assertIn(resp.json()["job"]["status"], ["failed","pending","queued","not_configured","completed"])
    self.assertIn("job", resp.json())
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api.FilmAssetApiTests -v 2`
Expected: FAIL missing routes/helpers.

- [ ] **Step 3: Implement ingest/convert**

Use existing upload validation (`media_validation.validate_uploaded_media`, allowed scene asset extensions, size limits). Create `SceneAsset` in a hidden/internal scene or project library scene owned by user; create `WorldAsset` linked to it. Conversion:

```python
job = scene_generation.create_generation_job(
    user=user, scene=library_scene, entity_class=entity.entity_class if entity else None,
    provider=provider, mode="image_to_3d", prompt=f"Convert asset {asset.name} to 3D", input_path=asset_url_or_safe_path,
    parameters={"world_asset_id": str(asset.id), "world_entity_id": str(entity.id) if entity else None, "target":"3d_model"},
)
job = scene_generation.run_generation_job(str(job.id), background=True)
```

When job completes, update `WorldAsset.status`, set `derived_from`, and if bound to entity update `entity.state["model"]["primary_asset_id"]` through `apply_world_entity_patch` with `source="asset_convert"`. If provider missing, mark job failed with explicit `error`/result note; no exception leak.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api -v 2`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/film_views.py agent_app/scene_generation.py agent_app/media_validation.py agent_app/tests_film_world_api.py
git commit -m "feat(film): ingest assets and queue 2d-to-3d conversion"
```

### Task 5: Strict Describe/Edit Planner

**Files:**
- Create: `agent_app/film_planner.py`
- Create: `agent_app/tests_film_planner.py`
- Modify: `agent_app/film_views.py`

**Interfaces:**
- Consumes: continuity snapshot, shot/scene/entity state, user message, optional asset refs.
- Produces:
  - `PLAN_SCHEMA` (JSON schema dict) for planner output.
  - `validate_plan(plan) -> dict` raises `ValueError` on invalid.
  - `build_fallback_plan(message, snapshot, shot) -> dict` deterministic minimal plan for tests/offline.
  - `apply_plan(plan, *, project, shot, user) -> dict` mutates world/scene and returns `{scene,timeline,camera,continuity,updated_entity_ids,notes}`.

Plan schema (minimum):

```json
{
  "type":"object","additionalProperties":false,
  "required":["entities","scene_updates","timeline_actions","notes"],
  "properties":{
    "entities":{"type":"array","items":{"type":"object","additionalProperties":false,"required":["name","kind","state_patch"],"properties":{"name":{"type":"string"},"kind":{"type":"string"},"state_patch":{"type":"object"},"locked_fields":{"type":"array","items":{"type":"string"}}}}},
    "scene_updates":{"type":"object","additionalProperties":false,"properties":{"name":{"type":"string"},"environment":{"type":"object"},"camera":{"type":"object"}}},
    "timeline_actions":{"type":"array","items":{"type":"object","additionalProperties":true,"properties":{"time":{"type":"number"},"action":{"type":"string"},"target":{"type":"string"},"params":{"type":"object"}}}},
    "notes":{"type":"array","items":{"type":"string"}}
  }
}
```

- [ ] **Step 1: Write failing planner tests**

```python
def test_invalid_plan_rejected(self):
    from agent_app.film_planner import validate_plan
    with self.assertRaises(ValueError):
        validate_plan({"entities":"bad"})

def test_apply_plan_updates_same_entity_across_shots(self):
    # shot1 create Arda red tshirt; shot2 edit phone state; Arda entity id same
    result = apply_plan(plan, project=p, shot=shot2, user=u)
    self.assertEqual(result["updated_entity_ids"], [str(arda.id)])
    arda.refresh_from_db()
    self.assertEqual(arda.state["props"]["phone_01"]["screen"]["text"], "Neredesin?")
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_planner -v 2`
Expected: FAIL missing module/functions.

- [ ] **Step 3: Implement planner**

Implement schema validation with `jsonschema` when available and manual fallback checks. `build_fallback_plan` should extract simple patterns for tests (name, color, phone open/text) deterministically; real LLM path can be added behind config but must still validate. `apply_plan` must:

- resolve/create entities via `film_world.ensure_world_entity`;
- apply patches via `apply_world_entity_patch` (locked fields preserved);
- create/update `SceneNode` and `SceneBinding` rows;
- update `Scene.settings["timeline"]` through `entity_system.normalize_timeline`;
- create `WorldEntityStateRevision` and shot continuity snapshot.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_planner -v 2`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/film_planner.py agent_app/tests_film_planner.py agent_app/film_views.py
git commit -m "feat(film): add strict describe-edit planner"
```

### Task 6: Describe/Edit Endpoints and Viewport Payload

**Files:**
- Modify: `agent_app/film_views.py`
- Modify: `agent_app/film_world.py`
- Test: `agent_app/tests_film_world_api.py`

**Interfaces:**
- Produces:
  - `POST /api/film/shots/<id>/describe/` body `{ "message": "...", "attachments": [...] }`
  - `POST /api/film/shots/<id>/edit/` same shape; semantically same pipeline, different source label.
  - Response: `{"ok":true,"shot":...,"scene":...,"timeline":...,"camera":...,"continuity":...,"updated_entity_ids":[...],"notes":[...]}`

- [ ] **Step 1: Write failing describe/edit API tests**

```python
def test_describe_returns_playable_scene_payload(self):
    resp = self.client.post(f"/api/film/shots/{shot.id}/describe/", data={"message":"Arda mutfakta telefonu açıyor, ekranda anneden mesaj var"}, content_type="application/json")
    self.assertEqual(resp.status_code, 200)
    body = resp.json()
    self.assertTrue(body["ok"])
    self.assertIn("scene", body)
    self.assertIn("timeline", body)
    self.assertIn("continuity", body)

def test_edit_invalid_plan_returns_400_no_mutation(self):
    # monkeypatch planner to return invalid plan
    ...
    self.assertEqual(resp.status_code, 400)
    self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
```

- [ ] **Step 2: Run tests to verify failure**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api.FilmDescribeEditApiTests -v 2`
Expected: FAIL.

- [ ] **Step 3: Implement endpoints**

Endpoints should:

```python
snapshot = build_continuity_snapshot(project, shot=shot, last_n_shots=5)
plan = build_plan_or_fallback(message=msg, snapshot=snapshot, shot=shot, user=user)
plan = validate_plan(plan)
result = apply_plan(plan, project=project, shot=shot, user=user)
return JsonResponse({"ok": True, **result})
```

No DB mutation before validation succeeds. Catch planner/schema errors as 400 `invalid_plan`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api agent_app.tests_film_planner -v 2`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/film_views.py agent_app/film_world.py agent_app/film_planner.py agent_app/tests_film_world_api.py agent_app/tests_film_planner.py
git commit -m "feat(film): add describe and edit shot endpoints"
```

### Task 7: Studio Film Tab UI

**Files:**
- Modify: `agent_app/templates/agent_app/studio.html`
- Modify: `agent_app/static/css/studio.css`
- Modify: `agent_app/tests_studio_scene_api.py` (render smoke/assertions)

**Interfaces:**
- Consumes: `/api/film/*` endpoints, existing Studio 3D viewer and timeline preview functions.
- Produces: Film tab with project/shot selector, entity/asset library, viewport, continuity chips, bottom chat box (`#film-edit-input`, send button), manual inspector save calling entity patch endpoint.

- [ ] **Step 1: Write failing UI smoke test**

```python
def test_studio_page_has_film_tab(self):
    self._auth(self.user)
    resp = self.client.get("/studio/")
    self.assertEqual(resp.status_code, 200)
    body = resp.content.decode("utf-8")
    self.assertIn('data-tab="film"', body)
    self.assertIn('id="film-chat-input"', body)
    self.assertIn('id="film-send"', body)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_studio_scene_api.StudioSceneApiTests.test_studio_page_has_film_tab -v 2`
Expected: FAIL.

- [ ] **Step 3: Implement Film UI**

Add tab button and panel in `studio.html`. Reuse `#viewer-canvas` or mount viewer inside film panel; keep existing 3D tab functional. Add JS:

```js
async function filmDescribe(message) { await api('/api/film/shots/' + state.filmShotId + '/describe/', {method:'POST', body:{message}}); }
async function filmEdit(message) { await api('/api/film/shots/' + state.filmShotId + '/edit/', {method:'POST', body:{message}}); }
```

On success: update scene/timeline state, call existing timeline/playback render path, show notes/continuity chips. Chat box sits below viewport; Enter/Ctrl+Enter sends. Add asset upload control and "2D->3D çevir" action button calling convert endpoint and polling job.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_studio_scene_api -v 2`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add agent_app/templates/agent_app/studio.html agent_app/static/css/studio.css agent_app/tests_studio_scene_api.py
git commit -m "feat(film): add studio film tab with describe-edit chat"
```

### Task 8: Continuity, Security, and Regression Verification

**Files:**
- Modify: `agent_app/tests_film_world_api.py`
- Modify: `agent_app/tests_film_planner.py`
- Modify: `docs/superpowers/specs/2026-12-03-studio-film-world-design.md` (status/notes only if needed)

**Interfaces:**
- Produces: passing regression suite for new film flow and no regressions in Studio scene/security suites.

- [ ] **Step 1: Add/confirm critical regression tests**

Add tests for:
- cross-user 404 on project/entity/asset/shot/convert/describe;
- invalid planner JSON -> 400, no revision/scene mutation;
- same entity reused across two shots; second shot edit creates revision and preserves identity lock;
- 2D asset upload accepted, bad file rejected by media validation;
- convert job unavailable provider returns explicit status.

- [ ] **Step 2: Run targeted film tests**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_film_world_api agent_app.tests_film_planner -v 2`
Expected: PASS.

- [ ] **Step 3: Run Studio/security regression tests**

Run: `.\.venv\Scripts\python.exe manage.py test agent_app.tests_studio_scene_api agent_app.tests_studio_security agent_app.tests_studio_entity_jobs_api -v 1`
Expected: PASS (allow exit code 1 only if output ends with `OK` and only logging noise is present; report actual summary).

- [ ] **Step 4: Run Django check**

Run: `.\.venv\Scripts\python.exe manage.py check`
Expected: `System check identified no issues (0 silenced).`

- [ ] **Step 5: Commit**

```bash
git add agent_app/tests_film_world_api.py agent_app/tests_film_planner.py agent_app/tests_studio_scene_api.py docs/superpowers/specs/2026-12-03-studio-film-world-design.md
git commit -m "test(film): cover continuity security and regressions"
```

## Notes for Implementers

- Prefer extending existing `Scene` as the shot's playable scene rather than inventing a second renderer. `FilmShot.scene` should point to a real `Scene` row.
- `SceneNode.components.identity.stable_id` and `SceneBinding.world_entity_id` must agree; binding is the canonical link.
- Keep planner fallback deterministic so tests do not depend on external LLM availability.
- For 2D->3D, reuse `SceneGenerationJob` and existing provider guards; store lineage in `WorldAsset.derived_from`, `WorldAsset.transform_job`, and `WorldEntity.state.model`.
- Do not add Premiere/NLE timeline editing in this slice; only playback/edit-chat/manual inspector needed for Film mode.
- Before claiming complete, use `verification-before-completion`: run fresh commands and report exact output summaries.
