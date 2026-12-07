import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

from agent_app import tokens
from agent_app.models import (
    EntityClass,
    LearnedEntityKnowledge,
    LearnedVideoKnowledge,
    Scene,
    SceneNode,
    SceneGenerationJob,
    User,
)

# The Studio template is the source of truth for the Film console JavaScript.
STUDIO_TEMPLATE = Path(__file__).resolve().parent / "templates" / "agent_app" / "studio.html"


class StudioSceneApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="scene1@example.com", username="scene1")
        self.other = User.objects.create(email="scene2@example.com", username="scene2")
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.media_root, ignore_errors=True))

    def _auth(self, user=None):
        u = user or self.user
        self.client.cookies["emog_at"] = tokens.create_access_token(u)

    def test_studio_page_renders(self):
        self._auth(self.user)
        resp = self.client.get("/studio/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("job-provider", body)
        self.assertIn("jobs-list", body)
        self.assertEqual(resp.get("X-Frame-Options"), "SAMEORIGIN")

    def test_studio_page_has_film_tab(self):
        self._auth(self.user)
        resp = self.client.get("/studio/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn('data-tab="film"', body)
        self.assertIn('data-studio-tab="film"', body)
        self.assertIn('aria-controls="studio-tab-film"', body)
        self.assertIn('id="film-edit-input"', body)
        self.assertIn('<label for="film-chat-input"', body)
        self.assertIn('<textarea id="film-chat-input"', body)
        self.assertIn('placeholder="Örn. Karakter Arda', body)
        self.assertIn('id="film-send"', body)
        for element_id in (
            "studio-tab-film",
            "film-project",
            "film-sequence",
            "film-shot",
            "film-shot-status",
            "film-viewer-host",
            "film-play",
            "film-pause",
            "film-scrub",
            "film-entities",
            "film-assets",
            "film-continuity",
            "film-state-patch",
            "film-save-state",
            "film-asset-file",
            "film-asset-entity",
            "film-upload-asset",
            "film-convert-asset",
            "film-conversion-status",
            "film-status",
            "film-notes",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', body)
        for endpoint_hook in (
            "/api/film/projects/",
            "/api/film/entities/",
            "/api/film/sequences/",
            "/describe/",
            "/edit/",
            "/analyze/",
            "/convert/",
            "/api/3d-jobs/",
            "state_patch",
            "source: 'manual'",
            "event.shiftKey",
            "event.ctrlKey",
        ):
            with self.subTest(endpoint_hook=endpoint_hook):
                self.assertIn(endpoint_hook, body)
        self.assertRegex(body, r"try\s*\{\s*initViewer\(\);\s*\}\s*catch")
        self.assertIn("WebGL unavailable; Film API controls remain available.", body)
        film_script = body.split("// ===== Film world", 1)[1].split("// ===== Studio tabs", 1)[0]
        self.assertNotIn(".innerHTML =", film_script)
        self.assertNotIn(".insertAdjacentHTML", film_script)

    def test_studio_film_tab_has_accessible_creation_and_keyboard_controls(self):
        self._auth(self.user)
        resp = self.client.get("/studio/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        for field_id in ("film-project-name", "film-sequence-name", "film-shot-name"):
            with self.subTest(field_id=field_id):
                self.assertIn(f'id="{field_id}"', body)
                self.assertIn(f'for="{field_id}"', body)
        self.assertIn('id="film-key-hint"', body)
        self.assertIn('aria-describedby="film-key-hint"', body)
        self.assertIn("aria-busy", body)
        self.assertIn("event.key === 'ArrowRight'", body)
        self.assertIn("event.key === 'ArrowLeft'", body)
        self.assertIn("filmState.continuity", body)
        # The shared timeline renderer calls into the Film console, so the
        # Film state object has to exist before that renderer is declared.
        self.assertLess(
            body.index("const filmState"), body.index("function renderTimelineUI")
        )
        film_script = body.split("// ===== Film world", 1)[1].split("</script>", 1)[0]
        # The Film console uses inline labelled fields instead of blocking
        # browser dialogs.
        self.assertNotIn("prompt(", film_script)

    def test_studio_film_composer_reports_inline_validation_errors(self):
        """The composer must show its own validation error, not a native bubble.

        The native ``required`` constraint blocks the ``submit`` event, so the
        explicit empty-message branch in ``submitFilmComposer`` would never run
        and the inline status would keep a stale message.  The form therefore
        opts out of native validation and validates in JavaScript instead.
        """
        self._auth(self.user)
        resp = self.client.get("/studio/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        match = re.search(r'<form[^>]*id="film-edit-input"[^>]*>', body)
        self.assertIsNotNone(match)
        self.assertIn("novalidate", match.group(0))
        self.assertIn("Sahne betimlemesi veya düzenleme talimatı gerekli.", body)

    def test_studio_viewer_controls_survive_a_failed_webgl_init(self):
        """3D-only viewer buttons must not throw when WebGL is unavailable.

        The Film tab mounts the shared viewer, so its toolbar is visible in
        the Film workspace.  ``initViewer()`` can fail (no WebGL context); the
        viewer controls then have to be guarded and disabled instead of
        raising uncaught ``TypeError``s.
        """
        self._auth(self.user)
        resp = self.client.get("/studio/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("function disableViewerControls", body)
        for guard in (
            "if (!camera || !controls) return;",
            "if (!grid) return;",
        ):
            with self.subTest(guard=guard):
                self.assertIn(guard, body)
        # The guard has to be wired to the WebGL failure path.
        self.assertRegex(
            body,
            r"catch\s*\(viewerError\)\s*\{[^}]*disableViewerControls\(\)",
        )

    def test_studio_tab_initialization_is_idempotent(self):
        """Re-initialising the tabs must not duplicate listeners."""
        self._auth(self.user)
        resp = self.client.get("/studio/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("_studioTabsInitialized", body)
        self.assertRegex(
            body,
            r"function initStudioTabs\(\)\s*\{\s*if \(_studioTabsInitialized\) return;",
        )

    def test_scenes_requires_auth(self):
        resp = self.client.get("/api/scenes/")
        self.assertEqual(resp.status_code, 401)

    def test_scene_create_list_and_detail(self):
        self._auth()
        resp = self.client.post("/api/scenes/", data={"name": "Sahne A"}, content_type="application/json")
        self.assertIn(resp.status_code, (200, 201), resp.content)
        scene_id = resp.json().get("scene", {}).get("id")
        self.assertTrue(scene_id)

        lst = self.client.get("/api/scenes/")
        self.assertEqual(lst.status_code, 200)
        self.assertTrue(any(s.get("id") == scene_id for s in lst.json().get("scenes", [])))

        detail = self.client.get(f"/api/scenes/{scene_id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json().get("scene", {}).get("name"), "Sahne A")

    def test_scene_detail_other_user_404(self):
        scene = Scene.objects.create(user=self.other, name="Gizli")
        self._auth(self.user)
        resp = self.client.get(f"/api/scenes/{scene.id}/")
        self.assertEqual(resp.status_code, 404)

    @staticmethod
    def _valid_glb_bytes():
        import json, struct
        json_chunk = json.dumps({
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": 8}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 8}],
        }).encode("utf-8")
        while len(json_chunk) % 4:
            json_chunk += b" "
        bin_chunk = b"\x00" * 8
        total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
        buf = b"glTF" + struct.pack("<II", 2, total)
        buf += struct.pack("<II", len(json_chunk), 0x4E4F534A) + json_chunk
        buf += struct.pack("<II", len(bin_chunk), 0x004E4942) + bin_chunk
        return buf

    def test_scene_assets_upload_and_scope(self):
        scene = Scene.objects.create(user=self.user, name="A")
        other_scene = Scene.objects.create(user=self.other, name="B")
        with override_settings(MEDIA_ROOT=self.media_root):
            self._auth(self.user)
            f = SimpleUploadedFile("model.glb", self._valid_glb_bytes(), content_type="model/gltf-binary")
            resp = self.client.post(f"/api/scenes/{scene.id}/assets/", data={"file": f, "name": "m.glb"})
            self.assertEqual(resp.status_code, 201, resp.content)
            data = resp.json()
            self.assertTrue(data.get("asset", {}).get("id"))

            lst = self.client.get(f"/api/scenes/{scene.id}/assets/")
            self.assertEqual(lst.status_code, 200)
            self.assertGreaterEqual(len(lst.json().get("assets", [])), 1)

            denied = self.client.get(f"/api/scenes/{other_scene.id}/assets/")
            self.assertEqual(denied.status_code, 404)

    def test_scene_asset_rejects_bad_extension(self):
        scene = Scene.objects.create(user=self.user, name="A")
        with override_settings(MEDIA_ROOT=self.media_root):
            self._auth(self.user)
            f = SimpleUploadedFile("evil.py", b"print(1)", content_type="text/x-python")
            resp = self.client.post(f"/api/scenes/{scene.id}/assets/", data={"file": f})
            self.assertEqual(resp.status_code, 400)

    def test_scene_nodes_crud_and_scope(self):
        scene = Scene.objects.create(user=self.user, name="A")
        other_scene = Scene.objects.create(user=self.other, name="B")
        self._auth(self.user)

        create = self.client.post(f"/api/scenes/{scene.id}/nodes/", data={"name": "N1", "node_type": "mesh"}, content_type="application/json")
        self.assertEqual(create.status_code, 201, create.content)
        node_id = create.json().get("node", {}).get("id")
        self.assertTrue(node_id)

        lst = self.client.get(f"/api/scenes/{scene.id}/nodes/")
        self.assertEqual(lst.status_code, 200)
        self.assertTrue(any(n.get("id") == node_id for n in lst.json().get("nodes", [])))

        upd = self.client.put(f"/api/scenes/{scene.id}/nodes/{node_id}/", data={"name": "N2"}, content_type="application/json")
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json().get("node", {}).get("name"), "N2")

        detail = self.client.get(f"/api/scenes/{scene.id}/nodes/{node_id}/")
        self.assertEqual(detail.status_code, 200, detail.content)
        delete = self.client.delete(f"/api/scenes/{scene.id}/nodes/{node_id}/")
        self.assertIn(delete.status_code, (200, 204), delete.content)
        self.assertFalse(SceneNode.objects.filter(id=node_id).exists())

        other = self.client.get(f"/api/scenes/{other_scene.id}/nodes/")
        self.assertEqual(other.status_code, 404)

    def test_timeline_get_put(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        post = self.client.put(f"/api/scenes/{scene.id}/timeline/", data={"timeline": {"fps": 24, "duration": 2, "tracks": [], "keyframes": []}}, content_type="application/json")
        self.assertEqual(post.status_code, 200, post.content)
        get = self.client.get(f"/api/scenes/{scene.id}/timeline/")
        self.assertEqual(get.status_code, 200)
        self.assertEqual(get.json().get("timeline", {}).get("fps"), 24)

    def test_3d_jobs_require_auth_and_scope(self):
        resp = self.client.get("/api/3d-jobs/")
        self.assertEqual(resp.status_code, 401)

        self._auth(self.user)
        SceneGenerationJob.objects.create(user=self.other, prompt="x", provider="procedural", mode="procedural")
        own = SceneGenerationJob.objects.create(user=self.user, prompt="own", provider="procedural", mode="procedural")
        lst = self.client.get("/api/3d-jobs/")
        self.assertEqual(lst.status_code, 200)
        ids = {j.get("id") for j in lst.json().get("jobs", [])}
        self.assertIn(str(own.id), ids)
        self.assertEqual(len(ids), 1)

    def test_entity_classes_require_auth(self):
        resp = self.client.get("/api/entity-classes/")
        self.assertEqual(resp.status_code, 401)

    def test_timeline_rejects_non_object_body(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        resp = self.client.put(f"/api/scenes/{scene.id}/timeline/", data=[], content_type="application/json")
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_timeline_rejects_invalid_timeline_value(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": "not-an-object"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_timeline_state_clamps_time_to_duration(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        saved = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": 24, "duration": 2, "tracks": [], "keyframes": []}},
            content_type="application/json",
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        state = self.client.get(f"/api/scenes/{scene.id}/timeline/state/?t=999")
        self.assertEqual(state.status_code, 200, state.content)
        self.assertEqual(state.json().get("time"), 2.0)

    def test_node_action_requires_action(self):
        scene = Scene.objects.create(user=self.user, name="A")
        node = SceneNode.objects.create(scene=scene, name="N")
        self._auth(self.user)
        resp = self.client.post(
            f"/api/scenes/{scene.id}/nodes/{node.id}/action/",
            data={},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_node_action_rejects_non_object_body(self):
        scene = Scene.objects.create(user=self.user, name="A")
        node = SceneNode.objects.create(scene=scene, name="N")
        self._auth(self.user)
        resp = self.client.post(
            f"/api/scenes/{scene.id}/nodes/{node.id}/action/",
            data=[],
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_3d_job_rejects_invalid_mode(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        resp = self.client.post(
            "/api/3d-jobs/",
            data={"scene_id": str(scene.id), "provider": "procedural", "mode": "bogus", "prompt": "küp", "run": False},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_3d_job_rejects_invalid_provider(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        resp = self.client.post(
            "/api/3d-jobs/",
            data={"scene_id": str(scene.id), "provider": "bogus", "mode": "procedural", "prompt": "küp", "run": False},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_generation_providers_shape(self):
        self._auth(self.user)
        resp = self.client.get("/api/generation-providers/")
        self.assertEqual(resp.status_code, 200, resp.content)
        providers = resp.json().get("providers") or []
        self.assertTrue(any(p.get("id") == "procedural" and p.get("available") for p in providers))
        for provider in providers:
            self.assertIn("id", provider)
            self.assertIn("modes", provider)
            self.assertIsInstance(provider.get("available"), bool)

    def test_learned_entity_knowledge_scope(self):
        mine = LearnedEntityKnowledge.objects.create(user=self.user, concept="mine")
        glob = LearnedEntityKnowledge.objects.create(user=None, concept="global")
        theirs = LearnedEntityKnowledge.objects.create(user=self.other, concept="theirs")
        self._auth(self.user)

        lst = self.client.get("/api/learned-knowledge/entities/")
        self.assertEqual(lst.status_code, 200, lst.content)
        ids = {item.get("id") for item in lst.json().get("items", [])}
        self.assertIn(str(mine.id), ids)
        self.assertIn(str(glob.id), ids)
        self.assertNotIn(str(theirs.id), ids)

        denied = self.client.get(f"/api/learned-knowledge/entities/{theirs.id}/")
        self.assertEqual(denied.status_code, 404, denied.content)

    def test_learned_video_knowledge_scope(self):
        mine = LearnedVideoKnowledge.objects.create(user=self.user, key="mine")
        glob = LearnedVideoKnowledge.objects.create(user=None, key="global")
        theirs = LearnedVideoKnowledge.objects.create(user=self.other, key="theirs")
        self._auth(self.user)

        lst = self.client.get("/api/learned-knowledge/video/")
        self.assertEqual(lst.status_code, 200, lst.content)
        keys = {item.get("key") for item in lst.json().get("items", [])}
        self.assertIn(mine.key, keys)
        self.assertIn(glob.key, keys)
        self.assertNotIn(theirs.key, keys)

    def test_instantiate_other_user_class_404(self):
        ec = EntityClass.objects.create(user=self.other, name="OtherRobot")
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        resp = self.client.post(
            f"/api/entity-classes/{ec.id}/instantiate/",
            data={"scene_id": str(scene.id)},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 404, resp.content)

    def test_3d_job_rejects_private_input_path_url(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        for bad in [
            "http://127.0.0.1/secret.png",
            "http://localhost/x.glb",
            "http://10.0.0.1/x.glb",
            "http://192.168.1.2/x.glb",
            "http://169.254.169.254/meta",
            "file:///etc/passwd",
        ]:
            resp = self.client.post(
                "/api/3d-jobs/",
                data={
                    "scene_id": str(scene.id),
                    "provider": "procedural",
                    "mode": "text_to_3d",
                    "prompt": "x",
                    "run": False,
                    "input_path": bad,
                },
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 400, resp.content)

    def test_3d_job_rejects_non_http_input_path(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        resp = self.client.post(
            "/api/3d-jobs/",
            data={
                "scene_id": str(scene.id),
                "provider": "procedural",
                "mode": "text_to_3d",
                "prompt": "x",
                "run": False,
                "input_path": "/etc/passwd",
            },
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_node_components_schema_validation(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        # invalid transform type
        resp = self.client.post(
            f"/api/scenes/{scene.id}/nodes/",
            data={"name": "N", "node_type": "object", "components": {"transform": "bad"}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        # invalid position length
        resp = self.client.post(
            f"/api/scenes/{scene.id}/nodes/",
            data={"name": "N2", "node_type": "object", "components": {"transform": {"position": [1, 2]}}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_node_patch_components_schema_validation(self):
        scene = Scene.objects.create(user=self.user, name="A")
        node = SceneNode.objects.create(scene=scene, name="N")
        self._auth(self.user)
        resp = self.client.patch(
            f"/api/scenes/{scene.id}/nodes/{node.id}/",
            data={"components": {"physics": {"mass": "heavy"}}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        # deep: negative mass rejected
        resp = self.client.patch(
            f"/api/scenes/{scene.id}/nodes/{node.id}/",
            data={"components": {"physics": {"mass": -1}}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        # unknown component key rejected (strict mode)
        resp = self.client.patch(
            f"/api/scenes/{scene.id}/nodes/{node.id}/",
            data={"components": {"phisics": {"mass": 1}}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        # valid patch accepted
        resp = self.client.patch(
            f"/api/scenes/{scene.id}/nodes/{node.id}/",
            data={"components": {"physics": {"mass": 2.5, "enabled": True}}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)

    def test_timeline_keyframe_schema_validation(self):
        scene = Scene.objects.create(user=self.user, name="A")
        self._auth(self.user)
        # keyframe time must be number, transform must be object
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": 30, "duration": 5, "tracks": [], "keyframes": [{"time": "nope"}]}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": 30, "duration": 5, "tracks": [], "keyframes": [{"time": 1, "transform": [1,2,3]}]}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        # deep schema: bad track, bad nested keyframe shape, bad fps/duration types
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": -1, "duration": 5, "tracks": [], "keyframes": []}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": 30, "duration": 5, "tracks": ["bad"], "keyframes": []}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": 30, "duration": 5, "tracks": [], "keyframes": [{"time": 1, "pose": "bad"}]}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        # valid timeline still accepted
        resp = self.client.put(
            f"/api/scenes/{scene.id}/timeline/",
            data={"timeline": {"fps": 24, "duration": 4, "tracks": [{"id":"t1","name":"T","type":"transform"}], "keyframes": [{"time": 1.5, "transform": {"position": [0,1,0]}}]}},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)



# ---------------------------------------------------------------------------
# Fix Rounds 1-2 - Studio Film console selection guards
# ---------------------------------------------------------------------------
# The harness below extracts the real ``state`` / ``filmState`` objects, the
# real shared ``selectScene()``, ``loadTimeline()`` and
# ``loadAssetsForScene()`` functions and the real Film script block out of the
# Studio template, wraps them in a tiny DOM/API stub and executes one named
# scenario against them.  A scenario fails when its guard is removed, so the
# committed assertions really protect the fix.
FILM_BEHAVIOUR_HARNESS = r'''// Behavioural harness for the Studio Film console.
//
// It loads the real template, extracts the real `state` / `filmState`
// objects, the real shared `selectScene()`, `loadTimeline()`,
// `loadAssetsForScene()` and the real Film script block, wraps them in a tiny
// DOM/API stub and executes one named scenario.
//
// Usage: node film_harness.mjs <studio.html> <scenario>
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const templatePath = process.argv[2];
const scenarioName = process.argv[3];
const raw = fs.readFileSync(templatePath, 'utf8');

function extractConstObject(source, name) {
  const marker = `const ${name} = {`;
  const start = source.indexOf(marker);
  if (start < 0) throw new Error(`missing ${name}`);
  let i = start + marker.length - 1;
  let depth = 0;
  for (; i < source.length; i++) {
    const ch = source[i];
    if (ch === '{') depth++;
    else if (ch === '}') { depth--; if (depth === 0) { i++; break; } }
  }
  return source.slice(start, i);
}

function extractFunction(source, signature) {
  const start = source.indexOf(signature);
  if (start < 0) throw new Error(`missing ${signature}`);
  const brace = source.indexOf('{', start);
  let i = brace;
  let depth = 0;
  for (; i < source.length; i++) {
    const ch = source[i];
    if (ch === '{') depth++;
    else if (ch === '}') { depth--; if (depth === 0) { i++; break; } }
  }
  return source.slice(start, i);
}

const stateSrc = extractConstObject(raw, 'state');
const filmStateSrc = extractConstObject(raw, 'filmState');
const selectSceneSrc = extractFunction(raw, 'async function selectScene(');
const loadTimelineSrc = extractFunction(raw, 'async function loadTimeline(');
const loadAssetsForSceneSrc = extractFunction(raw, 'async function loadAssetsForScene(');
const buildScenePlaceholderSrc = extractFunction(raw, 'function buildScenePlaceholder(');
const filmMarkerIndex = raw.indexOf('// ===== Film world');
if (filmMarkerIndex < 0) throw new Error('missing Film script block');
const filmStart = raw.indexOf('\n', filmMarkerIndex) + 1;
const filmEnd = raw.indexOf('// ===== Studio tabs', filmStart);
if (filmEnd < 0) throw new Error('missing Studio tabs marker');
const filmBlock = raw.slice(filmStart, filmEnd);

const harness = `
${stateSrc}
${filmStateSrc}
${selectSceneSrc}
${loadTimelineSrc}
${loadAssetsForSceneSrc}
${buildScenePlaceholderSrc}

class StubClassList {
  constructor() { this.names = new Set(); }
  add(...n) { n.forEach(x => this.names.add(x)); }
  remove(...n) { n.forEach(x => this.names.delete(x)); }
  contains(n) { return this.names.has(n); }
  toggle(n, force) {
    if (force === undefined) { if (this.names.has(n)) this.names.delete(n); else this.names.add(n); }
    else if (force) this.names.add(n); else this.names.delete(n);
  }
}

class StubNode {
  constructor(tag = 'div') {
    this.tagName = String(tag).toUpperCase();
    this.childNodes = [];
    this.parentNode = null;
    this._text = '';
    this.attributes = {};
    this.dataset = {};
    this.className = '';
    this.classList = new StubClassList();
    this.style = {};
    this.innerHTML = '';
    this.disabled = false;
    this.value = '';
    this.files = [];
    this.max = '';
    this.step = '';
    this.listeners = new Map();
    this.isFragment = false;
  }
  get textContent() {
    if (this.childNodes.length) return this.childNodes.map(c => c.textContent).join('');
    return this._text;
  }
  set textContent(value) { this.childNodes = []; this._text = value == null ? '' : String(value); }
  get children() { return this.childNodes; }
  setAttribute(name, value) { this.attributes[name] = String(value); if (name === 'class') this.className = String(value); }
  getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  appendChild(node) {
    if (!node) return node;
    if (node.isFragment) { for (const child of node.childNodes.splice(0)) this.appendChild(child); return node; }
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }
  replaceChildren(...nodes) { this.childNodes = []; this._text = ''; this.append(...nodes); }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  removeEventListener(type, handler) {
    const list = this.listeners.get(type) || [];
    const index = list.indexOf(handler);
    if (index >= 0) list.splice(index, 1);
  }
  dispatch(type, event = {}) {
    const payload = Object.assign({ type, target: this, preventDefault() {} }, event);
    for (const handler of (this.listeners.get(type) || []).slice()) handler(payload);
  }
  focus() { this.focused = true; }
  requestSubmit() { this.dispatch('submit'); }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  get firstChild() { return this.childNodes[0] || null; }
}

const elements = new Map();
const documentStub = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, new StubNode('div'));
    return elements.get(id);
  },
  createElement(tag) { return new StubNode(tag); },
  createTextNode(text) { const node = new StubNode('#text'); node._text = String(text); return node; },
  createDocumentFragment() { const node = new StubNode('#fragment'); node.isFragment = true; return node; },
  cookie: '',
  addEventListener() {},
};

const windowStub = {
  addEventListener() {},
  removeEventListener() {},
  location: { search: '', origin: 'http://127.0.0.1' },
};

const document = documentStub;
const window = windowStub;

const apiCalls = [];
let apiHandler = null;
async function api(url, opts = {}) {
  apiCalls.push({ url, method: String(opts.method || 'GET').toUpperCase(), body: opts.body });
  if (!apiHandler) throw new Error('no api handler configured for ' + url);
  return apiHandler(url, opts);
}
function getCookie() { return ''; }
function setStatus() {}
function stopTimelinePlayback() {}
let currentRoot = null;
let clearRootCalls = 0;
function clearCurrentRoot() { clearRootCalls++; currentRoot = null; }
function renderSceneMeta() {}
function renderSceneList() {}
function renderTimelineUI() { filmRenderTimelineUI(); }
async function previewTimelineAt() {}
// Only the rendering dependencies are stubbed.  The scene/timeline functions
// above are the production implementations extracted from the template.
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
const scene3d = { children: [], add(...nodes) { this.children.push(...nodes); } };
let gltfHandler = null;
class GLTFLoader {
  async loadAsync(url) {
    if (!gltfHandler) throw new Error('GLTFLoader stub has no fixture for ' + url);
    return gltfHandler(url);
  }
}
function frameObject() {}
let camera = null;
let controls = null;
const _providerInfo = {};
const el = (id) => documentStub.getElementById(id);

function deferred() {
  let resolve = null;
  let reject = null;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
function tick() { return new Promise(resolve => setTimeout(resolve, 0)); }
function assert(condition, message) {
  if (!condition) throw new Error('ASSERTION FAILED: ' + message);
}
function text(id) { return String(filmEl(id).textContent || ''); }
function renderedTitles(id) {
  return filmEl(id).children.map(node => (node.children[0] ? node.children[0].textContent : node.textContent));
}
`;

const scenarios = `
${filmBlock}

// A missing production function is a harness failure, never a passing test.
// In particular, selectFilmShot() catches request errors internally, so these
// checks must run outside any production try/catch before a scenario starts.
const productionFunctionTypes = {
  selectScene: typeof selectScene,
  loadTimeline: typeof loadTimeline,
  loadAssetsForScene: typeof loadAssetsForScene,
};
for (const [name, type] of Object.entries(productionFunctionTypes)) {
  if (type !== 'function') throw new Error('missing production function: ' + name);
}

const scenarioName = ${JSON.stringify(scenarioName)};

const scenarios = {
  async finding1_composer_response_is_bound_to_captured_shot() {
    const shotA = { id: 'shot-a', order: 1, title: 'Shot A', scene_id: 'scene-a', prompt: '' };
    const shotB = { id: 'shot-b', order: 2, title: 'Shot B', scene_id: 'scene-b', prompt: '' };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.shots = [shotA, shotB];
    filmState.shot = shotA;
    state.filmProjectId = 'project-1';
    state.filmShotId = 'shot-a';
    const pending = deferred();
    apiHandler = (url) => {
      if (url === '/api/scenes/scene-b/') return { scene: { id: 'scene-b', name: 'Scene B', nodes: [], assets: [] } };
      if (url === '/api/scenes/scene-b/timeline/') return { timeline: { fps: 30, duration: 6, marker: 'timeline-b', tracks: [], keyframes: [] } };
      if (url.includes('/api/film/shots/shot-a/describe/')) return pending.promise;
      throw new Error('unexpected api call: ' + url);
    };
    filmEl('film-chat-input').value = 'describe this';
    const composer = submitFilmComposer({ preventDefault() {} });
    await tick();
    const describeCall = apiCalls.find(call => call.url.includes('/describe/'));
    assert(describeCall, 'the composer must issue a describe request');
    assert(describeCall.url === '/api/film/shots/shot-a/describe/', 'the composer request must use the captured shot id, got ' + describeCall.url);
    const selection = selectFilmShot('shot-b');
    await tick();
    pending.resolve({
      shot: { ...shotA, prompt: 'updated' },
      scene: { id: 'scene-a', name: 'Scene A', nodes: [], assets: [] },
      timeline: { fps: 30, duration: 4, tracks: [], keyframes: [] },
      notes: ['stale note'],
    });
    await Promise.all([composer, selection]);
    assert(filmState.shot && filmState.shot.id === 'shot-b', 'a late composer response must not replace the active shot');
    assert(state.selectedId === 'scene-b', 'shot B must really finish loading through the production selectScene');
    assert(state.currentScene?.id === 'scene-b', 'shot B scene must really be loaded, not merely different from scene A');
    assert(state.timeline?.marker === 'timeline-b', 'shot B timeline must really be loaded through the production loadTimeline');
    assert(apiCalls.some(call => call.url === '/api/scenes/scene-b/timeline/'), 'the production timeline loader must be exercised');
    assert(filmEl('film-chat-input').value === 'describe this', 'a late composer response must not clear the composer input');
    assert(!text('film-notes').includes('stale note'), 'a late composer response must not write director notes');
    assert(!text('film-status').includes('oluşturuldu'), 'a late composer response must not report success');
    return { describe_url: describeCall.url, active_shot: filmState.shot.id, scene_id: state.currentScene.id, timeline_marker: state.timeline.marker };
  },

  async finding1_suggestion_response_is_bound_to_captured_shot() {
    const shotA = { id: 'shot-a', order: 1, title: 'Shot A', scene_id: 'scene-a', prompt: '' };
    const shotB = {
      id: 'shot-b', order: 2, title: 'Shot B', scene_id: 'scene-b', prompt: '',
      continuity_snapshot: { marker: 'continuity-b', entities: [], recent_shots: [] },
    };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.shots = [shotA, shotB];
    filmState.shot = shotA;
    state.filmProjectId = 'project-1';
    state.filmShotId = 'shot-a';
    const pending = deferred();
    apiHandler = (url) => {
      if (url === '/api/scenes/scene-b/') return { scene: { id: 'scene-b', name: 'Scene B', nodes: [], assets: [] } };
      if (url === '/api/scenes/scene-b/timeline/') return { timeline: { fps: 30, duration: 6, marker: 'timeline-b', tracks: [], keyframes: [] } };
      if (url === '/api/film/shots/shot-a/suggestions/apply/') return pending.promise;
      throw new Error('unexpected api call: ' + url);
    };
    filmRenderSuggestions([{
      name: 'Arda', kind: 'character', label: 'Arda karakterini sahneye ekle',
    }]);
    const button = filmEl('film-suggestions').children.find(child => child.dataset.name === 'Arda');
    assert(button, 'the suggestion must render an Arda approval button');
    button.dispatch('click', { preventDefault() {} });
    await tick();
    const applyCall = apiCalls.find(call => call.url.endsWith('/suggestions/apply/'));
    assert(applyCall, 'the approval button must issue a suggestion apply request');
    assert(applyCall.url === '/api/film/shots/shot-a/suggestions/apply/', 'the apply request must use the captured shot id, got ' + applyCall.url);
    const selection = selectFilmShot('shot-b');
    await tick();
    pending.resolve({
      ok: true,
      shot: shotA,
      scene: {
        id: 'scene-a', name: 'Scene A', assets: [],
        nodes: [{ id: 'node-arda', name: 'Arda', visible: true, components: { identity: { kind: 'character' }, transform: {} } }],
      },
      timeline: { fps: 30, duration: 4, marker: 'timeline-a', tracks: [], keyframes: [] },
      camera: { position: [3, 2, 4], target: [0, 1, 0], fov: 50 },
      continuity: { entities: [], recent_shots: [] },
      updated_entity_ids: ['entity-arda'],
      notes: ['stale suggestion note'],
      suggestions: [],
    });
    await selection;
    for (let index = 0; index < 10 && filmState.suggestionPending; index++) await tick();
    assert(!filmState.suggestionPending, 'the stale suggestion apply path must finish');
    assert(filmState.shot && filmState.shot.id === 'shot-b', 'a late suggestion response must not replace the active shot');
    assert(state.selectedId === 'scene-b', 'shot B scene selection must survive a late suggestion response');
    assert(state.currentScene?.id === 'scene-b', 'a late suggestion response must not replace shot B scene');
    assert(state.timeline?.marker === 'timeline-b', 'a late suggestion response must not replace shot B timeline');
    assert(state.timelineSceneId === 'scene-b', 'a late suggestion response must not change the timeline scene identity');
    assert(!state.scenes.some(scene => scene.id === 'scene-a'), 'a stale suggestion scene must not enter the shared scene list');
    assert(filmState.continuity?.marker === 'continuity-b', 'a late suggestion response must not change shot B continuity');
    assert(!text('film-status').includes('Arda sahneye eklendi'), 'a late suggestion response must not report success');
    const entityRequests = apiCalls.filter(call => call.url.includes('/entities/')).length;
    assert(entityRequests === 0, 'a late suggestion response must not refresh entities for the new shot');
    return {
      apply_url: applyCall.url,
      apply_body: applyCall.body,
      active_shot: filmState.shot.id,
      scene_id: state.currentScene.id,
      timeline_marker: state.timeline.marker,
      timeline_scene_id: state.timelineSceneId,
      continuity_marker: filmState.continuity.marker,
      entity_requests: entityRequests,
    };
  },

  async finding1_upload_response_is_bound_to_captured_project() {
    filmState.active = true;
    filmState.projects = [{ id: 'project-1', title: 'One' }, { id: 'project-2', title: 'Two' }];
    filmState.project = filmState.projects[0];
    state.filmProjectId = 'project-1';
    const pending = deferred();
    apiHandler = (url, opts) => {
      if (url === '/api/film/projects/project-1/assets/' && opts.method === 'POST') return pending.promise;
      if (url === '/api/film/projects/project-2/entities/') return { entities: [] };
      if (url === '/api/film/projects/project-2/sequences/') return { sequences: [] };
      if (url === '/api/film/projects/project-2/assets/') return { ok: true, assets: [] };
      throw new Error('unexpected api call: ' + url);
    };
    filmEl('film-asset-file').files = [{ name: 'ref.png' }];
    const upload = uploadFilmAsset({ preventDefault() {} });
    await tick();
    const switchPromise = selectFilmProject('project-2');
    await tick();
    pending.resolve({ asset: { id: 'asset-1', project_id: 'project-1', name: 'ref.png', kind: '2d_image', status: 'ready' } });
    await Promise.all([upload, switchPromise]);
    assert(filmState.project && filmState.project.id === 'project-2', 'the active project must stay project-2');
    assert(!filmState.projectAssets.some(asset => asset.id === 'asset-1'), 'a late upload response must not be cached under the newly selected project');
    assert(filmState.selectedAssetKey !== 'asset-1', 'a late upload response must not select an asset of the previous project');
    assert(!apiCalls.some(call => call.url.includes('/api/film/assets/asset-1/analyze/')), 'a late upload response must not continue with the previous project asset');
    assert(!text('film-asset-status').includes('Yükleme tamamlandı'), 'a late upload response must not report the upload as finished for the current project');
    return { assets: filmState.projectAssets.map(asset => asset.id) };
  },

  async finding2_empty_shot_option_clears_viewer() {
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.sequences = [{ id: 'seq-1', name: 'Seq 1', order: 1 }];
    filmState.sequence = filmState.sequences[0];
    filmState.shots = [{ id: 'shot-1', title: 'Shot 1', order: 1, scene_id: 'scene-1' }];
    filmState.shot = filmState.shots[0];
    state.filmProjectId = 'project-1';
    state.filmSequenceId = 'seq-1';
    state.filmShotId = 'shot-1';
    state.selectedId = 'scene-1';
    state.currentScene = { id: 'scene-1', name: 'Scene 1', nodes: [], assets: [] };
    filmEl('film-shot').value = 'shot-1';
    initFilmSection();
    const select = filmEl('film-shot');
    select.value = '';
    select.dispatch('change', { target: select });
    assert(filmState.shot === null, 'the empty shot option must clear the active shot');
    assert(filmState.continuity === null, 'the empty shot option must clear continuity');
    assert(state.selectedId === null, 'the empty shot option must clear the shared viewer selection');
    assert(state.currentScene === null, 'the empty shot option must clear the shared viewer scene');
    assert(filmEl('film-play').disabled === true, 'playback must be disabled when no shot is selected');
    assert(filmEl('film-chat-input').disabled === true, 'the composer must be disabled when no shot is selected');
    return { selected_id: state.selectedId };
  },

  async finding2_empty_project_option_clears_entities_and_viewer() {
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.sequences = [{ id: 'seq-1', name: 'Seq 1', order: 1 }];
    filmState.sequence = filmState.sequences[0];
    filmState.shots = [{ id: 'shot-1', title: 'Shot 1', order: 1, scene_id: 'scene-1' }];
    filmState.shot = filmState.shots[0];
    filmState.entities = [{ id: 'ent-1', canonical_name: 'Arda', kind: 'character', state: {} }];
    filmState.selectedEntityId = 'ent-1';
    state.filmProjectId = 'project-1';
    state.filmSequenceId = 'seq-1';
    state.filmShotId = 'shot-1';
    state.selectedId = 'scene-1';
    state.currentScene = { id: 'scene-1', name: 'Scene 1', nodes: [], assets: [] };
    filmEl('film-asset-entity').value = 'ent-1';
    initFilmSection();
    const select = filmEl('film-project');
    select.value = '';
    select.dispatch('change', { target: select });
    assert(filmState.project === null, 'the empty project option must clear the active project');
    assert(filmState.sequence === null, 'the empty project option must clear the active sequence');
    assert(filmState.shot === null, 'the empty project option must clear the active shot');
    assert(filmState.entities.length === 0, 'the empty project option must clear the entity list');
    assert(filmState.selectedEntityId === null, 'the empty project option must clear the entity selection');
    assert(filmEl('film-asset-entity').value === '', 'the empty project option must clear the asset binding select');
    assert(state.selectedId === null, 'the empty project option must clear the shared viewer selection');
    assert(state.currentScene === null, 'the empty project option must clear the shared viewer scene');
    assert(filmEl('film-play').disabled === true, 'playback must be disabled when no project is selected');
    return { entities: filmState.entities.length };
  },

  async finding2_playback_requires_the_selected_shot_scene() {
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.shot = { id: 'shot-1', title: 'Shot 1', order: 1, scene_id: 'scene-1' };
    state.filmShotId = 'shot-1';
    state.selectedId = 'scene-other';
    filmUpdateComposer();
    assert(filmEl('film-play').disabled === true, 'playback must stay disabled while another scene is loaded');
    assert(filmEl('film-scrub').disabled === true, 'the scrubber must stay disabled while another scene is loaded');
    state.selectedId = 'scene-1';
    filmUpdateComposer();
    assert(filmEl('film-play').disabled === false, 'playback must be enabled for the selected shot scene');
    return { selected_id: state.selectedId };
  },

  async finding3_inspector_response_is_gated_on_the_captured_entity() {
    const entityA = { id: 'ent-a', canonical_name: 'Arda', kind: 'character', state: { model: {} } };
    const entityB = { id: 'ent-b', canonical_name: 'Phone', kind: 'prop', state: { model: {} } };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.entities = [entityA, entityB];
    filmState.selectedEntityId = 'ent-a';
    const pending = deferred();
    apiHandler = (url, opts) => {
      if (url === '/api/film/entities/ent-a/' && opts.method === 'PATCH') return pending.promise;
      if (url.includes('/revisions/')) return { revisions: [] };
      throw new Error('unexpected api call: ' + url);
    };
    filmEl('film-state-patch').value = '{"name":"Arda"}';
    const save = saveFilmEntityState({ preventDefault() {} });
    await tick();
    const selection = selectFilmEntity('ent-b');
    filmEl('film-state-patch').value = '{"name":"Phone"}';
    await selection;
    pending.resolve({
      entity: { ...entityA, state: { model: { representation: '3d' } } },
      revision: { id: 'rev-1', patch: { name: 'Arda' }, created_at: '2026-01-01' },
    });
    await save;
    assert(filmState.selectedEntityId === 'ent-b', 'entity B must stay selected');
    assert(filmEl('film-state-patch').value === '{"name":"Phone"}', 'a late inspector response must not overwrite the current entity editor');
    assert(!text('film-inspector-status').includes('Canonical state kaydedildi'), 'a late inspector response must not report a successful save');
    assert(!text('film-revision').includes('Kaydedildi'), 'a late inspector response must not write the revision line');
    return { patch: filmEl('film-state-patch').value, status: text('film-inspector-status') };
  },

  async finding4_asset_library_is_server_backed_and_scoped_to_the_shot() {
    filmState.active = true;
    filmState.projects = [{ id: 'project-1', title: 'Film One' }];
    const asset = {
      id: 'asset-1', project_id: 'project-1', name: 'ref.png', kind: '2d_image',
      source: 'upload', status: 'ready', analysis: {}, world_entity_id: null, scene_asset_id: null,
    };
    apiHandler = (url) => {
      if (url === '/api/film/projects/project-1/entities/') return { entities: [] };
      if (url === '/api/film/projects/project-1/sequences/') return { sequences: [] };
      if (url === '/api/film/projects/project-1/assets/') return { ok: true, assets: [asset] };
      throw new Error('unexpected api call: ' + url);
    };
    await selectFilmProject('project-1');
    const assetCalls = apiCalls.filter(call => call.url === '/api/film/projects/project-1/assets/' && call.method === 'GET');
    assert(assetCalls.length === 1, 'the project asset library must be fetched from the server on project selection');
    assert(filmState.projectAssets.length === 1 && filmState.projectAssets[0].id === 'asset-1', 'the project asset mirror must contain the server asset');
    assert(renderedTitles('film-assets').includes('ref.png'), 'the Film library must render the server asset');
    filmState.shot = { id: 'shot-1', title: 'Shot 1', order: 1, scene_id: 'scene-1' };
    state.currentScene = { id: 'other-scene', assets: [{ id: 'sa-1', name: '3D Tab Asset', file_type: 'gltf' }] };
    assert(!filmAssets().map(item => item.name).includes('3D Tab Asset'), 'assets from an unrelated 3D scene must not enter the Film library');
    state.currentScene = { id: 'scene-1', assets: [{ id: 'sa-2', name: 'Shot Scene Asset', file_type: 'gltf' }] };
    assert(filmAssets().map(item => item.name).includes('Shot Scene Asset'), 'assets of the selected shot scene must be listed');
    return { asset_calls: assetCalls.length, assets: filmState.projectAssets.map(item => item.id) };
  },

  async finding5_project_switch_clears_entity_and_inspector_state() {
    filmState.active = true;
    filmState.projects = [{ id: 'project-1', title: 'Film One' }, { id: 'project-2', title: 'Film Two' }];
    filmState.project = filmState.projects[0];
    filmState.entities = [{ id: 'ent-1', canonical_name: 'Arda', kind: 'character', state: {} }];
    filmState.selectedEntityId = 'ent-1';
    filmEl('film-asset-entity').value = 'ent-1';
    filmEl('film-state-patch').value = '{"x":1}';
    const pending = deferred();
    apiHandler = () => pending.promise;
    const promise = selectFilmProject('project-2');
    assert(filmState.entities.length === 0, 'the previous project entities must be cleared when the project selection starts');
    assert(filmState.selectedEntityId === null, 'the previous entity selection must be cleared when the project selection starts');
    assert(filmEl('film-asset-entity').value === '', 'the asset binding select must be cleared when the project selection starts');
    assert(filmEl('film-entities').children.length === 1 && filmEl('film-entities').children[0].tagName === 'P', 'the entity list must be re-rendered empty');
    assert(filmEl('film-state-patch').disabled === true, 'the inspector editor must be disabled when the entity list is cleared');
    pending.reject(new Error('network down'));
    await promise;
    assert(filmState.entities.length === 0, 'the error path must keep the entity list cleared');
    assert(filmState.selectedEntityId === null, 'the error path must keep the entity selection cleared');
    assert(filmEl('film-asset-entity').value === '', 'the error path must keep the asset binding select cleared');
    assert(filmEl('film-state-patch').disabled === true, 'the error path must keep the inspector editor disabled');
    return { entities: filmState.entities.length };
  },

  async finding1_conversion_response_is_bound_to_captured_selection() {
    const shotA = { id: 'shot-a', order: 1, title: 'Shot A', scene_id: 'scene-a', prompt: '' };
    const shotB = { id: 'shot-b', order: 2, title: 'Shot B', scene_id: 'scene-b', prompt: '' };
    const assetA = { id: 'asset-a', _key: 'asset-a', project_id: 'project-1', name: 'a.png', kind: '2d_image', status: 'ready' };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.sequence = { id: 'seq-1', name: 'Seq 1', order: 1 };
    filmState.shots = [shotA, shotB];
    filmState.shot = shotA;
    filmState.projectAssets = [assetA];
    filmState.selectedAssetKey = 'asset-a';
    state.filmProjectId = 'project-1';
    state.filmSequenceId = 'seq-1';
    state.filmShotId = 'shot-a';
    const pending = deferred();
    apiHandler = (url, opts) => {
      if (url === '/api/film/assets/asset-a/convert/' && opts.method === 'POST') return pending.promise;
      if (url === '/api/scenes/scene-b/') return { scene: { id: 'scene-b', name: 'Scene B', nodes: [], assets: [] } };
      if (url === '/api/scenes/scene-b/timeline/') return { timeline: { fps: 30, duration: 6, marker: 'timeline-b', tracks: [], keyframes: [] } };
      throw new Error('unexpected api call: ' + url);
    };
    const conversion = convertFilmAsset();
    await tick();
    assert(apiCalls.some(call => call.url === '/api/film/assets/asset-a/convert/' && call.method === 'POST'), 'the conversion must target the captured asset');
    const requestBeforeSelection = filmState.convertRequest;
    await selectFilmShot('shot-b');
    assert(state.currentScene?.id === 'scene-b', 'shot B must really load through the production viewer path');
    assert(filmState.convertRequest === requestBeforeSelection + 1, 'a shot change must invalidate the in-flight conversion');
    const pollTokenAfterSelection = filmState.conversionPollToken;
    pending.resolve({
      asset: { ...assetA, status: 'converting' },
      job: { id: 'job-a', status: 'running', progress: 12, result: {} },
    });
    await conversion;
    assert(filmState.selectedAssetKey === null, 'a stale conversion must not reselect the previous shot asset');
    assert(filmState.conversionJobId === null, 'a stale conversion must not install its job id');
    assert(filmState.conversionAssetId === null, 'a stale conversion must not install its asset id');
    assert(filmState.conversionPollTimer === null, 'a stale conversion must not start a poller');
    assert(filmState.conversionPollToken === pollTokenAfterSelection, 'a stale conversion must not restart conversion polling');
    assert(!text('film-conversion-status').includes('job-a'), 'a stale conversion must not restore the previous job status');
    stopFilmConversionPolling(true);
    return {
      selected_asset: filmState.selectedAssetKey,
      conversion_job_id: filmState.conversionJobId,
      conversion_status: text('film-conversion-status'),
      convert_requests: filmState.convertRequest,
    };
  },

  async finding1_conversion_response_is_bound_to_the_selected_asset() {
    const shot = { id: 'shot-a', order: 1, title: 'Shot A', scene_id: 'scene-a', prompt: '' };
    const assetA = { id: 'asset-a', _key: 'asset-a', project_id: 'project-1', name: 'a.png', kind: '2d_image', status: 'ready', analysis: {} };
    const assetB = { id: 'asset-b', _key: 'asset-b', project_id: 'project-1', name: 'b.png', kind: '2d_image', status: 'ready', analysis: {} };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.sequence = { id: 'seq-1', name: 'Seq 1', order: 1 };
    filmState.shots = [shot];
    filmState.shot = shot;
    filmState.projectAssets = [assetA, assetB];
    filmState.selectedAssetKey = 'asset-a';
    state.filmProjectId = 'project-1';
    state.filmSequenceId = 'seq-1';
    state.filmShotId = 'shot-a';
    const pending = deferred();
    apiHandler = (url, opts) => {
      if (url === '/api/film/assets/asset-a/convert/' && opts.method === 'POST') return pending.promise;
      throw new Error('unexpected api call: ' + url);
    };
    const conversion = convertFilmAsset();
    await tick();
    assert(apiCalls.some(call => call.url === '/api/film/assets/asset-a/convert/' && call.method === 'POST'), 'the conversion must target the captured asset');
    const requestBeforeSelection = filmState.convertRequest;
    // The user picks another asset of the very same shot.
    selectFilmAsset('asset-b');
    assert(filmState.selectedAssetKey === 'asset-b', 'the newly picked asset must be selected');
    assert(filmState.convertRequest === requestBeforeSelection + 1, 'an asset change must invalidate the in-flight conversion');
    const pollTokenAfterSelection = filmState.conversionPollToken;
    pending.resolve({
      asset: { ...assetA, status: 'converting' },
      job: { id: 'job-a', status: 'running', progress: 12, result: {} },
    });
    await conversion;
    const first = {
      selected_asset: filmState.selectedAssetKey,
      conversion_job_id: filmState.conversionJobId,
      conversion_asset_id: filmState.conversionAssetId,
      conversion_status: text('film-conversion-status'),
      convert_requests: filmState.convertRequest,
      poller_started: Boolean(filmState.conversionPollTimer),
      poll_token: filmState.conversionPollToken,
    };
    stopFilmConversionPolling(true);
    assert(first.selected_asset === 'asset-b', 'a late conversion must not reselect the previous asset');
    assert(first.conversion_job_id === null, 'a late conversion must not install its job id');
    assert(first.conversion_asset_id === null, 'a late conversion must not install its asset id');
    assert(!first.poller_started, 'a late conversion must not start a poller');
    assert(first.poll_token === pollTokenAfterSelection, 'a late conversion must not restart conversion polling');
    assert(!first.conversion_status.includes('job-a'), 'a late conversion must not restore the previous job status');

    // Second phase: the upload path selects a new asset without touching the
    // conversion generation, so only the asset identity check of the response
    // can reject the late conversion answer.
    selectFilmAsset('asset-a');
    const pendingConversion = deferred();
    const pendingUpload = deferred();
    const pendingAnalysis = deferred();
    apiHandler = (url, opts) => {
      if (url === '/api/film/assets/asset-a/convert/' && opts.method === 'POST') return pendingConversion.promise;
      if (url === '/api/film/projects/project-1/assets/' && opts.method === 'POST') return pendingUpload.promise;
      if (url === '/api/film/assets/asset-c/analyze/' && opts.method === 'POST') return pendingAnalysis.promise;
      throw new Error('unexpected api call: ' + url);
    };
    filmEl('film-asset-file').files = [{ name: 'c.png' }];
    const secondConversion = convertFilmAsset();
    const upload = uploadFilmAsset({ preventDefault() {} });
    await tick();
    pendingUpload.resolve({ asset: { id: 'asset-c', project_id: 'project-1', name: 'c.png', kind: '2d_image', status: 'ready' } });
    await tick();
    assert(filmState.selectedAssetKey === 'asset-c', 'the uploaded asset must be selected');
    const generationBeforeResponse = filmState.convertRequest;
    pendingConversion.resolve({
      asset: { ...assetA, status: 'converting' },
      job: { id: 'job-b', status: 'running', progress: 5, result: {} },
    });
    await secondConversion;
    const second = {
      selected_asset: filmState.selectedAssetKey,
      conversion_job_id: filmState.conversionJobId,
      conversion_asset_id: filmState.conversionAssetId,
      conversion_status: text('film-conversion-status'),
      poller_started: Boolean(filmState.conversionPollTimer),
      generation: filmState.convertRequest,
    };
    stopFilmConversionPolling(true);
    assert(second.generation === generationBeforeResponse, 'the upload selection must not silently advance the conversion generation');
    assert(second.selected_asset === 'asset-c', 'a late conversion must not reselect the previous asset');
    assert(second.conversion_job_id === null, 'a late conversion must not install its job id');
    assert(second.conversion_asset_id === null, 'a late conversion must not install its asset id');
    assert(!second.poller_started, 'a late conversion must not start a poller');
    assert(!second.conversion_status.includes('job-b'), 'a late conversion must not restore the previous job status');
    pendingAnalysis.resolve({ asset: { id: 'asset-c', project_id: 'project-1', name: 'c.png', kind: '2d_image', status: 'ready' } });
    await upload;

    // Third phase: a late conversion error must not describe the previous
    // asset either.  The upload selection keeps the conversion generation
    // untouched, so only the asset identity check of the error path can
    // reject the late failure.
    selectFilmAsset('asset-a');
    const pendingError = deferred();
    const pendingUpload2 = deferred();
    const pendingAnalysis2 = deferred();
    apiHandler = (url, opts) => {
      if (url === '/api/film/assets/asset-a/convert/' && opts.method === 'POST') return pendingError.promise;
      if (url === '/api/film/projects/project-1/assets/' && opts.method === 'POST') return pendingUpload2.promise;
      if (url === '/api/film/assets/asset-c/analyze/' && opts.method === 'POST') return pendingAnalysis2.promise;
      throw new Error('unexpected api call: ' + url);
    };
    filmEl('film-asset-file').files = [{ name: 'c.png' }];
    const errorConversion = convertFilmAsset();
    const errorUpload = uploadFilmAsset({ preventDefault() {} });
    await tick();
    pendingUpload2.resolve({ asset: { id: 'asset-c', project_id: 'project-1', name: 'c.png', kind: '2d_image', status: 'ready' } });
    await tick();
    assert(filmState.selectedAssetKey === 'asset-c', 'the uploaded asset must be selected');
    pendingError.reject(new Error('provider is not configured'));
    await errorConversion;
    const errorStatus = text('film-conversion-status');
    pendingAnalysis2.resolve({ asset: { id: 'asset-c', project_id: 'project-1', name: 'c.png', kind: '2d_image', status: 'ready' } });
    await errorUpload;
    assert(!errorStatus.includes('provider is not configured'), 'a late conversion error must not be reported for the previous asset');
    return {
      selected_asset: first.selected_asset,
      conversion_job_id: first.conversion_job_id,
      conversion_status: first.conversion_status,
      convert_requests: first.convert_requests,
      upload_selected_asset: filmState.selectedAssetKey,
      upload_phase_selected_asset: second.selected_asset,
      error_phase_status: errorStatus,
    };
  },

  async finding1_timeline_response_is_bound_to_captured_scene() {
    const shotA = { id: 'shot-a', order: 1, title: 'Shot A', scene_id: 'scene-a', prompt: '' };
    const shotB = { id: 'shot-b', order: 2, title: 'Shot B', scene_id: 'scene-b', prompt: '' };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.sequence = { id: 'seq-1', name: 'Seq 1', order: 1 };
    filmState.shots = [shotA, shotB];
    state.filmProjectId = 'project-1';
    state.filmSequenceId = 'seq-1';
    const timelineA = deferred();
    const directTimelineA = deferred();
    const directTimelineB = deferred();
    const timelineAResponses = [timelineA.promise, directTimelineA.promise];
    const timelineBResponses = [
      { timeline: { fps: 30, duration: 6, marker: 'timeline-b', tracks: [], keyframes: [] } },
      directTimelineB.promise,
    ];
    apiHandler = (url) => {
      if (url === '/api/scenes/scene-a/') return { scene: { id: 'scene-a', name: 'Scene A', nodes: [], assets: [] } };
      if (url === '/api/scenes/scene-a/timeline/') return timelineAResponses.shift();
      if (url === '/api/scenes/scene-b/') return { scene: { id: 'scene-b', name: 'Scene B', nodes: [], assets: [] } };
      if (url === '/api/scenes/scene-b/timeline/') return timelineBResponses.shift();
      throw new Error('unexpected api call: ' + url);
    };
    const selectionA = selectFilmShot('shot-a');
    await tick();
    assert(apiCalls.some(call => call.url === '/api/scenes/scene-a/timeline/'), 'shot A must reach the real production timeline loader');
    await selectFilmShot('shot-b');
    assert(state.currentScene?.id === 'scene-b', 'shot B scene must be active before the stale timeline resolves');
    assert(state.timeline?.marker === 'timeline-b', 'shot B timeline must be active before the stale timeline resolves');
    timelineA.resolve({ timeline: { fps: 30, duration: 4, marker: 'timeline-a', tracks: [], keyframes: [] } });
    await selectionA;
    const timelineCalls = apiCalls.filter(call => call.url.endsWith('/timeline/')).length;
    assert(timelineCalls >= 2, 'both production scene timeline loads must be exercised');
    assert(state.selectedId === 'scene-b', 'the active viewer selection must remain scene B');
    assert(state.currentScene?.id === 'scene-b', 'the active scene must remain scene B');
    assert(state.timeline?.marker === 'timeline-b', 'a late scene A timeline must not overwrite scene B timeline');
    assert(state.timelineSceneId === 'scene-b', 'the timeline identity must remain bound to scene B');
    assert(filmEl('tl-json').value.includes('timeline-b'), 'the timeline editor must keep scene B timeline');
    // Exercise loadTimeline directly as well, so its own response guard cannot
    // be masked by filmRestoreActiveShotScene repairing the integration race.
    let directGeneration = 0;
    const directLoad = loadTimeline('scene-a', () => directGeneration === 0);
    await tick();
    directGeneration = 1;
    directTimelineA.resolve({ timeline: { fps: 30, duration: 4, marker: 'timeline-a', tracks: [], keyframes: [] } });
    const directResult = await directLoad;
    assert(directResult === false, 'a stale direct timeline load must report that it was rejected');
    assert(state.timeline?.marker === 'timeline-b', 'the direct loader guard must reject a stale timeline response');
    assert(state.timelineSceneId === 'scene-b', 'the direct loader guard must not change the timeline scene identity');
    // The scene identity rule alone cannot reject this load: the requested
    // scene is still the selected one, so only the generation guard of the
    // loader can keep the stale response out of the timeline editor.
    let directGenerationB = 0;
    const directLoadB = loadTimeline('scene-b', () => directGenerationB === 0);
    await tick();
    directGenerationB = 1;
    directTimelineB.resolve({ timeline: { fps: 30, duration: 9, marker: 'timeline-stale-b', tracks: [], keyframes: [] } });
    const directResultB = await directLoadB;
    assert(directResultB === false, 'a stale direct timeline load for the current scene must report that it was rejected');
    assert(state.timeline?.marker === 'timeline-b', 'the direct loader guard must reject a stale timeline response of the current scene');
    assert(state.timelineSceneId === 'scene-b', 'the direct loader guard must not change the timeline scene identity');
    return {
      scene_id: state.currentScene.id,
      timeline_marker: state.timeline.marker,
      timeline_scene_id: state.timelineSceneId,
      timeline_calls: apiCalls.filter(call => call.url.endsWith('/timeline/')).length,
    };
  },

  async finding7_3d_tab_timeline_follows_the_current_scene() {
    // The shared 3D path: scene A waits for its glTF, the user picks scene B
    // and only then the slow asset of scene A resolves.
    const sceneA = {
      id: 'scene-a', name: 'Scene A', nodes: [],
      assets: [{ id: 'asset-a', name: 'A.glb', file_type: 'gltf', url: '/a.glb' }],
    };
    const sceneB = { id: 'scene-b', name: 'Scene B', nodes: [], assets: [] };
    const pending = deferred();
    gltfHandler = () => pending.promise;
    apiHandler = (url) => {
      if (url === '/api/scenes/scene-a/') return { scene: sceneA };
      if (url === '/api/scenes/scene-b/') return { scene: sceneB };
      if (url === '/api/scenes/scene-a/timeline/') return { timeline: { fps: 30, duration: 4, marker: 'timeline-a', tracks: [], keyframes: [] } };
      if (url === '/api/scenes/scene-b/timeline/') return { timeline: { fps: 30, duration: 6, marker: 'timeline-b', tracks: [], keyframes: [] } };
      throw new Error('unexpected api call: ' + url);
    };
    const selectingA = selectScene('scene-a');
    await tick();
    assert(state.selectedId === 'scene-a', 'the first scene selection must be active while its assets load');
    const selectingB = selectScene('scene-b');
    await selectingB;
    assert(state.selectedId === 'scene-b', 'the second scene selection must be the current one');
    assert(state.currentScene?.id === 'scene-b', 'the second scene must be the displayed scene');
    assert(state.timeline?.marker === 'timeline-b', 'the second scene timeline must be loaded');
    assert(state.timelineSceneId === 'scene-b', 'the timeline identity must belong to the second scene');
    const root = new StubGroup();
    root.userData = {};
    pending.resolve({ scene: root });
    await selectingA;
    const details = {
      selected_id: state.selectedId,
      scene_id: state.currentScene?.id,
      timeline_marker: state.timeline?.marker,
      timeline_scene_id: state.timelineSceneId,
      editor: filmEl('tl-json').value,
    };
    assert(details.selected_id === 'scene-b', 'the stale scene selection must not change the current scene');
    assert(details.scene_id === 'scene-b', 'the stale scene selection must not change the displayed scene');
    assert(details.timeline_marker === 'timeline-b', 'the 3D tab must not show the older scene timeline');
    assert(details.timeline_scene_id === 'scene-b', 'the timeline identity must stay bound to the current scene');
    assert(details.editor.includes('timeline-b'), 'the timeline editor must keep the current scene timeline');
    return details;
  },

  async finding1_asset_loader_response_is_bound_to_captured_scene() {
    const sceneA = {
      id: 'scene-a', name: 'Scene A', nodes: [],
      assets: [{ id: 'asset-a', name: 'A.glb', file_type: 'gltf', url: '/a.glb' }],
    };
    const sceneB = { id: 'scene-b', name: 'Scene B', nodes: [], assets: [] };
    const pending = deferred();
    gltfHandler = (url) => {
      assert(url === '/a.glb', 'the real loader must receive scene A asset URL');
      return pending.promise;
    };
    let generation = 0;
    const loadingA = loadAssetsForScene(sceneA, () => generation === 0);
    await tick();
    generation = 1;
    const loadedB = await loadAssetsForScene(sceneB, () => generation === 1);
    assert(loadedB === true, 'the current empty scene must finish its real asset load');
    const rootB = currentRoot;
    assert(rootB && rootB.children.length === 0, 'scene B must own the current empty root');
    const rootA = new StubGroup();
    rootA.userData = {};
    pending.resolve({ scene: rootA });
    const loadedA = await loadingA;
    assert(loadedA === false, 'a stale asset load must report that it was rejected');
    assert(!state.assetObjectMap['asset-a'], 'a stale loader must not write into the current scene asset map');
    assert(currentRoot === rootB, 'a stale loader must not replace the current scene root');
    assert(currentRoot.children.length === 0, 'a stale loader must not add its object to the current scene root');
    return { asset_ids: Object.keys(state.assetObjectMap), root_children: currentRoot.children.length };
  },

  async finding8_assetless_nodes_get_a_placeholder_mesh() {
    const scene = {
      id: 'scene-placeholders',
      name: 'Placeholder Scene',
      assets: [{ id: 'asset-character', name: 'Character.glb', file_type: 'gltf', url: '/character.glb' }],
      nodes: [
        {
          id: 'node-asset', name: 'Loaded Character', asset_id: 'asset-character', visible: true,
          components: { identity: { kind: 'character' }, transform: { position: [4, 0, 0] } },
        },
        {
          id: 'node-visible', name: 'Visible Character', visible: true,
          components: {
            identity: { kind: 'character' },
            transform: { position: [1.5, 0, -2], rotation: [0, 0, 0], scale: [1, 1, 1] },
            render: { material: { color: [0.2, 0.4, 0.9, 1.0] } },
          },
        },
        {
          id: 'node-hidden', name: 'Hidden Character', visible: false,
          components: { identity: { kind: 'character' }, transform: { position: [0, 0, 0] } },
        },
        {
          id: 'node-sound', name: 'Ambient Sound', visible: true,
          components: { identity: { kind: 'sound' }, transform: { position: [0, 1, 0] } },
        },
      ],
    };
    gltfHandler = (url) => {
      assert(url === '/character.glb', 'the real loader must receive the asset-backed node URL');
      return { scene: new StubObject3D() };
    };
    const loaded = await loadAssetsForScene(scene);
    assert(loaded === true, 'the real scene asset loader must complete');
    const placeholder = state.placeholderObjectMap['node-visible'];
    return {
      placeholder_count: Object.keys(state.placeholderObjectMap).length,
      placeholder_color: placeholder?.userData.placeholderColor || null,
      placeholder_position: placeholder ? [placeholder.position.x, placeholder.position.y, placeholder.position.z] : null,
      hidden_placeholder: Boolean(state.placeholderObjectMap['node-hidden']),
      sound_placeholder: Boolean(state.placeholderObjectMap['node-sound']),
      assetless_placeholder_ids: Object.keys(state.placeholderObjectMap),
      asset_node_has_placeholder: Boolean(state.placeholderObjectMap['node-asset']),
    };
  },

  async finding8_zero_asset_scene_draws_only_visual_placeholders() {
    const scene = {
      id: 'scene-zero-assets',
      name: 'Zero Asset Scene',
      assets: [],
      nodes: [
        {
          id: 'node-normal', name: 'Asset-less Character', visible: true,
          components: { identity: { kind: 'character' }, transform: { position: [1, 2, 3] } },
        },
        {
          id: 'node-camera', name: 'Camera', node_type: 'camera', visible: true,
          components: { identity: { kind: 'camera' }, transform: {} },
        },
        {
          id: 'node-light', name: 'Light', node_type: 'light', visible: true,
          components: { identity: { kind: 'light' }, transform: {} },
        },
        {
          id: 'node-sound', name: 'Sound', visible: true,
          components: { identity: { kind: 'sound' }, transform: {} },
        },
        {
          id: 'node-image', name: 'Image', visible: true,
          components: { identity: { kind: 'image' }, transform: {} },
        },
        { id: 'node-missing-components', name: 'Missing Components', visible: true },
      ],
    };
    const loaded = await loadAssetsForScene(scene);
    assert(loaded === true, 'the real zero-asset scene load must complete');
    const placeholder = state.placeholderObjectMap['node-normal'];
    return {
      placeholder_count: Object.keys(state.placeholderObjectMap).length,
      placeholder_ids: Object.keys(state.placeholderObjectMap),
      root_placeholder_count: currentRoot.children.filter(child => child.userData?.placeholder).length,
      camera_placeholder: Boolean(state.placeholderObjectMap['node-camera']),
      light_placeholder: Boolean(state.placeholderObjectMap['node-light']),
      sound_placeholder: Boolean(state.placeholderObjectMap['node-sound']),
      image_placeholder: Boolean(state.placeholderObjectMap['node-image']),
      missing_components_placeholder: Boolean(state.placeholderObjectMap['node-missing-components']),
      default_scale: placeholder ? [placeholder.scale.x, placeholder.scale.y, placeholder.scale.z] : null,
    };
  },

  async finding9_suggestion_button_creates_the_entity() {
    const shot = { id: 'shot-1', order: 1, title: 'Shot 1', scene_id: 'scene-1', prompt: 'Arda bahçede duruyor' };
    const entity = {
      id: 'entity-arda', canonical_name: 'Arda', kind: 'character',
      state: { identity: { name: 'Arda' } }, components: {}, identity_lock: [],
    };
    filmState.active = true;
    filmState.project = { id: 'project-1', title: 'Film One' };
    filmState.shots = [shot];
    filmState.shot = shot;
    state.filmProjectId = 'project-1';
    state.filmShotId = 'shot-1';
    apiHandler = (url, opts) => {
      if (url === '/api/film/shots/shot-1/suggestions/apply/' && opts.method === 'POST') {
        return {
          ok: true,
          shot,
          scene: {
            id: 'scene-1', name: 'Scene 1', assets: [],
            nodes: [{
              id: 'node-arda', name: 'Arda', visible: true,
              components: { identity: { kind: 'character' }, transform: { position: [0, 0, 0] } },
            }],
          },
          timeline: { fps: 30, duration: 4, tracks: [], keyframes: [] },
          camera: { position: [3, 2, 4], target: [0, 1, 0], fov: 50 },
          continuity: { entities: [entity], recent_shots: [] },
          updated_entity_ids: ['entity-arda'],
          notes: [],
          suggestions: [],
        };
      }
      if (url === '/api/film/projects/project-1/entities/') return { entities: [entity] };
      if (url === '/api/film/entities/entity-arda/revisions/?limit=1') return { revisions: [] };
      throw new Error('unexpected api call: ' + url);
    };
    filmRenderSuggestions([{
      name: 'Arda', kind: 'character', label: 'Arda karakterini sahneye ekle',
    }]);
    const button = filmEl('film-suggestions').children.find(child => child.dataset.name === 'Arda');
    assert(button, 'the suggestion must render an Arda approval button');
    button.dispatch('click', { preventDefault() {} });
    for (let index = 0; index < 10 && filmState.suggestionPending; index++) await tick();
    assert(!filmState.suggestionPending, 'the suggestion apply path must finish');
    const call = apiCalls.find(item => item.url.endsWith('/suggestions/apply/'));
    assert(call, 'the approval button must call the suggestion apply endpoint');
    return {
      url: call.url,
      method: call.method,
      body: call.body,
      scene_nodes: state.currentScene?.nodes?.length || 0,
      suggestions_after: filmEl('film-suggestions').children.length,
    };
  },

  async finding6_background_film_load_preserves_the_3d_viewer() {
    filmState.active = true;
    filmState.projects = [{ id: 'project-empty', title: 'Empty Film' }];
    const pending = deferred();
    apiHandler = (url) => {
      if (url === '/api/film/projects/project-empty/entities/') return pending.promise.then(() => ({ entities: [] }));
      if (url === '/api/film/projects/project-empty/sequences/') return pending.promise.then(() => ({ sequences: [] }));
      if (url === '/api/film/projects/project-empty/assets/') return pending.promise.then(() => ({ ok: true, assets: [] }));
      throw new Error('unexpected api call: ' + url);
    };
    const loading = selectFilmProject('project-empty');
    await tick();
    // The user returns to the 3D tab and loads an unrelated scene while the
    // Film project request is still in flight.
    filmState.active = false;
    state.selectedId = 'scene-3d';
    state.currentScene = { id: 'scene-3d', name: '3D Scene', nodes: [{ id: 'node-3d' }], assets: [] };
    state.selectedNodeId = 'node-3d';
    state.timeline = { fps: 24, duration: 8, marker: 'timeline-3d', tracks: [], keyframes: [] };
    state.timelineSceneId = 'scene-3d';
    state.tlTime = 2;
    currentRoot = new StubGroup();
    currentRoot.name = '3d-root';
    filmEl('tl-json').value = 'timeline-3d-editor';
    const rootBefore = currentRoot;
    pending.resolve({});
    await loading;
    assert(apiCalls.length === 3, 'the real Film project load must finish');
    assert(state.selectedId === 'scene-3d', 'a background Film load must not clear the 3D scene selection');
    assert(state.currentScene?.id === 'scene-3d', 'a background Film load must not clear the 3D scene');
    assert(state.selectedNodeId === 'node-3d', 'a background Film load must not clear the 3D node selection');
    assert(state.timeline?.marker === 'timeline-3d', 'a background Film load must not clear the 3D timeline');
    assert(state.timelineSceneId === 'scene-3d', 'a background Film load must not clear the 3D timeline identity');
    assert(state.tlTime === 2, 'a background Film load must not reset 3D playback time');
    assert(currentRoot === rootBefore && currentRoot?.name === '3d-root', 'a background Film load must not clear the 3D scene graph');
    assert(filmEl('tl-json').value === 'timeline-3d-editor', 'a background Film load must not reset the 3D timeline editor');
    assert(filmState.entities.length === 0, 'Film-owned entity state must still be cleared');
    return {
      selected_id: state.selectedId,
      scene_id: state.currentScene.id,
      timeline_marker: state.timeline.marker,
      root: currentRoot.name,
      film_entities: filmState.entities.length,
    };
  },
};

async function main() {
  const scenario = scenarios[scenarioName];
  if (!scenario) throw new Error('unknown scenario: ' + scenarioName);
  const details = await scenario();
  console.log(JSON.stringify({ ok: true, scenario: scenarioName, details: details || null }));
}

main().catch((error) => {
  console.log(JSON.stringify({ ok: false, scenario: scenarioName, error: String((error && error.stack) || error) }));
  process.exitCode = 1;
});
`;

const moduleSource = harness + scenarios;
const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'film-harness-'));
const file = path.join(outDir, 'film-console.mjs');
fs.writeFileSync(file, moduleSource, 'utf8');
try {
  const stdout = execFileSync(process.execPath, [file], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
  process.stdout.write(stdout);
} catch (error) {
  if (error.stdout) process.stdout.write(error.stdout);
  if (error.stderr) process.stderr.write(error.stderr);
  process.exitCode = error.status || 1;
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
'''


def _film_script(source: str) -> str:
    """Return the Film console script block of the Studio template."""
    marker = "// ===== Film world"
    start = source.find(marker)
    assert start >= 0, "the Studio template has no Film console script block"
    end = source.find("// ===== Studio tabs", start)
    assert end >= 0, "the Studio template has no Studio tabs marker"
    return source[start:end]


def _js_function(source: str, signature: str) -> str:
    """Return the source of one JavaScript function declaration."""
    start = source.find(signature)
    assert start >= 0, f"JavaScript function not found: {signature}"
    brace = source.find("{", start)
    depth = 0
    index = brace
    while index < len(source):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
        index += 1
    raise AssertionError(f"unbalanced JavaScript function: {signature}")


class StudioFilmConsoleGuardTests(SimpleTestCase):
    """Structural guards for the five Fix Round 1 findings.

    The behavioural coverage in ``StudioFilmConsoleBehaviourTests`` proves the
    same guards at runtime; these assertions keep the guards covered even on a
    machine without a Node runtime.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = STUDIO_TEMPLATE.read_text(encoding="utf-8")
        cls.film = _film_script(cls.source)

    # -- Important 1 ----------------------------------------------------
    def test_finding1_pending_operations_are_bound_to_the_captured_identity(self):
        composer = _js_function(self.film, "async function submitFilmComposer(")
        # The composer captures the identity it acts on before the request.
        self.assertIn("const shotId = shot.id;", composer)
        self.assertIn("const projectId = filmState.project?.id || null;", composer)
        self.assertIn("const shotRequest = filmState.shotRequest;", composer)
        self.assertIn("const request = ++filmState.composerRequest;", composer)
        # ... and re-validates it after every await before touching shared state.
        self.assertIn("filmState.shot?.id === shotId", composer)
        self.assertIn("state.filmShotId === shotId", composer)
        self.assertIn("shotRequest === filmState.shotRequest", composer)
        self.assertIn("request === filmState.composerRequest", composer)
        self.assertIn("if (!guard()) return;", composer)
        self.assertGreaterEqual(composer.count("!guard()"), 3)
        self.assertIn("if (!applied || !guard()) return;", composer)
        # The request URL uses the captured shot id, never the live selection.
        for name in ("async function filmDescribe(", "async function filmEdit("):
            with self.subTest(function=name):
                source = _js_function(self.film, name)
                self.assertIn("encodeURIComponent(shotId)", source)
                self.assertNotIn("state.filmShotId", source)
        # The shared viewer loader accepts a generation guard.
        select_scene = _js_function(self.source, "async function selectScene(")
        self.assertIn("guard=null", select_scene)
        self.assertIn("if (typeof guard === 'function' && !guard(id)) return null;", select_scene)
        # Uploads and conversions are bound to the captured project / asset.
        upload = _js_function(self.film, "async function uploadFilmAsset(")
        self.assertIn("const projectId = filmState.project.id;", upload)
        self.assertIn("const request = ++filmState.uploadRequest;", upload)
        self.assertIn(
            "if (request !== filmState.uploadRequest || filmState.project?.id !== projectId) return;",
            upload,
        )
        convert = _js_function(self.film, "async function convertFilmAsset(")
        self.assertIn("const assetId = asset.id;", convert)
        self.assertIn("const request = ++filmState.convertRequest;", convert)
        self.assertIn(
            "if (request !== filmState.convertRequest || filmState.project?.id !== projectId) return;",
            convert,
        )

    # -- Important 2 ----------------------------------------------------
    def test_finding2_empty_selectors_clear_the_film_and_viewer_state(self):
        composer = _js_function(self.film, "function filmUpdateComposer(")
        # Playback needs an active shot whose scene is the loaded scene.
        self.assertIn("shot.scene_id === state.selectedId", composer)
        for name in (
            "function filmClearProjectSelection(",
            "function filmClearSequenceSelection(",
            "function filmClearShotSelection(",
        ):
            with self.subTest(function=name):
                source = _js_function(self.film, name)
                self.assertIn("filmClearViewerState();", source)
                self.assertIn("filmInvalidateComposer();", source)
        clear_viewer = _js_function(self.film, "function filmClearViewerState(")
        self.assertIn("state.selectedId = null;", clear_viewer)
        self.assertIn("state.currentScene = null;", clear_viewer)
        self.assertIn("state.timeline = {", clear_viewer)
        self.assertIn("clearCurrentRoot();", clear_viewer)
        init = _js_function(self.film, "function initFilmSection(")
        self.assertIn("else filmClearProjectSelection();", init)
        self.assertIn("else filmClearSequenceSelection();", init)
        self.assertIn("else filmClearShotSelection();", init)
        # The no-sequence / no-shot branches clear the shared viewer as well.
        for name in ("async function selectFilmProject(", "async function selectFilmSequence("):
            with self.subTest(function=name):
                source = _js_function(self.film, name)
                self.assertIn("filmClearViewerState();", source)

    # -- Important 3 ----------------------------------------------------
    def test_finding3_inspector_responses_are_gated_on_the_captured_entity(self):
        save = _js_function(self.film, "async function saveFilmEntityState(")
        self.assertIn("const entityId = entity.id;", save)
        self.assertIn("const request = ++filmState.inspectorRequest;", save)
        self.assertIn("filmState.selectedEntityId !== entityId", save)
        self.assertIn("request !== filmState.inspectorRequest", save)
        # The stale response must not reach the shared inspector widgets.
        stale_branch = save.split("filmState.selectedEntityId !== entityId", 1)[1]
        self.assertIn("return;", stale_branch.split("filmEl('film-state-patch')", 1)[0])
        select = _js_function(self.film, "async function selectFilmEntity(")
        self.assertIn("filmState.inspectorRequest++;", select)

    # -- Important 4 ----------------------------------------------------
    def test_finding4_asset_library_is_server_backed_and_scoped_to_the_shot(self):
        project = _js_function(self.film, "async function selectFilmProject(")
        self.assertIn(
            "filmApi('/api/film/projects/' + encodeURIComponent(id) + '/assets/')",
            project,
        )
        self.assertIn("filmState.projectAssets = [];", project)
        assets = _js_function(self.film, "function filmAssets(")
        # Scene assets are limited to the selected shot's scene.
        self.assertIn("state.currentScene?.id === shotSceneId", assets)
        self.assertNotIn("state.currentScene?.assets", assets)
        self.assertIn("shotScene?.assets || []", assets)
        # The in-memory cache is only a mirror of the server response.
        cache = _js_function(self.film, "function filmCacheAsset(")
        self.assertIn("projectId=filmState.project?.id", cache)
        self.assertIn("if (projectId === filmState.project?.id)", cache)

    # -- Important 5 ----------------------------------------------------
    def test_finding5_project_switch_clears_entity_and_inspector_state(self):
        project = _js_function(self.film, "async function selectFilmProject(")
        reset_at = project.find("filmResetEntitySelection();")
        self.assertGreaterEqual(reset_at, 0)
        # The reset has to happen before the first await of the selection.
        self.assertLess(reset_at, project.find("await "))
        reset = _js_function(self.film, "function filmResetEntitySelection(")
        self.assertIn("filmState.entities = [];", reset)
        self.assertIn("filmState.selectedEntityId = null;", reset)
        self.assertIn("film-asset-entity", reset)
        self.assertIn("filmRenderEntities();", reset)
        self.assertIn("filmRenderEntityInspector();", reset)
        # The error path keeps the cleared state.
        error_branch = project.split("catch (error)", 1)[1]
        self.assertIn("filmResetEntitySelection();", error_branch)

    # -- optional polish ------------------------------------------------
    def test_optional_polish_conversion_status_and_create_guards_are_wired(self):
        self.assertIn("function filmResetConversionStatus(", self.film)
        for name in (
            "async function selectFilmProject(",
            "async function selectFilmSequence(",
            "async function selectFilmShot(",
            "function filmClearProjectSelection(",
            "function filmClearSequenceSelection(",
            "function filmClearShotSelection(",
        ):
            with self.subTest(function=name):
                self.assertIn("filmResetConversionStatus();", _js_function(self.film, name))
        actions = _js_function(self.film, "function filmUpdateCreateActions(")
        self.assertIn("filmState.createProjectPending", actions)
        self.assertIn("filmState.createSequencePending", actions)
        self.assertIn("filmState.createShotPending", actions)
        for name in (
            "async function createFilmProject(",
            "async function createFilmSequence(",
            "async function createFilmShot(",
        ):
            with self.subTest(function=name):
                source = _js_function(self.film, name)
                self.assertIn("filmState.create", source)
                self.assertIn("filmUpdateCreateActions();", source)


class StudioFilmConsoleRound2GuardTests(SimpleTestCase):
    """Node-independent guards for the open Fix Round 2 findings."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = STUDIO_TEMPLATE.read_text(encoding="utf-8")
        cls.film = _film_script(cls.source)

    def test_conversion_is_invalidated_by_every_selection_change(self):
        for name in (
            "async function selectFilmProject(",
            "async function selectFilmSequence(",
            "async function selectFilmShot(",
            "function filmClearProjectSelection(",
            "function filmClearSequenceSelection(",
            "function filmClearShotSelection(",
        ):
            with self.subTest(function=name):
                self.assertIn(
                    "filmState.convertRequest++;",
                    _js_function(self.film, name),
                )
        convert = _js_function(self.film, "async function convertFilmAsset(")
        self.assertIn("const sequenceId = filmState.sequence?.id || null;", convert)
        self.assertIn("const shotId = filmState.shot?.id || null;", convert)
        self.assertIn("filmState.sequence?.id !== sequenceId", convert)
        self.assertIn("filmState.shot?.id !== shotId", convert)
        self.assertIn("state.filmSequenceId !== sequenceId", convert)
        self.assertIn("state.filmShotId !== shotId", convert)
        self.assertIn("data.asset?.id !== assetId", convert)

    def test_timeline_and_asset_loads_are_scene_scoped_and_guarded(self):
        timeline = _js_function(self.source, "async function loadTimeline(")
        self.assertIn("sceneId=state.selectedId", timeline)
        self.assertIn("guard=null", timeline)
        self.assertIn("/api/scenes/${sceneId}/timeline/", timeline)
        self.assertNotIn("/api/scenes/${state.selectedId}/timeline/", timeline)
        await_at = timeline.find("await api(")
        guard_at = timeline.find("!guard(sceneId)", await_at)
        write_at = timeline.find("state.timeline =", await_at)
        self.assertGreater(await_at, -1)
        self.assertGreater(guard_at, await_at)
        self.assertGreater(write_at, guard_at)
        self.assertIn("state.timelineSceneId = sceneId;", timeline)

        select_scene = _js_function(self.source, "async function selectScene(")
        self.assertIn("loadAssetsForScene(state.currentScene, guard)", select_scene)
        self.assertIn("loadTimeline(id, guard)", select_scene)
        self.assertGreaterEqual(select_scene.count("!guard(id)"), 3)
        assets = _js_function(self.source, "async function loadAssetsForScene(")
        self.assertIn("sceneData, guard=null", assets)
        loader_await = assets.find("await loader.loadAsync")
        self.assertGreater(assets.find("!guard(sceneId)", loader_await), loader_await)

        restore = _js_function(self.film, "async function filmRestoreActiveShotScene(")
        self.assertIn("state.timelineSceneId === activeShot.scene_id", restore)
        self.assertIn("loadTimeline(activeShot.scene_id", restore)
        playable = _js_function(self.film, "async function applyFilmPlayableResponse(")
        self.assertIn("loadAssetsForScene(scene, guard)", playable)

    def test_viewer_clear_requires_film_tab_ownership(self):
        clear = _js_function(self.film, "function filmClearViewerState(")
        guard_at = clear.find("if (!filmState.active) return;")
        self.assertGreaterEqual(guard_at, 0)
        for mutation in (
            "clearCurrentRoot();",
            "state.selectedId = null;",
            "state.currentScene = null;",
            "state.selectedNodeId = null;",
            "state.timeline = {",
            "state.timelineSceneId = null;",
            "state.tlTime = 0;",
        ):
            with self.subTest(mutation=mutation):
                self.assertGreater(clear.find(mutation), guard_at)

    def test_behaviour_harness_injects_the_real_viewer_functions(self):
        for name in (
            "selectSceneSrc",
            "loadTimelineSrc",
            "loadAssetsForSceneSrc",
        ):
            with self.subTest(function=name):
                self.assertIn(
                    "const " + name + " = extractFunction(",
                    FILM_BEHAVIOUR_HARNESS,
                )
                self.assertIn("${" + name + "}", FILM_BEHAVIOUR_HARNESS)
        self.assertIn("missing production function:", FILM_BEHAVIOUR_HARNESS)
        self.assertNotIn("async function loadTimeline() {}", FILM_BEHAVIOUR_HARNESS)
        self.assertNotIn(
            "async function loadAssetsForScene() {}",
            FILM_BEHAVIOUR_HARNESS,
        )


class StudioFilmConsoleRound3GuardTests(SimpleTestCase):
    """Node-independent guards for the open Fix Round 3 findings.

    The behavioural coverage in ``StudioFilmConsoleBehaviourTests`` proves the
    same guards at runtime; these assertions keep them covered even on a
    machine without a Node runtime.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = STUDIO_TEMPLATE.read_text(encoding="utf-8")
        cls.film = _film_script(cls.source)

    def test_conversion_is_bound_to_the_selected_asset(self):
        select_asset = _js_function(self.film, "function selectFilmAsset(")
        # Changing the selected asset invalidates the in-flight conversion.
        self.assertIn(
            "if (filmState.selectedAssetKey !== key) filmState.convertRequest++;",
            select_asset,
        )
        invalidation_at = select_asset.find("filmState.convertRequest++;")
        self.assertGreater(invalidation_at, -1)
        self.assertLess(
            invalidation_at,
            select_asset.find("filmState.selectedAssetKey = key;"),
        )
        convert = _js_function(self.film, "async function convertFilmAsset(")
        # The response is compared against the currently selected asset ...
        self.assertIn("filmSelectedAsset()?.id !== assetId", convert)
        error_branch = convert.split("catch (error)", 1)[1]
        self.assertIn("filmSelectedAsset()?.id === assetId", error_branch)
        # ... and the comparison happens before the response is applied.
        await_at = convert.find("await filmApi(")
        compare_at = convert.find("filmSelectedAsset()?.id !== assetId", await_at)
        apply_at = convert.find("filmCacheAsset(", await_at)
        self.assertGreater(await_at, -1)
        self.assertGreater(compare_at, await_at)
        self.assertLess(compare_at, apply_at)

    def test_timeline_write_is_bound_to_the_current_scene(self):
        timeline = _js_function(self.source, "async function loadTimeline(")
        self.assertIn("sceneId !== state.selectedId", timeline)
        await_at = timeline.find("await api(")
        identity_at = timeline.find("sceneId !== state.selectedId", await_at)
        write_at = timeline.find("state.timeline =", await_at)
        self.assertGreater(identity_at, await_at)
        self.assertLess(identity_at, write_at)
        self.assertIn("state.timelineSceneId = sceneId;", timeline)
        # The 3D path keeps loading the currently selected scene ...
        select_scene = _js_function(self.source, "async function selectScene(")
        self.assertIn("loadTimeline(id, guard)", select_scene)
        # ... and the Film path keeps loading the active shot's timeline.
        restore = _js_function(self.film, "async function filmRestoreActiveShotScene(")
        self.assertIn("loadTimeline(activeShot.scene_id", restore)

    def test_behaviour_harness_covers_the_round3_races(self):
        for scenario in (
            "finding1_conversion_response_is_bound_to_the_selected_asset",
            "finding7_3d_tab_timeline_follows_the_current_scene",
        ):
            with self.subTest(scenario=scenario):
                self.assertIn(scenario, FILM_BEHAVIOUR_HARNESS)


class StudioFilmConsoleRound4GuardTests(SimpleTestCase):
    """Node-independent guard for asset-less viewer placeholders."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = STUDIO_TEMPLATE.read_text(encoding="utf-8")

    def test_assetless_nodes_get_viewer_placeholders(self):
        self.assertIn("function buildScenePlaceholder(", self.source)
        self.assertIn("placeholderObjectMap", self.source)
        assets = _js_function(self.source, "async function loadAssetsForScene(")
        self.assertIn("buildScenePlaceholder(node)", assets)


class StudioFilmConsoleSuggestionGuardTests(SimpleTestCase):
    """Node-independent guards for the advisory suggestion composer."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = STUDIO_TEMPLATE.read_text(encoding="utf-8")

    def test_suggestion_composer_has_an_explicit_approval_control(self):
        self.assertIn("film-suggestions", self.source)
        self.assertIn("suggestions/apply/", self.source)
        self.assertIn("function filmRenderSuggestions(", self.source)

    def test_suggestions_clear_for_every_selection_transition(self):
        signatures = (
            "function filmClearProjectSelection(",
            "async function selectFilmProject(",
            "function filmClearSequenceSelection(",
            "async function selectFilmSequence(",
            "function filmClearShotSelection(",
            "async function selectFilmShot(",
        )
        for signature in signatures:
            with self.subTest(signature=signature):
                function = _js_function(self.source, signature)
                self.assertIn("filmRenderSuggestions([]);", function)


@unittest.skipUnless(
    shutil.which("node"),
    "node is required for the Studio Film console behavioural harness",
)
class StudioFilmConsoleBehaviourTests(SimpleTestCase):
    """Runtime coverage for the Fix Round 1 and Fix Round 2 findings.

    Every scenario drives the real Film console JavaScript plus the real
    shared ``selectScene()``, ``loadTimeline()`` and ``loadAssetsForScene()``
    out of the Studio template and asserts observable behaviour, so removing
    a guard turns the corresponding test red.  The structural guards cover
    the same invariants when no Node runtime is available.
    """

    SCENARIOS = {
        # Important 1 - pending operations stay bound to their selection.
        "finding1_composer_response_is_bound_to_captured_shot": (
            "test_finding1_composer_response_is_bound_to_captured_shot"
        ),
        "finding1_suggestion_response_is_bound_to_captured_shot": (
            "test_finding1_suggestion_response_is_bound_to_captured_shot"
        ),
        "finding1_upload_response_is_bound_to_captured_project": (
            "test_finding1_upload_response_is_bound_to_captured_project"
        ),
        "finding1_conversion_response_is_bound_to_captured_selection": (
            "test_finding1_conversion_response_is_bound_to_captured_selection"
        ),
        "finding1_conversion_response_is_bound_to_the_selected_asset": (
            "test_finding1_conversion_response_is_bound_to_the_selected_asset"
        ),
        "finding1_timeline_response_is_bound_to_captured_scene": (
            "test_finding1_timeline_response_is_bound_to_captured_scene"
        ),
        "finding1_asset_loader_response_is_bound_to_captured_scene": (
            "test_finding1_asset_loader_response_is_bound_to_captured_scene"
        ),
        # Important 2 - empty selectors and empty branches clear the state.
        "finding2_empty_shot_option_clears_viewer": (
            "test_finding2_empty_shot_option_clears_viewer"
        ),
        "finding2_empty_project_option_clears_entities_and_viewer": (
            "test_finding2_empty_project_option_clears_entities_and_viewer"
        ),
        "finding2_playback_requires_the_selected_shot_scene": (
            "test_finding2_playback_requires_the_selected_shot_scene"
        ),
        # Important 3 - inspector responses are gated on the captured entity.
        "finding3_inspector_response_is_gated_on_the_captured_entity": (
            "test_finding3_inspector_response_is_gated_on_the_captured_entity"
        ),
        # Important 4 - the asset library is server backed and shot scoped.
        "finding4_asset_library_is_server_backed_and_scoped_to_the_shot": (
            "test_finding4_asset_library_is_server_backed_and_scoped_to_the_shot"
        ),
        # Important 5 - a project switch clears entity and inspector state.
        "finding5_project_switch_clears_entity_and_inspector_state": (
            "test_finding5_project_switch_clears_entity_and_inspector_state"
        ),
        # New Important regression - background Film work cannot clear 3D.
        "finding6_background_film_load_preserves_the_3d_viewer": (
            "test_finding6_background_film_load_preserves_the_3d_viewer"
        ),
        # Fix Round 3 - the 3D tab must not show a foreign scene timeline.
        "finding7_3d_tab_timeline_follows_the_current_scene": (
            "test_finding7_3d_tab_timeline_follows_the_current_scene"
        ),
        "finding8_assetless_nodes_get_a_placeholder_mesh": (
            "test_finding8_assetless_nodes_get_a_placeholder_mesh"
        ),
        "finding8_zero_asset_scene_draws_only_visual_placeholders": (
            "test_finding8_zero_asset_scene_draws_only_visual_placeholders"
        ),
        "finding9_suggestion_button_creates_the_entity": (
            "test_finding9_suggestion_button_creates_the_entity"
        ),
    }

    def _run_scenario(self, scenario: str) -> dict:
        node = shutil.which("node")
        if node is None:  # pragma: no cover - guarded by skipUnless
            self.fail(
                "node is required for the Studio Film console behavioural harness"
            )
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "film_harness.mjs"
            harness.write_text(FILM_BEHAVIOUR_HARNESS, encoding="utf-8")
            result = subprocess.run(
                [node, str(harness), str(STUDIO_TEMPLATE), scenario],
                capture_output=True,
                text=True,
                timeout=180,
            )
        self.assertEqual(
            result.returncode,
            0,
            f"Film console scenario {scenario!r} failed:\n"
            f"{result.stdout}\n{result.stderr}",
        )
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual(payload.get("scenario"), scenario)
        return payload.get("details") or {}

    def test_finding1_composer_response_is_bound_to_captured_shot(self):
        details = self._run_scenario("finding1_composer_response_is_bound_to_captured_shot")
        self.assertEqual(details.get("describe_url"), "/api/film/shots/shot-a/describe/")
        self.assertEqual(details.get("active_shot"), "shot-b")
        self.assertEqual(details.get("scene_id"), "scene-b")
        self.assertEqual(details.get("timeline_marker"), "timeline-b")

    def test_finding1_suggestion_response_is_bound_to_captured_shot(self):
        details = self._run_scenario("finding1_suggestion_response_is_bound_to_captured_shot")
        self.assertEqual(
            details.get("apply_url"),
            "/api/film/shots/shot-a/suggestions/apply/",
        )
        body = json.loads(details.get("apply_body") or "{}")
        self.assertEqual(body, {"name": "Arda", "kind": "character"})
        self.assertEqual(details.get("active_shot"), "shot-b")
        self.assertEqual(details.get("scene_id"), "scene-b")
        self.assertEqual(details.get("timeline_marker"), "timeline-b")
        self.assertEqual(details.get("timeline_scene_id"), "scene-b")
        self.assertEqual(details.get("continuity_marker"), "continuity-b")
        self.assertEqual(details.get("entity_requests"), 0)

    def test_finding1_upload_response_is_bound_to_captured_project(self):
        details = self._run_scenario("finding1_upload_response_is_bound_to_captured_project")
        self.assertEqual(details.get("assets"), [])

    def test_finding1_conversion_response_is_bound_to_captured_selection(self):
        details = self._run_scenario(
            "finding1_conversion_response_is_bound_to_captured_selection"
        )
        self.assertIsNone(details.get("selected_asset"))
        self.assertIsNone(details.get("conversion_job_id"))
        self.assertNotIn("job-a", details.get("conversion_status", ""))
        self.assertGreaterEqual(details.get("convert_requests", 0), 1)

    def test_finding1_conversion_response_is_bound_to_the_selected_asset(self):
        details = self._run_scenario(
            "finding1_conversion_response_is_bound_to_the_selected_asset"
        )
        # Phase 1: selecting another asset of the same shot invalidates the
        # in-flight conversion and the late answer changes nothing.
        self.assertEqual(details.get("selected_asset"), "asset-b")
        self.assertIsNone(details.get("conversion_job_id"))
        self.assertNotIn("job-a", details.get("conversion_status", ""))
        self.assertGreaterEqual(details.get("convert_requests", 0), 2)
        # Phase 2: a selection change that does not touch the conversion
        # generation is still rejected by the asset identity check.
        self.assertEqual(details.get("upload_selected_asset"), "asset-c")
        self.assertEqual(details.get("upload_phase_selected_asset"), "asset-c")
        self.assertNotIn(
            "provider is not configured",
            details.get("error_phase_status", ""),
        )

    def test_finding7_3d_tab_timeline_follows_the_current_scene(self):
        details = self._run_scenario(
            "finding7_3d_tab_timeline_follows_the_current_scene"
        )
        self.assertEqual(details.get("selected_id"), "scene-b")
        self.assertEqual(details.get("scene_id"), "scene-b")
        self.assertEqual(details.get("timeline_marker"), "timeline-b")
        self.assertEqual(details.get("timeline_scene_id"), "scene-b")

    def test_finding1_timeline_response_is_bound_to_captured_scene(self):
        details = self._run_scenario(
            "finding1_timeline_response_is_bound_to_captured_scene"
        )
        self.assertEqual(details.get("scene_id"), "scene-b")
        self.assertEqual(details.get("timeline_marker"), "timeline-b")
        self.assertEqual(details.get("timeline_scene_id"), "scene-b")
        self.assertGreaterEqual(details.get("timeline_calls", 0), 2)

    def test_finding1_asset_loader_response_is_bound_to_captured_scene(self):
        details = self._run_scenario(
            "finding1_asset_loader_response_is_bound_to_captured_scene"
        )
        self.assertEqual(details.get("asset_ids"), [])
        self.assertEqual(details.get("root_children"), 0)

    def test_finding2_empty_shot_option_clears_viewer(self):
        details = self._run_scenario("finding2_empty_shot_option_clears_viewer")
        self.assertIsNone(details.get("selected_id"))

    def test_finding2_empty_project_option_clears_entities_and_viewer(self):
        details = self._run_scenario(
            "finding2_empty_project_option_clears_entities_and_viewer"
        )
        self.assertEqual(details.get("entities"), 0)

    def test_finding2_playback_requires_the_selected_shot_scene(self):
        details = self._run_scenario("finding2_playback_requires_the_selected_shot_scene")
        self.assertEqual(details.get("selected_id"), "scene-1")

    def test_finding3_inspector_response_is_gated_on_the_captured_entity(self):
        details = self._run_scenario(
            "finding3_inspector_response_is_gated_on_the_captured_entity"
        )
        self.assertEqual(details.get("patch"), '{"name":"Phone"}')
        self.assertNotIn("Canonical state kaydedildi", details.get("status", ""))

    def test_finding4_asset_library_is_server_backed_and_scoped_to_the_shot(self):
        details = self._run_scenario(
            "finding4_asset_library_is_server_backed_and_scoped_to_the_shot"
        )
        self.assertEqual(details.get("asset_calls"), 1)
        self.assertEqual(details.get("assets"), ["asset-1"])

    def test_finding5_project_switch_clears_entity_and_inspector_state(self):
        details = self._run_scenario(
            "finding5_project_switch_clears_entity_and_inspector_state"
        )
        self.assertEqual(details.get("entities"), 0)

    def test_finding6_background_film_load_preserves_the_3d_viewer(self):
        details = self._run_scenario(
            "finding6_background_film_load_preserves_the_3d_viewer"
        )
        self.assertEqual(details.get("selected_id"), "scene-3d")
        self.assertEqual(details.get("scene_id"), "scene-3d")
        self.assertEqual(details.get("timeline_marker"), "timeline-3d")
        self.assertEqual(details.get("root"), "3d-root")
        self.assertEqual(details.get("film_entities"), 0)

    def test_finding8_assetless_nodes_get_a_placeholder_mesh(self):
        details = self._run_scenario("finding8_assetless_nodes_get_a_placeholder_mesh")
        self.assertEqual(details.get("placeholder_count"), 1)
        self.assertEqual(details.get("assetless_placeholder_ids"), ["node-visible"])
        self.assertEqual(details.get("hidden_placeholder"), False)
        self.assertEqual(details.get("sound_placeholder"), False)
        self.assertEqual(details.get("asset_node_has_placeholder"), False)
        self.assertEqual(details.get("placeholder_color"), [0.2, 0.4, 0.9, 1.0])
        self.assertEqual(details.get("placeholder_position"), [1.5, 0.0, -2.0])

    def test_finding8_zero_asset_scene_draws_only_visual_placeholders(self):
        details = self._run_scenario(
            "finding8_zero_asset_scene_draws_only_visual_placeholders"
        )
        self.assertEqual(details.get("placeholder_count"), 1)
        self.assertEqual(details.get("placeholder_ids"), ["node-normal"])
        self.assertEqual(details.get("root_placeholder_count"), 1)
        for field in (
            "camera_placeholder",
            "light_placeholder",
            "sound_placeholder",
            "image_placeholder",
            "missing_components_placeholder",
        ):
            with self.subTest(exclusion=field):
                self.assertEqual(details.get(field), False)
        self.assertEqual(details.get("default_scale"), [0.6, 0.6, 0.6])

    def test_finding9_suggestion_button_creates_the_entity(self):
        details = self._run_scenario("finding9_suggestion_button_creates_the_entity")
        self.assertEqual(details.get("method"), "POST")
        self.assertTrue(details.get("url", "").endswith("/suggestions/apply/"))
        body = json.loads(details.get("body") or "{}")
        self.assertEqual(body.get("name"), "Arda")
        self.assertEqual(details.get("scene_nodes"), 1)
        self.assertEqual(details.get("suggestions_after"), 0)

    def test_every_finding_has_a_committed_behavioural_scenario(self):
        """Each Important finding owns at least one committed scenario."""
        self.assertEqual(len(self.SCENARIOS), 18)
        for scenario, test_name in self.SCENARIOS.items():
            with self.subTest(scenario=scenario):
                self.assertTrue(hasattr(self, test_name), test_name)
