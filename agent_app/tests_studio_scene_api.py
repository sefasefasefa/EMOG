import re
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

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

