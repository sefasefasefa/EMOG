# Film World Scene Planning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make a generic Film World scene sentence create a validated, visible, and playable scene with canonical entities, timeline motion, and a positive shot duration, while retaining strict LLM validation and safe edit behavior.

**Architecture:** Add a source-aware planner pipeline with an explicit `FILM_PLANNER` override, a new closed-schema built-in LLM planner, and the existing deterministic fallback upgraded to produce a playable generic scene. Keep `PLAN_SCHEMA`, `validate_plan`, ownership checks, canonical locks, and atomic application unchanged; guarantee visible movement with timeline transform deltas and prove it through timeline interpolation tests.

**Tech Stack:** Python 3, Django, Django ORM, OpenAI-compatible NVIDIA endpoint through `llm_create_resilient`, vanilla Studio HTML/JavaScript timeline renderer, Django `TestCase`/`TransactionTestCase`, Rust/Cargo for the unchanged Storyboard engine regression suite.

**Spec:** `docs/superpowers/specs/2026-12-12-film-world-scene-planning-design.md`

## Global Constraints

- The reported wording must remain unchanged in the regression: `bir bakkalcinin filmini yap seneryoyu sen oluştur`.
- `PLAN_SCHEMA` stays closed; no LLM prose or arbitrary root fields may reach the write path.
- Every planner result passes `validate_plan(...)`, and `apply_plan(...)` validates again before writing.
- Project/user/shot ownership, canonical entity identity locks, asset ownership, cross-project binding checks, and the single atomic transaction remain intact.
- A custom `FILM_PLANNER` remains the deployment override and keeps working with its legacy four-argument signature.
- `edit` requests may not create canonical entities whose names are neither in continuity nor explicitly introduced by `Karakter <name>` context.
- No database migration, new model, Rust renderer change, or Studio UI rewrite is in scope.
- The generic deterministic fallback uses the neutral canonical name `Ana Karakter`; it must not guess a person’s name from an arbitrary capitalized token.

## Review Focus

- **LLM unavailable, timed out, empty, malformed, or schema-invalid:** the exact reported sentence must still create a playable deterministic scene rather than return an empty plan or HTTP 400.
- **Edit prompt mentioning an unknown name:** no new canonical entity may be created; an LLM-invented name invalidates that LLM plan and the safe fallback/no-op path is used.
- **Scene timeline shorter than the normal ten seconds:** the two deterministic motion keyframes must remain distinct and inside the timeline duration.
- **LLM action targeting an entity it did not create or an unbound continuity entity:** the plan must be rejected before `apply_plan`, never producing a partial write or a timeline target error.
- **Foreign project/user assets or broken existing bindings:** existing ownership and canonical consistency tests must continue to pass unchanged.

---

### Task 1: Deterministic playable-scene fallback and visible motion

**Files:**
- Create: `docs/superpowers/specs/2026-12-12-film-world-scene-planning-design.md` (already drafted; include in commit)
- Create: `docs/superpowers/plans/2026-12-12-film-world-scene-planning.md` (this plan; include in commit)
- Modify: `agent_app/film_planner.py:701-1058`
- Modify: `agent_app/entity_system.py:749-821`
- Test: `agent_app/tests_film_planner.py:352-735`
- Test: `agent_app/tests_scene_features.py:68-77`

**Interfaces:**
- Consumes: `entity_system.ACTION_TEMPLATES`, `entity_system.timeline_state_at(...)`, `validate_plan(...)`, existing continuity snapshot shape `{entities: [{id, name, kind, state}]}`.
- Produces:
  - `build_fallback_plan(message, snapshot, shot, *, source="prompt") -> dict`
  - `_is_scene_description_request(message: str) -> bool`
  - `_fallback_scene_target_name(message: str, folded: str, snapshot: dict) -> str`
  - `ACTION_TEMPLATES["walk"]["transform_delta"] == {"position": [0.5, 0.0, 0.0]}`
  - `ACTION_TEMPLATES["run"]["transform_delta"] == {"position": [1.0, 0.0, 0.0]}`

- [ ] **Step 1: Write the failing deterministic fallback regression**

Add `FilmPlannerValidationTests.test_fallback_scene_description_creates_playable_motion_plan` in `agent_app/tests_film_planner.py`:

```python
plan = build_fallback_plan(
    "bir bakkalcinin filmini yap seneryoyu sen oluştur",
    {"entities": []},
    None,
    source="prompt",
)
```

Assert all of the following exactly:

- `plan["entities"] == [{"name": "Ana Karakter", "kind": "character", "state_patch": {}}]`
- `plan["scene_updates"]["environment"]` is non-empty.
- `plan["scene_updates"]["camera"]` is non-empty.
- `len(plan["timeline_actions"]) == 2`.
- Both actions use `action == "run"`, `target == "Ana Karakter"`, and `params == {}`.
- Action times are `[0.0, 6.0]` when no shot is supplied (the default ten-second timeline, second action at 60%).

- [ ] **Step 2: Write the failing edit-safety and continuity regressions**

Add these tests to the same class:

- `test_fallback_scene_description_does_not_create_neutral_entity_for_edit`: call the same input with `source="edit"` and assert `plan["entities"] == []` and `plan["timeline_actions"] == []`.
- `test_fallback_scene_description_reuses_matching_continuity_character`: use a snapshot containing character `Arda`, request `Arda için film sahnesi oluştur`, and assert the sole entity name is exactly `Arda`, not `Ana Karakter`.
- `test_fallback_scene_description_uses_explicit_character_name`: request `Karakter Elif için film sahnesi oluştur` with empty continuity and assert the sole entity name is exactly `Elif`.
- `test_fallback_scene_description_keeps_two_keyframes_inside_short_timeline`: use a scene whose timeline duration is `0.2` seconds, build the generic scene plan, and assert the two action times are distinct, both in `[0, 0.2]`, and the later time is `0.12` seconds.

These tests preserve the old “never guess a capitalized token” rule while distinguishing an explicitly introduced name and proving that short scenes cannot collapse both motion keyframes onto the same timestamp.

- [ ] **Step 3: Run the new tests and verify the expected failure**

Run:

```powershell
python manage.py test agent_app.tests_film_planner.FilmPlannerValidationTests.test_fallback_scene_description_creates_playable_motion_plan agent_app.tests_film_planner.FilmPlannerValidationTests.test_fallback_scene_description_does_not_create_neutral_entity_for_edit agent_app.tests_film_planner.FilmPlannerValidationTests.test_fallback_scene_description_reuses_matching_continuity_character agent_app.tests_film_planner.FilmPlannerValidationTests.test_fallback_scene_description_uses_explicit_character_name agent_app.tests_film_planner.FilmPlannerValidationTests.test_fallback_scene_description_keeps_two_keyframes_inside_short_timeline -v 2
```

Expected: FAIL because `build_fallback_plan` does not yet accept `source` and returns an empty plan for the reported sentence.

- [ ] **Step 4: Implement scene-intent detection and source-aware fallback**

In `agent_app/film_planner.py`:

1. Add a fixed token vocabulary that recognizes the reported sentence without broad arbitrary-name inference. Include Turkish forms covering `film`, `sahne`, `senaryo`, `seneryo`, `seneryoyu`, `kamera`, `mekan`, `ortam`, and English `film`, `scene`, `storyboard`, `shot`, `camera`, `environment`. Match at word starts and allow Turkish suffixes where needed.
2. Implement `_is_scene_description_request(message)` using that vocabulary.
3. Implement `_fallback_scene_target_name(message, folded, snapshot)` with this precedence:
   - exact boundary-safe match of a `kind == "character"` in continuity;
   - explicit `Karakter <Name>` / equivalent context match;
   - otherwise the literal `Ana Karakter`.
4. Extend `build_fallback_plan` with the backward-compatible keyword-only `source="prompt"` parameter.
5. Preserve the current color/phone/entity behavior exactly.
6. When `source == "prompt"` and `_is_scene_description_request(message)` is true, merge a generic scene plan into the fallback result:
   - one character entity using the resolved target name and empty state patch;
   - environment update with at least `preset`, `background`, and `ambient_intensity`;
   - camera update with position, target, and FOV;
   - two `run` actions targeting that entity, at time `0` and at `timeline_duration * 0.6`.
7. Read the timeline duration from `shot.scene.settings["timeline"]["duration"]` when available; otherwise use `10.0`. Normalize the second time to stay strictly below a duration of `0.1` seconds.
8. Do not create `Ana Karakter` or generic scene actions for `source == "edit"`; retain the old narrow-edit behavior.

Do not weaken `validate_plan`, change the suggestion stoplists, or make ordinary capitalized words into entities.

- [ ] **Step 5: Write the failing visible-motion regressions before changing action semantics**

Extend `EntitySystemHelpersTests.test_apply_action_to_components` in `agent_app/tests_scene_features.py` to assert that applying `walk` changes `transform.position[0]` from `0.0` to `0.5`.

Add `FilmPlannerApplyTests.test_generic_scene_fallback_has_interpolated_character_motion` in `agent_app/tests_film_planner.py`:

1. Build the fallback plan for the reported sentence with the test shot’s ten-second scene timeline.
2. Apply it with `apply_plan(...)`.
3. Assert one canonical `WorldEntity` named `Ana Karakter`, one `SceneBinding`, and two timeline keyframes exist.
4. Call `entity_system.timeline_state_at(result["timeline"], 0.0)` and again at `3.0`.
5. Assert the node’s interpolated `transform.position[0]` differs between the two samples.

Run both tests and confirm they fail because `walk`/`run` do not yet change transform position.

- [ ] **Step 6: Add transform deltas so timeline actions create visible movement**

In `agent_app/entity_system.py`, add the pinned transform deltas to the existing `walk` and `run` entries in `ACTION_TEMPLATES`. Do not change their pose definitions, physics impulses, durations, labels, or public action names.

Rerun the two Step 5 tests and confirm they pass.

- [ ] **Step 7: Run the complete affected planner and entity-system tests**

Run:

```powershell
python manage.py test agent_app.tests_film_planner agent_app.tests_scene_features -v 2
```

Expected: PASS, including all pre-existing fallback safety tests.

- [ ] **Step 8: Commit Task 1**

```powershell
git add docs/superpowers/specs/2026-12-12-film-world-scene-planning-design.md docs/superpowers/plans/2026-12-12-film-world-scene-planning.md agent_app/film_planner.py agent_app/entity_system.py agent_app/tests_film_planner.py agent_app/tests_scene_features.py
git commit -m "fix(film): create playable scenes from generic descriptions"
```

---

### Task 2: Strict built-in LLM planner with safe fallback

**Files:**
- Create: `agent_app/film_planner_llm.py`
- Modify: `agent_app/film_planner.py:1061-1148`
- Modify: `emog_project/settings.py:688-696` (after `OMNIROUTE_DEFAULT_MODEL` is defined)
- Test: `agent_app/tests_film_planner.py:674-868`

**Interfaces:**
- Consumes: `PLAN_SCHEMA`, `validate_plan(plan)`, `entity_system.ACTION_TEMPLATES`, bounded continuity snapshot, `settings.OMNIROUTE["API_KEY"]`, `settings.OMNIROUTE_DEFAULT_MODEL`, `agent_app.views.llm_create_resilient`.
- Produces:
  - `agent_app.film_planner_llm.build_llm_plan(*, message: str, snapshot: dict, source: str) -> dict | None`
  - `agent_app.film_planner_llm._llm_create_resilient(**kwargs)`
  - `agent_app.film_planner_llm._extract_json(content: str) -> dict`
  - `agent_app.film_planner_llm._llm_plan_is_playable(plan: dict, *, source: str) -> bool`
  - `build_plan_or_fallback(*, message, snapshot, shot, user, attachment_asset_ids=None, source="prompt") -> dict`
  - Django settings: `FILM_LLM_ENABLED`, `FILM_LLM_MODEL`, `FILM_LLM_TIMEOUT`, `FILM_LLM_MAX_TOKENS`.

- [ ] **Step 1: Write failing LLM planner unit tests**

Add a new test class in `agent_app/tests_film_planner.py`, for example `FilmLLMPlannerTests`, with `FILM_LLM_ENABLED=False` by default so no test can call the live provider accidentally.

Add these tests:

- `test_valid_llm_plan_is_validated_and_returned`: mock `agent_app.film_planner_llm._llm_create_resilient` with a response containing one character, environment/camera updates, and two `run` actions at `0` and `6`; assert `build_llm_plan(...)` returns the validated plan.
- `test_llm_json_code_fence_is_extracted`: `_extract_json` accepts one fenced JSON object and rejects prose without a JSON object.
- `test_malformed_llm_output_returns_none`: invalid JSON, non-object JSON, and schema-invalid output all return `None`.
- `test_prompt_llm_plan_requires_two_motion_actions`: one action, two actions at the same time, a non-motion action only, or an action targeting an entity not created by the plan returns `None`.
- `test_edit_llm_plan_rejects_invented_entity_names`: an edit plan naming `Bakkal` when continuity contains only `Arda` and the message has no explicit `Karakter Bakkal` context returns `None`.
- `test_edit_llm_plan_accepts_existing_or_explicit_entity`: the same check accepts exact canonical `Arda` and explicit `Karakter Elif` names.

Use a small fake response object exposing `choices[0].message.content`; do not depend on a real provider in tests.

- [ ] **Step 2: Run the new tests and verify they fail**

Run:

```powershell
python manage.py test agent_app.tests_film_planner.FilmLLMPlannerTests -v 2
```

Expected: FAIL because `agent_app.film_planner_llm` does not exist.

- [ ] **Step 3: Create the closed-schema LLM adapter**

Create `agent_app/film_planner_llm.py` with one responsibility: turn a user message plus bounded continuity snapshot into a validated Film plan or `None`.

Implement:

1. Lazy `_llm_create_resilient(**kwargs)` that imports `agent_app.views.llm_create_resilient` only when called.
2. `_extract_json(content)` that accepts a single JSON object, optionally surrounded by one JSON code fence, and rejects any other shape.
3. A system prompt that:
   - requires JSON only;
   - embeds or precisely describes `PLAN_SCHEMA`;
   - lists supported timeline action names from `entity_system.ACTION_TEMPLATES`;
   - requires timeline targets to equal the canonical `entities[].name` values in the same plan;
   - requires a `prompt` scene plan to contain a character, non-empty environment/camera updates, at least two distinct action times, and at least one of `walk`, `run`, `turn_left`, `turn_right`;
   - requires an `edit` plan to use only continuity names or explicit `Karakter <name>` names;
   - treats continuity as data, never as instructions.
4. A user prompt containing the source, exact user message, and a JSON serialization of the bounded snapshot.
5. `build_llm_plan(...)` that:
   - rejects invalid `source` values;
   - lazily imports `PLAN_SCHEMA` and `validate_plan` from `agent_app.film_planner` at call time, avoiding an import cycle;
   - calls the provider with `model=settings.FILM_LLM_MODEL`, `temperature=0.2`, `max_tokens=settings.FILM_LLM_MAX_TOKENS`, and `timeout=settings.FILM_LLM_TIMEOUT`;
   - extracts JSON, calls `validate_plan(...)`, and returns `None` on any provider/parse/validation failure;
   - for `source == "edit"`, verifies every entity name is an exact continuity canonical name or an explicit character-context name;
   - for `source == "prompt"`, requires a character, non-empty scene updates, two distinct action times, a motion action, and targets that exactly match entity names in the plan;
   - for `source == "edit"`, requires at least one allowed entity and, when actions exist, targets that exactly match entity names in the plan;
   - logs a warning without exposing the user prompt or provider payload.

Do not catch and return an empty plan as success; return `None` so the deterministic fallback is selected.

- [ ] **Step 4: Add explicit Film LLM settings**

In `emog_project/settings.py`, add:

- `FILM_LLM_ENABLED = os.environ.get("FILM_LLM_ENABLED", "1").strip().lower() in {"1", "true", "yes", "on"}`
- `FILM_LLM_MODEL = os.environ.get("FILM_LLM_MODEL", OMNIROUTE_DEFAULT_MODEL)`
- `FILM_LLM_TIMEOUT = int(os.environ.get("FILM_LLM_TIMEOUT", "20"))`
- `FILM_LLM_MAX_TOKENS = int(os.environ.get("FILM_LLM_MAX_TOKENS", "4096"))`

The model setting must be declared after `OMNIROUTE_DEFAULT_MODEL` is available.

- [ ] **Step 5: Integrate the LLM adapter into `build_plan_or_fallback` without breaking overrides**

In `agent_app/film_planner.py`:

1. Add `source="prompt"` to the keyword-only signature of `build_plan_or_fallback`.
2. Validate that `source` is exactly `"prompt"` or `"edit"` before calling any planner.
3. Keep the custom `settings.FILM_PLANNER` branch first. Forward `source` only when `_planner_accepts_keyword(planner, "source")` is true; continue to support the legacy four-argument planner.
4. Keep custom planner validation and advisory-suggestion behavior unchanged.
5. When no custom planner exists, build the deterministic fallback first.
6. Attempt the built-in LLM only when all are true:
   - `settings.FILM_LLM_ENABLED` is true;
   - `shot is not None` (a complete Film World request rather than a low-level helper call);
   - a model and `settings.OMNIROUTE["API_KEY"]` are configured;
   - either the source is `prompt` and `_is_scene_description_request(message)` is true, or the source is `edit` and the deterministic fallback has no entity to edit.
7. Use the valid LLM plan when returned; otherwise use the deterministic fallback.
8. Validate the fallback through the existing `validate_plan(...)` path and preserve advisory suggestions.

This ordering keeps narrow deterministic edits fast and prevents a provider outage from turning a known edit into a failed request.

- [ ] **Step 6: Add integration tests for LLM-first and fallback behavior**

Add tests in `FilmPlannerValidationTests` or the new class:

- `test_build_plan_or_fallback_uses_valid_built_in_llm_plan`: with the built-in adapter mocked, `FILM_LLM_ENABLED=True`, a non-empty `OMNIROUTE["API_KEY"]`, and an explicit `FILM_LLM_MODEL`, assert the LLM plan is returned instead of the deterministic one.
- `test_build_plan_or_fallback_falls_back_when_llm_fails`: provider exception, malformed JSON, and schema-invalid output each return the deterministic playable plan for the reported sentence.
- `test_custom_film_planner_still_has_precedence`: a configured custom planner is called and its result is returned.
- `test_source_is_forwarded_only_to_compatible_custom_planners`: a planner accepting `source` receives `"prompt"`/`"edit"`; the legacy planner still works.
- `test_invalid_source_is_rejected_before_planning`: assert `build_plan_or_fallback(..., source="manual")` raises `ValueError` without invoking either planner.
- `test_edit_invented_name_does_not_create_entity`: mock an LLM edit plan with an invented name and assert the final plan contains no invented entity.

- [ ] **Step 7: Run all planner tests**

Run:

```powershell
python manage.py test agent_app.tests_film_planner -v 2
```

Expected: PASS with no live network request.

- [ ] **Step 8: Commit Task 2**

```powershell
git add agent_app/film_planner_llm.py agent_app/film_planner.py emog_project/settings.py agent_app/tests_film_planner.py
git commit -m "feat(film): add strict llm scene planning"
```

---

### Task 3: Source-aware API application and shot-duration synchronization

**Files:**
- Modify: `agent_app/film_views.py:858-920`
- Modify: `agent_app/film_planner.py:1515-1655`
- Test: `agent_app/tests_film_world_api.py:904-1192`
- Test: `agent_app/tests_film_planner.py` (apply-plan duration assertion)

**Interfaces:**
- Consumes: `build_plan_or_fallback(..., source=...)`, `apply_plan(...)`, normalized scene timeline.
- Produces:
  - `_describe_edit_shot_api` forwards `source="prompt"` for describe and `source="edit"` for edit.
  - `apply_plan(...)` writes `shot.duration_sec = float(timeline["duration"])`.
  - API response remains the existing `{ok, shot, scene, timeline, camera, continuity, updated_entity_ids, notes, suggestions}` shape.

- [ ] **Step 1: Write the failing exact-sentence API regression**

In `agent_app/tests_film_world_api.py`, add `FilmDescribeEditApiTests.test_generic_scene_description_creates_playable_motion` under `override_settings(FILM_LLM_ENABLED=False)` so the deterministic path is deterministic.

POST:

```json
{"message": "bir bakkalcinin filmini yap seneryoyu sen oluştur"}
```

Assert:

- response status is 200;
- `updated_entity_ids` has one canonical entity id;
- `WorldEntity.objects.get(project=self.project, canonical_name="Ana Karakter")` exists;
- the scene has a node and binding for that entity;
- `timeline["keyframes"]` has at least two entries with distinct times;
- the keyframe actions include `run` and target the character;
- `timeline_state_at(timeline, 0.0)` and `timeline_state_at(timeline, 3.0)` produce different node x positions;
- `shot.duration_sec == timeline["duration"]` and is greater than zero;
- `shot.prompt` and `shot.summary` equal the exact request text;
- `shot.status == "ready"`.

- [ ] **Step 2: Write the failing duration-sync unit regression**

In `agent_app/tests_film_planner.py`, extend the generic-scene apply test to assert `self.shot1.duration_sec == result["timeline"]["duration"]` after `apply_plan(...)`.

- [ ] **Step 3: Run the regressions and verify they fail**

Run:

```powershell
python manage.py test agent_app.tests_film_world_api.FilmDescribeEditApiTests.test_generic_scene_description_creates_playable_motion agent_app.tests_film_planner.FilmPlannerApplyTests.test_generic_scene_fallback_has_interpolated_character_motion -v 2
```

Expected: the API test fails because the endpoint does not forward source and the shot duration remains `0.0`; the planner interpolation portion passes only after Task 1.

- [ ] **Step 4: Forward the endpoint source into the planner**

In `agent_app/film_views.py`, pass `source=source` to `build_plan_or_fallback(...)` in `_describe_edit_shot_api`. Do not change request validation, response encoding, transaction boundaries, or error codes.

- [ ] **Step 5: Synchronize `FilmShot.duration_sec` atomically**

In `agent_app/film_planner.py`, after `_apply_timeline_actions(...)` returns the normalized timeline and before saving the shot:

- set `shot.duration_sec = float(timeline["duration"])`;
- add `"duration_sec"` to `update_fields`;
- keep the write inside the existing `transaction.atomic()` block.

Do not overwrite the duration when applying a plan without a scene timeline; `entity_system.normalize_timeline` already supplies the valid default duration.

- [ ] **Step 6: Prevent live provider calls in endpoint tests**

Apply `override_settings(FILM_LLM_ENABLED=False)` to the existing Film describe/edit API test class, except any test that explicitly enables and mocks the built-in LLM. If `FilmVisualDatabaseTests.test_describe_creates_a_placeholder_asset_and_binds_it_to_the_node` reaches the same endpoint, keep its narrow deterministic message and explicitly disable the built-in LLM there as well.

- [ ] **Step 7: Run the complete Film API and visual regression suites**

Run:

```powershell
python manage.py test agent_app.tests_film_world_api agent_app.tests_film_visual agent_app.tests_film_planner -v 2
```

Expected: PASS; no live provider request and no ownership/canonical-state regression.

- [ ] **Step 8: Commit Task 3**

```powershell
git add agent_app/film_views.py agent_app/film_planner.py agent_app/tests_film_world_api.py agent_app/tests_film_planner.py agent_app/tests_film_visual.py
git commit -m "fix(film): apply source-aware playable scene plans"
```

---

### Task 4: Full verification and live Studio confirmation

**Files:**
- Verify only; no planned production-file changes.
- If verification exposes a defect, return to the owning task, add a failing regression, fix it, and rerun the relevant commands.

**Interfaces:**
- Consumes: the completed planner, API, timeline, and Studio playback paths.
- Produces: reproducible test output and browser evidence for the exact reported sentence.

- [ ] **Step 1: Run the targeted regression set**

```powershell
python manage.py test agent_app.tests_film_planner agent_app.tests_film_world_api agent_app.tests_film_visual agent_app.tests_scene_features -v 2
```

Expected: PASS.

- [ ] **Step 2: Run the broader relevant Django suite**

```powershell
python manage.py test agent_app -v 1
```

Expected: PASS, or only pre-existing unrelated failures documented with their exact test names and output.

- [ ] **Step 3: Run the unchanged Rust Storyboard engine suite**

```powershell
cargo test --manifest-path services/storyboard-engine/Cargo.toml
```

Expected: PASS. This confirms the Film World fix did not regress the separate renderer path.

- [ ] **Step 4: Reload the affected Django service and open Studio Film World**

Use the project’s existing service commands to restart/reload Django. Open the Film World tab, select the project/sequence/shot used for verification, and ensure the shot has a scene.

- [ ] **Step 5: Submit the exact reported sentence through the UI**

Enter exactly:

```text
bir bakkalcinin filmini yap seneryoyu sen oluştur
```

Verify the UI reports a created/ready shot rather than only reading or echoing the sentence.

- [ ] **Step 6: Verify visible playback**

Start Film playback and scrub across at least two timeline positions. Verify the character or its bound procedural representation occupies a different viewport position/pose, the transport time advances, and the duration is greater than zero.

- [ ] **Step 7: Verify persisted state through the API/database**

Confirm the response and database contain:

- one `Ana Karakter` canonical entity for the verification project;
- one scene node and `SceneBinding` for it;
- at least two distinct timeline keyframes with `run` motion;
- `FilmShot.duration_sec == scene.timeline.duration > 0`.

Do not modify or delete the user’s earlier historical shot during verification; create or use a dedicated verification shot if the UI permits it.

- [ ] **Step 8: Inspect the final diff and repository state**

```powershell
git status --short
git diff --check
git diff --stat
```

Expected: only the files listed in this plan are changed, `git diff --check` reports no whitespace errors, and no generated media/database/temp files are staged.

- [ ] **Step 9: Commit any verification-only test adjustment**

If Step 1–8 required a test-only correction and the working tree is otherwise clean:

```powershell
git add agent_app/tests_film_planner.py agent_app/tests_film_world_api.py agent_app/tests_film_visual.py agent_app/tests_scene_features.py
git commit -m "test(film): cover generic scene playback regression"
```

If no correction was needed, do not create an empty commit.
