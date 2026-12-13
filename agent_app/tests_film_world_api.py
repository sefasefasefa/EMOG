import copy
import json
import math
import shutil
import tempfile
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest import mock
from uuid import UUID

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings

from agent_app import film_views, film_world, tokens
from agent_app.models import (
    FilmProject,
    FilmSequence,
    FilmShot,
    Scene,
    SceneAsset,
    SceneBinding,
    SceneGenerationJob,
    SceneNode,
    User,
    WorldAsset,
    WorldBible,
    WorldEntity,
    WorldEntityStateRevision,
)


class FilmWorldModelTests(TestCase):
    def test_world_entity_defaults_and_project_scope(self):
        u = User.objects.create(email="f@example.com", username="f")
        p = FilmProject.objects.create(user=u, title="Film")
        e = WorldEntity.objects.create(
            project=p,
            canonical_name="Arda",
            kind="character",
            components={},
            state={},
        )
        self.assertEqual(e.project_id, p.id)
        self.assertEqual(e.kind, "character")
        self.assertTrue(e.id)

    def test_shot_belongs_to_sequence_and_scene(self):
        u = User.objects.create(email="f2@example.com", username="f2")
        p = FilmProject.objects.create(user=u, title="Film")
        seq = FilmSequence.objects.create(project=p, name="Seq 1", order=1)
        scene = Scene.objects.create(user=u, name="Shot Scene")
        shot = FilmShot.objects.create(
            project=p, sequence=seq, scene=scene, order=1, title="Shot 1"
        )
        self.assertEqual(shot.sequence_id, seq.id)
        self.assertEqual(shot.scene_id, scene.id)

    def test_world_bible_defaults_are_project_scoped(self):
        u = User.objects.create(email="f3@example.com", username="f3")
        p = FilmProject.objects.create(user=u, title="Film")
        bible = WorldBible.objects.create(project=p)
        self.assertEqual(bible.project_id, p.id)
        self.assertEqual(bible.summary, "")
        self.assertEqual(bible.style_bible, {})
        self.assertEqual(bible.continuity_rules, {})

    def test_world_asset_defaults_and_entity_link(self):
        u = User.objects.create(email="f4@example.com", username="f4")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p, canonical_name="Phone", kind="prop"
        )
        asset = WorldAsset.objects.create(
            project=p,
            world_entity=entity,
            kind="2d_image",
            name="phone-ref.png",
        )
        self.assertEqual(asset.project_id, p.id)
        self.assertEqual(asset.world_entity_id, entity.id)
        self.assertEqual(asset.kind, "2d_image")
        self.assertEqual(asset.analysis, {})
        self.assertEqual(asset.derived_from, [])
        self.assertIsNone(asset.transform_job_id)
        self.assertIsNone(asset.scene_asset_id)

    def test_state_revision_records_entity_shot_and_snapshot(self):
        u = User.objects.create(email="f5@example.com", username="f5")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p, canonical_name="Arda", kind="character"
        )
        seq = FilmSequence.objects.create(project=p, name="Seq 1", order=1)
        shot = FilmShot.objects.create(project=p, sequence=seq, order=1)
        revision = WorldEntityStateRevision.objects.create(
            world_entity=entity,
            shot=shot,
            source="edit",
            patch={"appearance": {"outfit": {"tshirt": "blue"}}},
            snapshot={"appearance": {"outfit": {"tshirt": "blue"}}},
        )
        self.assertEqual(revision.world_entity_id, entity.id)
        self.assertEqual(revision.shot_id, shot.id)
        self.assertEqual(revision.source, "edit")
        self.assertEqual(revision.patch["appearance"]["outfit"]["tshirt"], "blue")

    def test_scene_binding_links_node_entity_and_asset(self):
        u = User.objects.create(email="f6@example.com", username="f6")
        p = FilmProject.objects.create(user=u, title="Film")
        scene = Scene.objects.create(user=u, name="Binding Scene")
        node = SceneNode.objects.create(scene=scene, name="Arda Node")
        entity = WorldEntity.objects.create(
            project=p, canonical_name="Arda", kind="character"
        )
        asset = WorldAsset.objects.create(project=p, world_entity=entity, kind="3d_model")
        binding = SceneBinding.objects.create(
            scene=scene,
            node=node,
            world_entity=entity,
            world_asset=asset,
            binding_type="instance",
        )
        self.assertEqual(binding.node_id, node.id)
        self.assertEqual(binding.world_entity_id, entity.id)
        self.assertEqual(binding.world_asset_id, asset.id)
        self.assertEqual(binding.locked_fields, [])


class FilmWorldHelperTests(TestCase):
    def test_apply_patch_creates_revision_and_preserves_locked_identity(self):
        from agent_app.film_world import apply_world_entity_patch

        u = User.objects.create(email="fw1@example.com", username="fw1")
        p = FilmProject.objects.create(user=u, title="Film")
        seq = FilmSequence.objects.create(project=p, name="Seq 1", order=1)
        shot = FilmShot.objects.create(project=p, sequence=seq, order=1, title="Shot 1")
        entity = WorldEntity.objects.create(
            project=p,
            canonical_name="Arda",
            kind="character",
            identity_lock=["face"],
            state={"identity": {"face": "orig", "name": "Arda", "locked_fields": []}},
        )
        rev = apply_world_entity_patch(
            entity,
            {"appearance": {"outfit": {"tshirt": "blue"}}, "identity": {"face": "changed"}},
            source="edit",
            shot=shot,
        )
        entity.refresh_from_db()
        self.assertEqual(entity.state["appearance"]["outfit"]["tshirt"], "blue")
        self.assertNotEqual(entity.state.get("identity", {}).get("face"), "changed")
        self.assertEqual(rev.source, "edit")

    def test_builtin_identity_keys_are_protected_without_explicit_lock(self):
        from agent_app.film_world import apply_world_entity_patch

        u = User.objects.create(email="fw1b@example.com", username="fw1b")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p,
            canonical_name="Arda",
            state={"identity": {"voice_id": "voice-1"}},
        )
        apply_world_entity_patch(
            entity, {"identity": {"voice_id": "voice-2"}}, source="system"
        )
        entity.refresh_from_db()
        self.assertEqual(entity.state["identity"]["voice_id"], "voice-1")

    def test_patch_preserves_state_and_component_identity_locks(self):
        from agent_app.film_world import apply_world_entity_patch

        u = User.objects.create(email="fw1c@example.com", username="fw1c")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p,
            canonical_name="Sword",
            kind="prop",
            components={
                "identity": {
                    "stable_id": "sword-1",
                    "locked_fields": ["blade_shape"],
                }
            },
            state={
                "identity": {
                    "blade_shape": "curved",
                    "gem": "ruby",
                    "locked_fields": ["gem"],
                }
            },
        )
        rev = apply_world_entity_patch(
            entity,
            {
                "identity": {
                    "blade_shape": "straight",
                    "gem": "sapphire",
                    "locked_fields": [],
                    "name": "Sword",
                }
            },
            source="prompt",
        )
        entity.refresh_from_db()
        self.assertEqual(entity.state["identity"]["blade_shape"], "curved")
        self.assertEqual(entity.state["identity"]["gem"], "ruby")
        self.assertEqual(entity.state["identity"]["name"], "Sword")
        self.assertEqual(rev.patch["identity"], {"name": "Sword"})

    def test_continuity_snapshot_is_bounded(self):
        from agent_app.film_world import build_continuity_snapshot

        u = User.objects.create(email="fw2@example.com", username="fw2")
        p = FilmProject.objects.create(user=u, title="Film")
        seq = FilmSequence.objects.create(project=p, name="Seq 1", order=1)
        scene = Scene.objects.create(user=u, name="S")
        s1 = FilmShot.objects.create(project=p, sequence=seq, scene=scene, order=1, title="S1", summary="sum1")
        s2 = FilmShot.objects.create(project=p, sequence=seq, scene=scene, order=2, title="S2", summary="sum2")
        s3 = FilmShot.objects.create(project=p, sequence=seq, scene=scene, order=3, title="S3", summary="sum3")
        s4 = FilmShot.objects.create(project=p, sequence=seq, scene=scene, order=4, title="S4", summary="sum4")
        snap = build_continuity_snapshot(p, shot=s4, last_n_shots=3)
        self.assertIn("entities", snap)
        self.assertLessEqual(len(snap.get("recent_shots", [])), 3)

    def test_ensure_world_entity_reuses_entity_in_project(self):
        from agent_app.film_world import ensure_world_entity

        u = User.objects.create(email="fw3@example.com", username="fw3")
        p = FilmProject.objects.create(user=u, title="Film")
        entity, created = ensure_world_entity(
            p,
            name="Arda",
            kind="character",
            defaults={"state": {"appearance": {"outfit": {"tshirt": "red"}}}},
            source="prompt",
        )
        self.assertTrue(created)
        self.assertEqual(entity.slug, "arda")
        self.assertEqual(entity.state["appearance"]["outfit"]["tshirt"], "red")
        self.assertEqual(entity.created_from.get("source"), "prompt")

        again, created_again = ensure_world_entity(
            p,
            name="ARDA",
            kind="character",
            defaults={"state": {"appearance": {"outfit": {"tshirt": "green"}}}},
            source="asset",
        )
        self.assertFalse(created_again)
        self.assertEqual(again.id, entity.id)
        again.refresh_from_db()
        self.assertEqual(again.state["appearance"]["outfit"]["tshirt"], "red")

    def test_ensure_world_entity_handles_unicode_names(self):
        from agent_app.film_world import ensure_world_entity

        u = User.objects.create(email="fw3b@example.com", username="fw3b")
        p = FilmProject.objects.create(user=u, title="Film")
        first, _ = ensure_world_entity(p, name="李雷", kind="character")
        second, _ = ensure_world_entity(p, name="韩梅梅", kind="character")
        again, created = ensure_world_entity(p, name="李雷", kind="character")

        self.assertNotEqual(first.id, second.id)
        self.assertFalse(created)
        self.assertEqual(again.id, first.id)

    def test_ensure_world_entity_derives_component_identity_locks(self):
        from agent_app.film_world import ensure_world_entity

        u = User.objects.create(email="fw3c@example.com", username="fw3c")
        p = FilmProject.objects.create(user=u, title="Film")
        entity, created = ensure_world_entity(
            p,
            name="Sword",
            kind="prop",
            defaults={
                "components": {
                    "identity": {
                        "stable_id": "sword-1",
                        "locked_fields": ["blade_shape"],
                    }
                }
            },
            source="asset",
        )

        self.assertTrue(created)
        self.assertEqual(entity.identity_lock, ["blade_shape"])
        self.assertEqual(
            entity.state["identity"]["locked_fields"], ["blade_shape"]
        )
        self.assertEqual(
            entity.components["identity"]["locked_fields"], ["blade_shape"]
        )

    def test_patch_rejects_free_form_text_without_mutation(self):
        from agent_app.film_world import apply_world_entity_patch

        u = User.objects.create(email="fw4@example.com", username="fw4")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p, canonical_name="Arda", state={"identity": {"name": "Arda"}}
        )
        with self.assertRaises(ValueError):
            apply_world_entity_patch(entity, "make him taller", source="prompt")
        entity.refresh_from_db()
        self.assertEqual(entity.state, {"identity": {"name": "Arda"}})
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_continuity_snapshot_is_scoped_to_selected_entities(self):
        from agent_app.film_world import build_continuity_snapshot

        u = User.objects.create(email="fw5@example.com", username="fw5")
        p = FilmProject.objects.create(user=u, title="Film")
        seq = FilmSequence.objects.create(project=p, name="Seq", order=1)
        a = WorldEntity.objects.create(project=p, canonical_name="A", kind="character")
        b = WorldEntity.objects.create(project=p, canonical_name="B", kind="prop")
        shots = []
        for i in range(1, 6):
            shot = FilmShot.objects.create(
                project=p, sequence=seq, order=i, title=f"Shot {i}", summary=f"sum {i}"
            )
            WorldEntityStateRevision.objects.create(
                world_entity=a,
                shot=shot,
                source="system",
                snapshot={"identity": {"name": "A"}, "order": i},
            )
            shots.append(shot)

        snap = build_continuity_snapshot(
            p, shot=shots[-1], entity_ids=[a.id], last_n_shots=3
        )
        self.assertEqual([e["id"] for e in snap["entities"]], [str(a.id)])
        self.assertNotIn(str(b.id), [e["id"] for e in snap["entities"]])
        self.assertEqual([s["order"] for s in snap["recent_shots"]], [5, 4, 3])
        for shot_summary in snap["recent_shots"]:
            self.assertEqual(
                set(shot_summary),
                {"id", "title", "order", "summary", "entity_state_digest"},
            )
            self.assertTrue(shot_summary["entity_state_digest"])

    def test_continuity_snapshot_respects_sequence_order(self):
        from agent_app.film_world import build_continuity_snapshot

        u = User.objects.create(email="fw7@example.com", username="fw7")
        p = FilmProject.objects.create(user=u, title="Film")
        seq1 = FilmSequence.objects.create(project=p, name="Seq 1", order=1)
        seq2 = FilmSequence.objects.create(project=p, name="Seq 2", order=2)
        old = FilmShot.objects.create(project=p, sequence=seq1, order=9, title="Old")
        current = FilmShot.objects.create(project=p, sequence=seq2, order=5, title="Current")
        future = FilmShot.objects.create(project=p, sequence=seq2, order=6, title="Future")

        snap = build_continuity_snapshot(p, shot=current, last_n_shots=10)
        ids = [s["id"] for s in snap["recent_shots"]]
        self.assertEqual(ids, [str(current.id), str(old.id)])
        self.assertNotIn(str(future.id), ids)

    def test_project_entity_to_node_components_preserves_identity(self):
        from agent_app.film_world import project_entity_to_node_components

        u = User.objects.create(email="fw6@example.com", username="fw6")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p,
            canonical_name="Arda",
            kind="character",
            components={
                "identity": {"stable_id": "stable-1", "label": "Old"},
                "animation": {"clips": "bad", "active": None},
                "physics": {"body": "dynamic"},
                "render": {"visible": True},
            },
            state={
                "identity": {"name": "Arda", "face": "round", "locked_fields": ["face"]},
                "transform": {"position": [1, 2, 3]},
                "animation": {"clips": ["idle"]},
                "physics": {"mass": 70.0},
                "model": {"primary_asset_id": "asset-1", "representation": "3d"},
                "appearance": {"outfit": {"tshirt": "blue"}},
            },
        )
        original_state = copy.deepcopy(entity.state)
        original_components = copy.deepcopy(entity.components)

        components = project_entity_to_node_components(entity)

        self.assertEqual(components["identity"]["stable_id"], "stable-1")
        self.assertEqual(components["identity"]["name"], "Arda")
        self.assertIn("face", components["identity"]["locked_fields"])
        self.assertEqual(components["transform"]["position"], [1, 2, 3])
        self.assertEqual(components["animation"]["clips"], ["idle"])
        self.assertEqual(components["physics"]["mass"], 70.0)
        self.assertEqual(components["mesh"]["asset_id"], "asset-1")
        self.assertEqual(components["appearance"]["outfit"]["tshirt"], "blue")
        self.assertEqual(entity.state, original_state)
        self.assertEqual(entity.components, original_components)

    def test_projection_merges_state_sections_and_component_locks(self):
        from agent_app.film_world import project_entity_to_node_components

        u = User.objects.create(email="fw8@example.com", username="fw8")
        p = FilmProject.objects.create(user=u, title="Film")
        entity = WorldEntity.objects.create(
            project=p,
            canonical_name="Sword",
            kind="prop",
            components={
                "identity": {
                    "stable_id": "sword-1",
                    "locked_fields": ["blade_shape"],
                },
                "skeleton": {"root": "root", "bones": [{"name": "blade"}]},
                "appearance": {"material": {"color": "silver"}},
                "props": {"scabbard": {"state": "on", "color": "brown"}},
                "model": {"representation": "3d"},
                "audio": {"voice_id": "v-base"},
                "continuity": {"facts": ["forged"]},
            },
            state={
                "identity": {
                    "blade_shape": "curved",
                    "face": "round",
                    "locked_fields": ["face"],
                },
                "skeleton": {"pose": {"arm_angle": 10}},
                "appearance": {"outfit": {"wrap": "red"}},
                "props": {"scabbard": {"state": "off"}},
                "model": {"primary_asset_id": "asset-1"},
                "audio": {"active_cues": ["hum"]},
                "continuity": {"last_seen_shot": "shot-1"},
            },
        )

        components = project_entity_to_node_components(entity)

        self.assertEqual(components["identity"]["stable_id"], "sword-1")
        self.assertIn("blade_shape", components["identity"]["locked_fields"])
        self.assertIn("face", components["identity"]["locked_fields"])
        self.assertEqual(components["skeleton"]["root"], "root")
        self.assertEqual(components["skeleton"]["bones"], [{"name": "blade"}])
        self.assertEqual(components["skeleton"]["pose"], {"arm_angle": 10})
        self.assertEqual(components["appearance"]["material"]["color"], "silver")
        self.assertEqual(components["appearance"]["outfit"]["wrap"], "red")
        self.assertEqual(components["props"]["scabbard"]["color"], "brown")
        self.assertEqual(components["props"]["scabbard"]["state"], "off")
        self.assertEqual(components["model"]["representation"], "3d")
        self.assertEqual(components["model"]["primary_asset_id"], "asset-1")
        self.assertEqual(components["audio"]["voice_id"], "v-base")
        self.assertEqual(components["audio"]["active_cues"], ["hum"])
        self.assertEqual(components["continuity"]["facts"], ["forged"])
        self.assertEqual(components["continuity"]["last_seen_shot"], "shot-1")
        self.assertEqual(components["mesh"]["asset_id"], "asset-1")


class FilmWorldApiTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create(
            email="film-api@example.com", username="film-api"
        )
        self.other = User.objects.create(
            email="film-api-other@example.com", username="film-api-other"
        )
        self.client.defaults["HTTP_HOST"] = "testserver"

    def _auth(self, user=None):
        self.client.cookies["emog_at"] = tokens.create_access_token(
            user or self.user
        )

    def _post(self, path, payload):
        return self.client.post(
            path, data=json.dumps(payload), content_type="application/json"
        )

    def _patch(self, path, payload):
        return self.client.patch(
            path, data=json.dumps(payload), content_type="application/json"
        )

    def _create_project(self, title="Film"):
        resp = self._post("/api/film/projects/", {"title": title})
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.json()["project"]

    def test_film_api_requires_auth(self):
        missing_id = "00000000-0000-0000-0000-000000000000"
        for path in (
            "/api/film/projects/",
            f"/api/film/projects/{missing_id}/",
            f"/api/film/projects/{missing_id}/entities/",
            f"/api/film/projects/{missing_id}/sequences/",
            f"/api/film/entities/{missing_id}/",
            f"/api/film/entities/{missing_id}/revisions/",
            f"/api/film/sequences/{missing_id}/shots/",
        ):
            self.assertEqual(self.client.get(path).status_code, 401, path)

    def test_project_entity_sequence_shot_crud_scoped_to_user(self):
        self._auth(self.user)
        project = self._create_project()
        pid = project["id"]
        self.assertEqual(project["title"], "Film")

        listed = self.client.get("/api/film/projects/")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([p["id"] for p in listed.json()["projects"]], [pid])

        detail = self.client.get(f"/api/film/projects/{pid}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["project"]["id"], pid)

        patched = self._patch(
            f"/api/film/projects/{pid}/",
            {"title": "Renamed", "description": "A film", "settings": {"fps": 24}},
        )
        self.assertEqual(patched.status_code, 200, patched.content)
        self.assertEqual(patched.json()["project"]["title"], "Renamed")
        self.assertEqual(patched.json()["project"]["settings"], {"fps": 24})

        entity_resp = self._post(
            f"/api/film/projects/{pid}/entities/",
            {
                "canonical_name": "Arda",
                "kind": "character",
                "state": {"identity": {"name": "Arda"}, "appearance": {"hair": "dark"}},
            },
        )
        self.assertEqual(entity_resp.status_code, 201, entity_resp.content)
        entity = entity_resp.json()["entity"]
        eid = entity["id"]
        self.assertEqual(entity["canonical_name"], "Arda")
        self.assertEqual(entity["kind"], "character")
        self.assertEqual(entity["state"]["appearance"]["hair"], "dark")

        entities = self.client.get(f"/api/film/projects/{pid}/entities/")
        self.assertEqual(entities.status_code, 200)
        self.assertEqual([e["id"] for e in entities.json()["entities"]], [eid])

        seq_resp = self._post(
            f"/api/film/projects/{pid}/sequences/",
            {"name": "Sequence 1", "order": 1, "synopsis": "Opening"},
        )
        self.assertEqual(seq_resp.status_code, 201, seq_resp.content)
        seq_id = seq_resp.json()["sequence"]["id"]

        sequences = self.client.get(f"/api/film/projects/{pid}/sequences/")
        self.assertEqual(sequences.status_code, 200)
        self.assertEqual(
            [s["id"] for s in sequences.json()["sequences"]], [seq_id]
        )

        shot_resp = self._post(
            f"/api/film/sequences/{seq_id}/shots/",
            {"title": "Shot 1", "order": 1, "summary": "Arda enters"},
        )
        self.assertEqual(shot_resp.status_code, 201, shot_resp.content)
        shot = shot_resp.json()["shot"]
        self.assertEqual(shot["project_id"], pid)
        self.assertEqual(shot["sequence_id"], seq_id)

        shots = self.client.get(f"/api/film/sequences/{seq_id}/shots/")
        self.assertEqual(shots.status_code, 200)
        self.assertEqual([s["id"] for s in shots.json()["shots"]], [shot["id"]])

        self._auth(self.other)
        missing_id = "00000000-0000-0000-0000-000000000000"
        foreign_responses = (
            self.client.get(f"/api/film/projects/{pid}/"),
            self.client.get(f"/api/film/projects/{pid}/entities/"),
            self.client.get(f"/api/film/projects/{pid}/sequences/"),
            self.client.get(f"/api/film/sequences/{seq_id}/shots/"),
            self.client.get(f"/api/film/entities/{eid}/revisions/"),
            self._patch(
                f"/api/film/entities/{eid}/",
                {"state_patch": {"appearance": {"cape": True}}},
            ),
        )
        missing_responses = (
            self.client.get(f"/api/film/projects/{missing_id}/"),
            self.client.get(f"/api/film/projects/{missing_id}/entities/"),
            self.client.get(f"/api/film/projects/{missing_id}/sequences/"),
            self.client.get(f"/api/film/sequences/{missing_id}/shots/"),
            self.client.get(f"/api/film/entities/{missing_id}/revisions/"),
            self._patch(
                f"/api/film/entities/{missing_id}/",
                {"state_patch": {"appearance": {"cape": True}}},
            ),
        )

        for index, (foreign, missing) in enumerate(
            zip(foreign_responses, missing_responses), start=1
        ):
            with self.subTest(endpoint=index):
                self.assertEqual(foreign.status_code, 404)
                self.assertEqual(missing.status_code, 404)
                # Ownership failures must not reveal whether an otherwise
                # valid UUID exists in another user's project.
                self.assertEqual(foreign.content, missing.content)

    def test_entity_patch_preserves_locks_and_records_revision(self):
        self._auth(self.user)
        pid = self._create_project()["id"]
        entity_resp = self._post(
            f"/api/film/projects/{pid}/entities/",
            {
                "canonical_name": "Arda",
                "kind": "character",
                "identity_lock": ["face"],
                "state": {"identity": {"face": "original", "name": "Arda"}},
            },
        )
        eid = entity_resp.json()["entity"]["id"]
        seq_resp = self._post(
            f"/api/film/projects/{pid}/sequences/", {"name": "Seq"}
        )
        seq_id = seq_resp.json()["sequence"]["id"]
        shot_resp = self._post(
            f"/api/film/sequences/{seq_id}/shots/", {"title": "Shot"}
        )
        shot_id = shot_resp.json()["shot"]["id"]

        resp = self._patch(
            f"/api/film/entities/{eid}/",
            {
                "state_patch": {
                    "identity": {"face": "changed"},
                    "appearance": {"outfit": {"shirt": "blue"}},
                },
                "source": "edit",
                "shot_id": shot_id,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["entity"]["state"]["identity"]["face"], "original")
        self.assertEqual(
            resp.json()["entity"]["state"]["appearance"]["outfit"]["shirt"], "blue"
        )

        revisions = self.client.get(f"/api/film/entities/{eid}/revisions/")
        self.assertEqual(revisions.status_code, 200, revisions.content)
        rows = revisions.json()["revisions"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "edit")
        self.assertEqual(rows[0]["shot_id"], shot_id)
        self.assertEqual(rows[0]["patch"].get("identity", {}), {})

        # ``patch`` is accepted as an alias for the plan-style ``state_patch``.
        alias = self._patch(
            f"/api/film/entities/{eid}/",
            {"patch": {"props": {"phone": {"open": True}}}},
        )
        self.assertEqual(alias.status_code, 200, alias.content)
        self.assertTrue(alias.json()["entity"]["state"]["props"]["phone"]["open"])

    def test_entity_patch_rejects_invalid_payload_without_mutation(self):
        self._auth(self.user)
        pid = self._create_project()["id"]
        entity = WorldEntity.objects.create(
            project=FilmProject.objects.get(id=pid),
            canonical_name="Arda",
            state={"identity": {"name": "Arda"}},
        )

        for payload in (
            {"state_patch": "make him taller"},
            {"state_patch": ["appearance"]},
            {"state_patch": {"identity": "not-an-object"}},
            {"source": "edit"},
        ):
            resp = self._patch(
                f"/api/film/entities/{entity.id}/", payload
            )
            self.assertEqual(resp.status_code, 400, (payload, resp.content))

        malformed = self.client.patch(
            f"/api/film/entities/{entity.id}/",
            data="{not-json",
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 400, malformed.content)

        entity.refresh_from_db()
        self.assertEqual(entity.state, {"identity": {"name": "Arda"}})
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_create_validation_and_foreign_shot_scene(self):
        self._auth(self.user)
        pid = self._create_project()["id"]

        missing_title = self._post("/api/film/projects/", {})
        self.assertEqual(missing_title.status_code, 400, missing_title.content)

        bad_kind = self._post(
            f"/api/film/projects/{pid}/entities/",
            {"canonical_name": "Arda", "kind": "not-a-kind"},
        )
        self.assertEqual(bad_kind.status_code, 400, bad_kind.content)

        bad_components = self._post(
            f"/api/film/projects/{pid}/entities/",
            {"canonical_name": "Arda", "components": "nope"},
        )
        self.assertEqual(bad_components.status_code, 400, bad_components.content)

        missing_name = self._post(f"/api/film/projects/{pid}/sequences/", {})
        self.assertEqual(missing_name.status_code, 400, missing_name.content)

        seq_resp = self._post(
            f"/api/film/projects/{pid}/sequences/", {"name": "Seq"}
        )
        seq_id = seq_resp.json()["sequence"]["id"]
        foreign_scene = Scene.objects.create(user=self.other, name="Foreign")

        for payload, expected_status in (
            ({"title": "Bad status", "status": "unknown"}, 400),
            ({"title": "Bad duration", "duration_sec": -1}, 400),
            ({"title": "Bad scene", "scene_id": str(foreign_scene.id)}, 404),
        ):
            resp = self._post(
                f"/api/film/sequences/{seq_id}/shots/", payload
            )
            self.assertEqual(resp.status_code, expected_status, resp.content)
        self.assertFalse(FilmShot.objects.filter(sequence_id=seq_id).exists())

        shot_resp = self._post(
            f"/api/film/sequences/{seq_id}/shots/",
            {"title": "Defaulted", "scene_id": None},
        )
        self.assertEqual(shot_resp.status_code, 201, shot_resp.content)
        self.assertEqual(shot_resp.json()["shot"]["order"], 1)
        self.assertIsNone(shot_resp.json()["shot"]["scene_id"])

    def test_entity_create_rejects_malformed_fields_without_creation(self):
        self._auth(self.user)
        project_id = self._create_project()["id"]
        cases = (
            ("kind-false", {"kind": False}),
            ("kind-zero", {"kind": 0}),
            ("kind-list", {"kind": []}),
            ("source-false", {"source": False}),
            ("source-zero", {"source": 0}),
            ("source-list", {"source": []}),
            ("state-identity", {"state": {"identity": "not-an-object"}}),
            (
                "components-identity",
                {"components": {"identity": "not-an-object"}},
            ),
        )

        for name, invalid_fields in cases:
            with self.subTest(fields=invalid_fields):
                resp = self._post(
                    f"/api/film/projects/{project_id}/entities/",
                    {"canonical_name": name, **invalid_fields},
                )

                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json()["ok"])
                self.assertEqual(WorldEntity.objects.count(), 0)
                self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_entity_create_preserves_defaults_for_missing_and_null_fields(self):
        self._auth(self.user)
        project_id = self._create_project()["id"]
        payloads = (
            {"canonical_name": "Defaulted"},
            {
                "canonical_name": "Null defaulted",
                "kind": None,
                "source": None,
                "state": None,
                "components": None,
            },
        )

        for payload in payloads:
            with self.subTest(payload=payload):
                resp = self._post(
                    f"/api/film/projects/{project_id}/entities/", payload
                )

                self.assertEqual(resp.status_code, 201, resp.content)
                entity = resp.json()["entity"]
                self.assertEqual(entity["kind"], "other")
                self.assertEqual(entity["state"], {})
                self.assertEqual(entity["components"], {})
                self.assertEqual(entity["created_from"]["source"], "manual")
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)

    def test_entity_patch_rejects_non_string_source_without_mutation(self):
        self._auth(self.user)
        pid = self._create_project()["id"]
        entity_resp = self._post(
            f"/api/film/projects/{pid}/entities/",
            {"canonical_name": "Arda", "state": {"appearance": {"hair": "dark"}}},
        )
        entity_id = entity_resp.json()["entity"]["id"]

        # Keep unexpected view exceptions as responses so every malformed value
        # must satisfy the controlled-400 contract.
        self.client.raise_request_exception = False
        try:
            for source in (False, 0, [], {"unexpected": "object"}):
                with self.subTest(source=source):
                    resp = self._patch(
                        f"/api/film/entities/{entity_id}/",
                        {
                            "state_patch": {"appearance": {"hair": "white"}},
                            "source": source,
                        },
                    )
                    self.assertEqual(resp.status_code, 400, resp.content)
                    entity = WorldEntity.objects.get(id=entity_id)
                    self.assertEqual(entity.state["appearance"]["hair"], "dark")
                    self.assertFalse(entity.revisions.exists())
        finally:
            self.client.raise_request_exception = True

    def test_project_rejects_sequence_from_another_project(self):
        self._auth(self.user)
        first_id = self._create_project("First")["id"]
        second_id = self._create_project("Second")["id"]
        sequence_resp = self._post(
            f"/api/film/projects/{second_id}/sequences/", {"name": "Second seq"}
        )
        sequence_id = sequence_resp.json()["sequence"]["id"]

        resp = self._patch(
            f"/api/film/projects/{first_id}/",
            {"active_sequence_id": sequence_id},
        )

        self.assertEqual(resp.status_code, 404)
        first = FilmProject.objects.get(id=first_id)
        self.assertIsNone(first.active_sequence)

    def test_entity_patch_rejects_shot_from_another_project(self):
        self._auth(self.user)
        first_id = self._create_project("First")["id"]
        second_id = self._create_project("Second")["id"]
        entity_resp = self._post(
            f"/api/film/projects/{first_id}/entities/",
            {"canonical_name": "Arda", "state": {"appearance": {"hair": "dark"}}},
        )
        entity_id = entity_resp.json()["entity"]["id"]
        sequence_resp = self._post(
            f"/api/film/projects/{second_id}/sequences/", {"name": "Second seq"}
        )
        sequence_id = sequence_resp.json()["sequence"]["id"]
        shot_resp = self._post(
            f"/api/film/sequences/{sequence_id}/shots/", {"title": "Second shot"}
        )
        shot_id = shot_resp.json()["shot"]["id"]

        resp = self._patch(
            f"/api/film/entities/{entity_id}/",
            {
                "state_patch": {"appearance": {"hair": "white"}},
                "shot_id": shot_id,
            },
        )

        self.assertEqual(resp.status_code, 400, resp.content)
        entity = WorldEntity.objects.get(id=entity_id)
        self.assertEqual(entity.state["appearance"]["hair"], "dark")
        self.assertFalse(entity.revisions.exists())

    def test_entity_patch_rejects_other_users_shot_as_not_found(self):
        self._auth(self.user)
        project_id = self._create_project()["id"]
        entity_resp = self._post(
            f"/api/film/projects/{project_id}/entities/",
            {"canonical_name": "Arda", "state": {"appearance": {"hair": "dark"}}},
        )
        entity_id = entity_resp.json()["entity"]["id"]
        foreign_project = FilmProject.objects.create(user=self.other, title="Foreign")
        foreign_sequence = FilmSequence.objects.create(
            project=foreign_project, name="Foreign seq"
        )
        foreign_shot = FilmShot.objects.create(
            project=foreign_project, sequence=foreign_sequence, title="Foreign shot"
        )

        resp = self._patch(
            f"/api/film/entities/{entity_id}/",
            {
                "state_patch": {"appearance": {"hair": "white"}},
                "shot_id": str(foreign_shot.id),
            },
        )

        self.assertEqual(resp.status_code, 404)
        entity = WorldEntity.objects.get(id=entity_id)
        self.assertEqual(entity.state["appearance"]["hair"], "dark")
        self.assertFalse(entity.revisions.exists())


@override_settings(FILM_LLM_ENABLED=False)
class FilmDescribeEditApiTests(TransactionTestCase):
    """Describe/edit requests must produce validated, playable shot updates."""

    def setUp(self):
        self.user = User.objects.create(
            email="film-director@example.com", username="film-director"
        )
        self.other = User.objects.create(
            email="film-director-other@example.com",
            username="film-director-other",
        )
        self.project = FilmProject.objects.create(user=self.user, title="Film")
        self.sequence = FilmSequence.objects.create(
            project=self.project, name="Sequence", order=1
        )
        self.scene = Scene.objects.create(
            user=self.user,
            name="Original scene",
            settings={
                "timeline": {"fps": 24, "duration": 4},
                "camera": {"position": [4, 3, 5], "fov": 45},
            },
        )
        self.entity = WorldEntity.objects.create(
            project=self.project,
            canonical_name="Arda",
            kind="character",
            state={"identity": {"name": "Arda"}},
        )
        self.shot = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=self.scene,
            order=1,
            title="Shot 1",
            prompt="original prompt",
            summary="original summary",
            status="draft",
            continuity_snapshot={"original": True},
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self._auth()

    def _auth(self, user=None):
        self.client.cookies["emog_at"] = tokens.create_access_token(
            user or self.user
        )

    def _post(self, action, payload, shot=None):
        shot = shot or self.shot
        return self.client.post(
            f"/api/film/shots/{shot.id}/{action}/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    @staticmethod
    def _empty_plan():
        return {
            "entities": [],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
        }

    @classmethod
    def _normalize_mutation_value(cls, value):
        """Return a stable, comparable representation of a model value."""
        if isinstance(value, dict):
            return {
                str(key): cls._normalize_mutation_value(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [
                cls._normalize_mutation_value(item)
                for item in value
            ]
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, bytes):
            return value.hex()
        if isinstance(value, float):
            if math.isnan(value):
                return "NaN"
            if math.isinf(value):
                return "Infinity" if value > 0 else "-Infinity"
            return value
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        return str(value)

    @staticmethod
    def _mutation_snapshot_models():
        return {
            "shots": FilmShot,
            "entities": WorldEntity,
            "scenes": Scene,
            "revisions": WorldEntityStateRevision,
            "nodes": SceneNode,
            "bindings": SceneBinding,
            "assets": WorldAsset,
            "scene_assets": SceneAsset,
            "jobs": SceneGenerationJob,
        }

    @classmethod
    def _snapshot_model_rows(cls, model):
        field_names = [field.attname for field in model._meta.concrete_fields]
        rows = model._default_manager.order_by("pk").values(*field_names)
        return [
            {
                field_name: cls._normalize_mutation_value(row[field_name])
                for field_name in field_names
            }
            for row in rows
        ]

    def _mutation_state(self):
        return {
            snapshot_name: self._snapshot_model_rows(model)
            for snapshot_name, model in self._mutation_snapshot_models().items()
        }

    def test_mutation_state_detects_previously_unobserved_scene_and_job_mutations(self):
        baseline = self._mutation_state()

        Scene.objects.filter(pk=self.scene.pk).update(
            meta={"stray_write": True}
        )
        SceneGenerationJob.objects.create(
            user=self.user,
            scene=self.scene,
            provider="procedural",
            mode="text_to_3d",
            status="pending",
        )

        changed = self._mutation_state()

        self.assertNotEqual(changed["scenes"], baseline["scenes"])
        self.assertNotEqual(changed["jobs"], baseline["jobs"])
        self.assertEqual(
            set(changed["scenes"][0]),
            {field.attname for field in Scene._meta.concrete_fields},
        )
        self.assertEqual(
            set(changed["jobs"][0]),
            {field.attname for field in SceneGenerationJob._meta.concrete_fields},
        )

    def test_describe_returns_playable_payload_and_updates_shot(self):
        message = 'Arda telefonu açıyor, ekranda anneden "Neredesin?" mesajı var'

        resp = self._post("describe", {"message": message})

        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(
            set(body),
            {
                "ok",
                "shot",
                "scene",
                "timeline",
                "camera",
                "continuity",
                "updated_entity_ids",
                "notes",
                "suggestions",
            },
        )
        self.assertTrue(body["ok"])
        self.assertEqual(body["updated_entity_ids"], [str(self.entity.id)])
        self.assertEqual(body["shot"]["id"], str(self.shot.id))
        self.assertEqual(body["shot"]["scene_id"], body["scene"]["id"])
        self.assertEqual(body["shot"]["prompt"], message)
        self.assertEqual(body["shot"]["summary"], message)
        self.assertEqual(body["shot"]["status"], "ready")
        self.assertEqual(body["shot"]["continuity_snapshot"], body["continuity"])
        self.assertEqual(body["scene"]["settings"]["timeline"], body["timeline"])
        self.assertEqual(body["scene"]["settings"]["camera"], body["camera"])
        self.assertIn("tracks", body["timeline"])
        self.assertLessEqual(len(body["continuity"]["recent_shots"]), 5)
        self.assertEqual(len(body["scene"]["nodes"]), 1)
        node = body["scene"]["nodes"][0]
        self.assertEqual(node["components"]["identity"]["stable_id"], str(self.entity.id))
        self.assertEqual(
            node["components"]["props"]["phone_01"]["screen"]["text"],
            "Neredesin?",
        )

        self.shot.refresh_from_db()
        self.assertEqual(self.shot.prompt, message)
        self.assertEqual(self.shot.summary, message)
        self.assertEqual(self.shot.status, "ready")
        self.assertEqual(self.shot.continuity_snapshot, body["continuity"])
        self.assertEqual(str(self.shot.scene_id), body["scene"]["id"])
        revision = self.entity.revisions.get(shot=self.shot)
        self.assertEqual(revision.source, "prompt")

    @override_settings(FILM_LLM_ENABLED=False)
    def test_generic_scene_description_creates_playable_motion(self):
        from agent_app import entity_system

        message = "bir bakkalcinin filmini yap seneryoyu sen oluştur"

        resp = self._post("describe", {"message": message})

        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["updated_entity_ids"]), 1)
        entity = WorldEntity.objects.get(
            project=self.project, canonical_name="Ana Karakter"
        )
        self.assertEqual(body["updated_entity_ids"], [str(entity.id)])
        binding = SceneBinding.objects.get(scene=self.scene, world_entity=entity)
        node = binding.node
        self.assertIsNotNone(node)
        self.assertEqual(node.scene_id, self.scene.id)

        timeline = body["timeline"]
        keyframes = timeline["keyframes"]
        self.assertGreaterEqual(len(keyframes), 2)
        self.assertGreaterEqual(
            len({keyframe["time"] for keyframe in keyframes}), 2
        )
        self.assertEqual({keyframe["action"] for keyframe in keyframes}, {"run"})
        self.assertEqual(
            {keyframe["target"] for keyframe in keyframes}, {"Ana Karakter"}
        )

        at_start = entity_system.timeline_state_at(timeline, 0.0)
        at_later = entity_system.timeline_state_at(timeline, 3.0)
        start_x = at_start["nodes"][str(node.id)]["transform"]["position"][0]
        later_x = at_later["nodes"][str(node.id)]["transform"]["position"][0]
        self.assertNotEqual(start_x, later_x)

        self.shot.refresh_from_db()
        self.assertGreater(self.shot.duration_sec, 0)
        self.assertEqual(self.shot.duration_sec, timeline["duration"])
        self.assertEqual(self.shot.prompt, message)
        self.assertEqual(self.shot.summary, message)
        self.assertEqual(self.shot.status, "ready")

    def test_representation_write_failure_is_visible_without_failing_the_plan(self):
        message = "Karakter Elif kırmızı tişört giyiyor"

        with mock.patch(
            "agent_app.film_visual.entity_system.write_gltf_asset",
            side_effect=OSError("disk full"),
        ), self.assertLogs("agent_app.film_visual", level="WARNING") as logs:
            response = self._post("describe", {"message": message})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["notes"],
            ["Elif için görsel temsil yazılamadı; planın kalanı uygulandı."],
        )
        self.assertTrue(
            any("Could not create a visual representation for Elif" in line for line in logs.output)
        )
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Elif")
        self.assertIsNone(entity.state.get("model", {}).get("primary_asset_id"))
        binding = SceneBinding.objects.get(scene=self.scene, world_entity=entity)
        self.assertIsNone(binding.node.asset_id)
        self.shot.refresh_from_db()
        self.assertEqual(self.shot.prompt, message)
        self.assertEqual(self.shot.status, "ready")
        self.assertIn(
            str(entity.id),
            [item["id"] for item in self.shot.continuity_snapshot["entities"]],
        )

    def test_edit_reuses_entity_and_records_distinct_source_label(self):
        describe = self._post(
            "describe", {"message": "Arda kırmızı tişört giyiyor"}
        )
        self.assertEqual(describe.status_code, 200, describe.content)
        second_scene = Scene.objects.create(user=self.user, name="Second scene")
        second_shot = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=second_scene,
            order=2,
            title="Shot 2",
        )
        message = 'Arda telefonu açıyor, ekranda anneden "Neredesin?" mesajı var'

        edited = self._post("edit", {"message": message}, shot=second_shot)

        self.assertEqual(edited.status_code, 200, edited.content)
        self.assertEqual(WorldEntity.objects.count(), 1)
        self.assertEqual(edited.json()["updated_entity_ids"], [str(self.entity.id)])
        self.assertEqual(self.entity.revisions.count(), 2)
        self.assertEqual(
            self.entity.revisions.get(shot=self.shot).source, "prompt"
        )
        self.assertEqual(
            self.entity.revisions.get(shot=second_shot).source, "edit"
        )
        self.entity.refresh_from_db()
        self.assertEqual(
            self.entity.state["appearance"]["outfit"]["tshirt"], "red"
        )
        self.assertEqual(
            self.entity.state["props"]["phone_01"]["screen"]["from"], "Anne"
        )
        second_shot.refresh_from_db()
        self.assertEqual(second_shot.prompt, message)
        self.assertEqual(second_shot.summary, message)
        self.assertEqual(second_shot.status, "ready")
        binding = SceneBinding.objects.get(scene=second_scene)
        self.assertEqual(binding.world_entity_id, self.entity.id)
        self.assertEqual(
            binding.node.components["identity"]["stable_id"], str(self.entity.id)
        )

    def test_edit_creates_a_new_entity_with_edit_revision_provenance(self):
        response = self._post(
            "edit", {"message": "Karakter Elif kırmızı tişört giyiyor"}
        )

        self.assertEqual(response.status_code, 200, response.content)
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Elif")
        self.assertEqual(entity.created_from.get("source"), "edit")
        revision = entity.revisions.get(shot=self.shot)
        self.assertEqual(revision.source, "edit")

    def test_invalid_free_form_and_failed_planners_never_mutate(self):
        baseline = self._mutation_state()
        cases = (
            ("invalid-schema", {**self._empty_plan(), "entities": "bad"}, None),
            (
                "unknown-action",
                {
                    **self._empty_plan(),
                    "timeline_actions": [
                        {
                            "time": 0,
                            "action": "rewrite_world",
                            "target": "Arda",
                            "params": {},
                        }
                    ],
                },
                None,
            ),
            (
                "extra-field",
                {
                    **self._empty_plan(),
                    "entities": [
                        {
                            "name": "Arda",
                            "kind": "character",
                            "state_patch": {},
                            "unexpected": True,
                        }
                    ],
                },
                None,
            ),
            (
                "bad-type",
                {
                    **self._empty_plan(),
                    "timeline_actions": [
                        {
                            "time": "now",
                            "action": "wave",
                            "target": "Arda",
                            "params": {},
                        }
                    ],
                },
                None,
            ),
            ("malformed-json", '{"entities": [', None),
            ("free-form", "make Arda taller", None),
            ("planner-error", None, RuntimeError("planner unavailable")),
        )

        for name, plan, error in cases:
            with self.subTest(case=name):
                patch_kwargs = {"side_effect": error} if error else {"return_value": plan}
                with mock.patch.object(
                    film_views,
                    "build_plan_or_fallback",
                    create=True,
                    **patch_kwargs,
                ), mock.patch.object(
                    film_views, "apply_plan", create=True
                ) as apply_mock:
                    resp = self._post("edit", {"message": "Arda mavi tişört giyiyor"})
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json()["ok"])
                self.assertEqual(resp.json()["code"], "invalid_plan")
                apply_mock.assert_not_called()
                self.assertEqual(self._mutation_state(), baseline)

    def test_valid_plan_application_failure_rolls_back_everything(self):
        plan = {
            "entities": [
                {
                    "name": "Arda",
                    "kind": "character",
                    "state_patch": {"appearance": {"outfit": {"tshirt": "blue"}}},
                }
            ],
            "scene_updates": {"name": "Must roll back"},
            "timeline_actions": [
                {"time": 0, "action": "wave", "target": "Nobody", "params": {}}
            ],
            "notes": [],
        }
        baseline = self._mutation_state()

        with mock.patch.object(
            film_views, "build_plan_or_fallback", create=True, return_value=plan
        ):
            resp = self._post("describe", {"message": "Arda mavi tişört giyiyor"})

        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(resp.json()["code"], "invalid_plan")
        self.assertEqual(self._mutation_state(), baseline)

    def test_failed_application_rolls_back_partial_shot_metadata(self):
        baseline = self._mutation_state()

        def fail_after_partial_metadata(plan, **kwargs):
            shot = kwargs["shot"]
            shot.prompt = "partial prompt"
            shot.summary = "partial summary"
            shot.status = "ready"
            shot.save(update_fields=["prompt", "summary", "status", "updated_at"])
            raise ValueError("forced application failure")

        with mock.patch.object(
            film_views,
            "apply_plan",
            create=True,
            side_effect=fail_after_partial_metadata,
        ):
            resp = self._post("describe", {"message": "Arda mavi tişört giyiyor"})

        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(resp.json()["code"], "invalid_plan")
        self.assertEqual(self._mutation_state(), baseline)

    def test_response_encoding_failure_rolls_back_all_state(self):
        """A failure while encoding the response must undo every write."""
        baseline = self._mutation_state()

        def unserializable_shot(shot):
            return {"id": str(shot.id), "broken": object()}

        with mock.patch.object(
            film_views, "_serialize_shot", side_effect=unserializable_shot
        ):
            with self.assertRaises(TypeError):
                self._post("describe", {"message": "Arda mavi tişört giyiyor"})

        self.assertEqual(self._mutation_state(), baseline)
        self.assertEqual(WorldEntityStateRevision.objects.count(), 0)
        self.assertEqual(SceneNode.objects.count(), 0)
        self.shot.refresh_from_db()
        self.assertEqual(self.shot.prompt, "original prompt")
        self.assertEqual(self.shot.summary, "original summary")
        self.assertEqual(self.shot.status, "draft")
        self.assertEqual(self.shot.continuity_snapshot, {"original": True})
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.state, {"identity": {"name": "Arda"}})
        self.scene.refresh_from_db()
        self.assertEqual(self.scene.name, "Original scene")
        self.assertEqual(
            self.scene.settings["timeline"], {"fps": 24, "duration": 4}
        )

    def test_malformed_request_fields_return_400_before_planning(self):
        asset = WorldAsset.objects.create(project=self.project, kind="3d_model")
        valid_id = str(asset.id)
        payloads = (
            {},
            {"message": None},
            {"message": False},
            {"message": 7},
            {"message": []},
            {"message": ""},
            {"message": "   "},
            {"message": "x" * 2001},
            {"message": "Arda", "attachments": None},
            {"message": "Arda", "attachments": {}},
            {"message": "Arda", "attachments": valid_id},
            {"message": "Arda", "attachments": [None]},
            {"message": "Arda", "attachments": [7]},
            {"message": "Arda", "attachments": [[]]},
            {"message": "Arda", "attachments": ["not-a-uuid"]},
            {"message": "Arda", "attachments": ["https://example.com/a.glb"]},
            {"message": "Arda", "attachments": ["../secret.glb"]},
            {"message": "Arda", "attachments": [{}]},
            {"message": "Arda", "attachments": [{"asset_id": 7}]},
            {
                "message": "Arda",
                "attachments": [{"asset_id": valid_id, "url": "https://evil.test"}],
            },
            {"message": "Arda", "attachments": [valid_id] * 21},
        )
        baseline = self._mutation_state()

        with mock.patch.object(
            film_views, "build_plan_or_fallback", create=True
        ) as planner:
            for payload in payloads:
                with self.subTest(payload=payload):
                    resp = self._post("describe", payload)
                    self.assertEqual(resp.status_code, 400, resp.content)
                    self.assertFalse(resp.json()["ok"])
                    self.assertEqual(resp.json()["code"], "invalid_request")
                    self.assertEqual(self._mutation_state(), baseline)
            malformed = self.client.post(
                f"/api/film/shots/{self.shot.id}/describe/",
                data="{not-json",
                content_type="application/json",
            )
            self.assertEqual(malformed.status_code, 400, malformed.content)
            non_object = self._post("describe", ["not", "an", "object"])
            self.assertEqual(non_object.status_code, 400, non_object.content)
        planner.assert_not_called()
        self.assertEqual(self._mutation_state(), baseline)

    def test_malformed_json_body_returns_400_invalid_request_without_mutation(self):
        baseline = self._mutation_state()
        url = f"/api/film/shots/{self.shot.id}/describe/"

        with mock.patch.object(
            film_views, "build_plan_or_fallback", create=True
        ) as planner:
            malformed = self.client.post(
                url, data="{not-json", content_type="application/json"
            )
            self.assertEqual(malformed.status_code, 400, malformed.content)
            self.assertFalse(malformed.json()["ok"])
            self.assertEqual(malformed.json()["code"], "invalid_request")

            non_object = self.client.post(
                url,
                data=json.dumps(["not", "an", "object"]),
                content_type="application/json",
            )
            self.assertEqual(non_object.status_code, 400, non_object.content)
            self.assertFalse(non_object.json()["ok"])
            self.assertEqual(non_object.json()["code"], "invalid_request")

        planner.assert_not_called()
        self.assertEqual(self._mutation_state(), baseline)

    def test_unrelated_endpoints_keep_invalid_json_error_code(self):
        malformed = self.client.post(
            "/api/film/projects/",
            data="{not-json",
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 400, malformed.content)
        self.assertFalse(malformed.json()["ok"])
        self.assertEqual(malformed.json()["code"], "invalid_json")

    def test_valid_attachment_reference_forms_are_accepted(self):
        asset = WorldAsset.objects.create(
            project=self.project, world_entity=self.entity, kind="3d_model"
        )

        for reference in (str(asset.id), {"asset_id": str(asset.id)}):
            with self.subTest(reference=reference):
                resp = self._post(
                    "describe",
                    {
                        "message": "Arda kırmızı tişört giyiyor",
                        "attachments": [reference],
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.content)
                self.assertEqual(
                    resp.json()["updated_entity_ids"], [str(self.entity.id)]
                )
        # The describe now gives the entity a procedural stand-in, so the
        # project holds the uploaded attachment plus one generated stand-in.
        self.assertEqual(WorldAsset.objects.filter(source="upload").count(), 1)
        self.assertEqual(WorldAsset.objects.filter(source="generated").count(), 1)

    def test_configured_planner_receives_normalized_attachment_ids(self):
        first = WorldAsset.objects.create(project=self.project, kind="3d_model")
        second = WorldAsset.objects.create(project=self.project, kind="3d_model")
        captured = {}

        def planner(**kwargs):
            captured.update(kwargs)
            return self._empty_plan()

        with override_settings(FILM_PLANNER=planner):
            resp = self._post(
                "describe",
                {
                    "message": "Arda kırmızı tişört giyiyor",
                    "attachments": [
                        {"asset_id": str(second.id)},
                        str(first.id).upper(),
                    ],
                },
            )

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(
            captured.get("attachment_asset_ids"), [str(second.id), str(first.id)]
        )
        self.assertTrue(
            all(
                isinstance(value, str)
                for value in captured.get("attachment_asset_ids", [])
            )
        )
        self.assertEqual(captured.get("message"), "Arda kırmızı tişört giyiyor")

    def test_configured_planner_output_is_strictly_validated(self):
        asset = WorldAsset.objects.create(project=self.project, kind="3d_model")
        captured = {}

        def planner(**kwargs):
            captured.update(kwargs)
            return "make Arda taller"

        baseline = self._mutation_state()
        with override_settings(FILM_PLANNER=planner):
            resp = self._post(
                "describe",
                {
                    "message": "Arda kırmızı tişört giyiyor",
                    "attachments": [str(asset.id)],
                },
            )

        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(resp.json()["code"], "invalid_plan")
        self.assertEqual(captured.get("attachment_asset_ids"), [str(asset.id)])
        self.assertEqual(self._mutation_state(), baseline)

    def test_invalid_attachments_are_never_forwarded_to_planner(self):
        asset = WorldAsset.objects.create(project=self.project, kind="3d_model")
        captured = []

        def planner(**kwargs):
            captured.append(kwargs)
            return self._empty_plan()

        baseline = self._mutation_state()
        payloads = (
            {"message": "Arda", "attachments": [{"url": "https://evil.test/a.glb"}]},
            {
                "message": "Arda",
                "attachments": [{"asset_id": str(asset.id), "path": "C:/secret"}],
            },
            {"message": "Arda", "attachments": ["https://example.com/a.glb"]},
            {"message": "Arda", "attachments": [{"asset_id": str(asset.id), "x": 1}]},
        )

        with override_settings(FILM_PLANNER=planner):
            for payload in payloads:
                with self.subTest(payload=payload):
                    resp = self._post("describe", payload)
                    self.assertEqual(resp.status_code, 400, resp.content)
                    self.assertEqual(resp.json()["code"], "invalid_request")

        self.assertEqual(captured, [])
        self.assertEqual(self._mutation_state(), baseline)

    def test_foreign_cross_project_and_missing_attachments_are_404(self):
        owned = WorldAsset.objects.create(project=self.project, kind="3d_model")
        valid = self._post(
            "describe",
            {"message": "Arda kırmızı tişört giyiyor", "attachments": [str(owned.id)]},
        )
        self.assertEqual(valid.status_code, 200, valid.content)
        foreign_project = FilmProject.objects.create(user=self.other, title="Foreign")
        foreign = WorldAsset.objects.create(project=foreign_project, kind="3d_model")
        other_project = FilmProject.objects.create(user=self.user, title="Other")
        cross_project = WorldAsset.objects.create(project=other_project, kind="3d_model")
        missing_id = "00000000-0000-0000-0000-000000000000"
        baseline = self._mutation_state()

        for asset_id in (str(foreign.id), str(cross_project.id), missing_id):
            with self.subTest(asset_id=asset_id):
                resp = self._post(
                    "edit",
                    {"message": "Arda mavi tişört giyiyor", "attachments": [asset_id]},
                )
                self.assertEqual(resp.status_code, 404, resp.content)
                self.assertEqual(self._mutation_state(), baseline)

    def test_auth_owner_scope_and_malformed_shot_ids(self):
        self.client.cookies.clear()
        unauthenticated = self._post("describe", {"message": "Arda"})
        self.assertEqual(unauthenticated.status_code, 401)

        self._auth(self.user)
        owned = self._post("describe", {"message": "Arda kırmızı tişört giyiyor"})
        self.assertEqual(owned.status_code, 200, owned.content)

        self._auth(self.other)
        missing_id = "00000000-0000-0000-0000-000000000000"
        foreign_edit = self._post(
            "edit", {"message": "Arda mavi tişört giyiyor"}
        )
        missing_edit = self.client.post(
            f"/api/film/shots/{missing_id}/edit/",
            data=json.dumps({"message": "Arda mavi tişört giyiyor"}),
            content_type="application/json",
        )
        foreign_describe = self._post(
            "describe", {"message": "Arda mavi tişört giyiyor"}
        )
        missing_describe = self.client.post(
            f"/api/film/shots/{missing_id}/describe/",
            data=json.dumps({"message": "Arda mavi tişört giyiyor"}),
            content_type="application/json",
        )

        for endpoint, foreign, missing in (
            ("edit", foreign_edit, missing_edit),
            ("describe", foreign_describe, missing_describe),
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(foreign.status_code, 404)
                self.assertEqual(missing.status_code, 404)
                self.assertEqual(foreign.content, missing.content)

        malformed = self.client.post(
            "/api/film/shots/not-a-uuid/describe/",
            data=json.dumps({"message": "Arda"}),
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 404)

    def test_pipeline_uses_last_five_shot_snapshot(self):
        self.shot.order = 7
        self.shot.save(update_fields=["order"])
        for order in range(1, 7):
            FilmShot.objects.create(
                project=self.project,
                sequence=self.sequence,
                order=order,
                title=f"Prior {order}",
            )
        message = "x" * 2000

        with mock.patch.object(
            film_views,
            "build_continuity_snapshot",
            create=True,
            wraps=film_world.build_continuity_snapshot,
        ) as snapshot_mock:
            with mock.patch.object(
                film_views,
                "build_plan_or_fallback",
                create=True,
                return_value=self._empty_plan(),
            ) as planner:
                resp = self._post("describe", {"message": message})

        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(snapshot_mock.call_args.kwargs["last_n_shots"], 5)
        snapshot = planner.call_args.kwargs["snapshot"]
        self.assertEqual(snapshot["last_n_shots"], 5)
        self.assertEqual(len(snapshot["recent_shots"]), 5)
        self.assertEqual(planner.call_args.kwargs["message"], message)

    def test_describe_endpoint_forwards_source_prompt(self):
        """Describe route must call build_plan_or_fallback with source='prompt'."""
        with mock.patch.object(
            film_views,
            "build_plan_or_fallback",
            create=True,
            return_value=self._empty_plan(),
        ) as planner:
            resp = self._post("describe", {"message": "Arda runs"})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(planner.call_args.kwargs["source"], "prompt")

    def test_edit_endpoint_forwards_source_edit(self):
        """Edit route must call build_plan_or_fallback with source='edit'."""
        second_scene = Scene.objects.create(user=self.user, name="Second scene")
        second_shot = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=second_scene,
            order=2,
            title="Shot 2",
        )
        with mock.patch.object(
            film_views,
            "build_plan_or_fallback",
            create=True,
            return_value=self._empty_plan(),
        ) as planner:
            resp = self._post("edit", {"message": "Arda walks"}, shot=second_shot)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(planner.call_args.kwargs["source"], "edit")

    def test_generic_scene_description_creates_playable_motion(self):
        """The exact regression sentence produces a playable scene with motion."""
        from agent_app import entity_system

        message = "bir bakkalcinin filmini yap seneryoyu sen oluştur"
        resp = self._post("describe", {"message": message})

        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertTrue(body["ok"])

        # One canonical entity created
        self.assertEqual(len(body["updated_entity_ids"]), 1)
        entity_id = body["updated_entity_ids"][0]
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Ana Karakter")
        self.assertEqual(str(entity.id), entity_id)

        # Scene has a node and binding for that entity
        scene_data = body["scene"]
        self.assertEqual(len(scene_data["nodes"]), 1)
        node = scene_data["nodes"][0]
        node_id = node["id"]
        binding = SceneBinding.objects.get(scene=self.shot.scene, world_entity=entity)
        self.assertEqual(str(binding.node_id), node_id)
        self.assertEqual(binding.world_entity_id, entity.id)

        # Timeline has at least two keyframes with distinct times
        timeline = body["timeline"]
        keyframes = timeline["keyframes"]
        self.assertGreaterEqual(len(keyframes), 2)
        times = [kf["time"] for kf in keyframes]
        self.assertGreater(len(set(times)), 1)

        # Keyframe actions include at least two "run" with distinct times targeting the character
        run_keyframes = [kf for kf in keyframes if kf["action"] == "run"]
        self.assertGreaterEqual(len(run_keyframes), 2)
        run_times = [kf["time"] for kf in run_keyframes]
        self.assertGreater(len(set(run_times)), 1)
        for kf in run_keyframes:
            self.assertEqual(kf["target"], "Ana Karakter")

        # timeline_state_at at t=0.0 and t=3.0 produce different node x positions
        state_at_0 = entity_system.timeline_state_at(timeline, 0.0)
        state_at_3 = entity_system.timeline_state_at(timeline, 3.0)
        pos_0 = state_at_0["nodes"][node_id]["transform"]["position"][0]
        pos_3 = state_at_3["nodes"][node_id]["transform"]["position"][0]
        self.assertNotEqual(pos_0, pos_3)

        # Refresh shot to get updated duration_sec from the database
        self.shot.refresh_from_db()

        # Shot duration matches timeline duration and is > 0
        self.assertEqual(self.shot.duration_sec, timeline["duration"])
        self.assertGreater(self.shot.duration_sec, 0)

        # Shot prompt and summary equal the exact request text
        self.assertEqual(self.shot.prompt, message)
        self.assertEqual(self.shot.summary, message)
        self.assertEqual(self.shot.status, "ready")


class FilmSuggestionApplyApiTests(TransactionTestCase):
    """Approved suggestions create canonical entities only on explicit POST."""

    def setUp(self):
        self.user = User.objects.create(
            email="film-suggestions@example.com", username="film-suggestions"
        )
        self.other = User.objects.create(
            email="film-suggestions-other@example.com",
            username="film-suggestions-other",
        )
        self.project = FilmProject.objects.create(user=self.user, title="Film")
        self.sequence = FilmSequence.objects.create(
            project=self.project, name="Sequence", order=1
        )
        self.scene = Scene.objects.create(user=self.user, name="Suggestion scene")
        self.shot = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=self.scene,
            order=1,
            title="Shot 1",
            prompt="original prompt",
            summary="original summary",
            status="draft",
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self._auth()

    def _auth(self, user=None):
        self.client.cookies["emog_at"] = tokens.create_access_token(
            user or self.user
        )

    def _post_suggestion(self, payload, shot=None):
        shot = shot or self.shot
        return self.client.post(
            f"/api/film/shots/{shot.id}/suggestions/apply/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_suggestion_apply_creates_the_entity_node_and_representation(self):
        response = self._post_suggestion({"name": "Arda", "kind": "character"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(
            WorldEntity.objects.filter(
                project=self.project, canonical_name="Arda"
            ).count(),
            1,
        )
        nodes = SceneNode.objects.filter(scene=self.scene, name="Arda")
        self.assertEqual(nodes.count(), 1)
        node = nodes.get()
        self.assertIsNotNone(node.asset_id)
        self.assertTrue(
            SceneAsset.objects.filter(id=node.asset_id, scene=self.scene).exists()
        )
        self.shot.refresh_from_db()
        self.assertEqual(self.shot.prompt, "original prompt")
        self.assertEqual(self.shot.summary, "original summary")
        self.assertEqual(self.shot.status, "draft")

    def test_suggestion_apply_rejects_an_unknown_kind(self):
        invalid_kinds = ("", [], {}, False, None, ["character"], "dragon")
        for kind in invalid_kinds:
            with self.subTest(kind=kind):
                response = self._post_suggestion({"name": "Arda", "kind": kind})
                self.assertEqual(response.status_code, 400, response.content)
                self.assertFalse(
                    WorldEntity.objects.filter(
                        project=self.project, canonical_name="Arda"
                    ).exists()
                )

    def test_suggestion_apply_defaults_an_omitted_kind_to_character(self):
        response = self._post_suggestion({"name": "Arda"})

        self.assertEqual(response.status_code, 200, response.content)
        entity = WorldEntity.objects.get(
            project=self.project, canonical_name="Arda"
        )
        self.assertEqual(entity.kind, "character")

    def test_suggestion_apply_serialization_failure_propagates_and_rolls_back(self):
        with mock.patch.object(
            film_views, "_serialize_shot", side_effect=ValueError("boom")
        ):
            with self.assertRaisesRegex(ValueError, "boom"):
                self._post_suggestion({"name": "Arda", "kind": "character"})

        self.assertFalse(WorldEntity.objects.exists())

    def test_suggestion_apply_requires_auth(self):
        self.client.cookies.pop("emog_at")

        response = self._post_suggestion({"name": "Arda", "kind": "character"})

        self.assertEqual(response.status_code, 401, response.content)
        self.assertFalse(WorldEntity.objects.exists())

    def test_suggestion_apply_returns_404_for_a_foreign_shot(self):
        foreign_project = FilmProject.objects.create(user=self.other, title="Foreign")
        foreign_sequence = FilmSequence.objects.create(
            project=foreign_project, name="Foreign sequence", order=1
        )
        foreign_scene = Scene.objects.create(user=self.other, name="Foreign scene")
        foreign_shot = FilmShot.objects.create(
            project=foreign_project,
            sequence=foreign_sequence,
            scene=foreign_scene,
            order=1,
            title="Foreign shot",
        )

        response = self._post_suggestion(
            {"name": "Arda", "kind": "character"}, shot=foreign_shot
        )

        self.assertEqual(response.status_code, 404, response.content)
        self.assertFalse(WorldEntity.objects.exists())

    def test_suggestion_apply_is_idempotent_for_the_same_name(self):
        first = self._post_suggestion({"name": "Arda", "kind": "character"})
        second = self._post_suggestion({"name": "Arda", "kind": "character"})

        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(
            WorldEntity.objects.filter(
                project=self.project, canonical_name="Arda"
            ).count(),
            1,
        )
        self.assertEqual(SceneNode.objects.filter(scene=self.scene, name="Arda").count(), 1)
        self.assertEqual(SceneAsset.objects.filter(scene=self.scene).count(), 1)

    def test_describe_response_carries_suggestions_without_creating_entities(self):
        response = self.client.post(
            f"/api/film/shots/{self.shot.id}/describe/",
            data=json.dumps({"message": "Arda bahçede duruyor"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        suggestions = response.json()["suggestions"]
        self.assertIn(
            {
                "name": "Arda",
                "kind": "character",
                "label": "Arda karakterini sahneye ekle",
            },
            suggestions,
        )
        self.assertFalse(
            WorldEntity.objects.filter(
                project=self.project, canonical_name="Arda"
            ).exists()
        )

    def test_suggestion_apply_reuses_an_existing_same_kind_entity(self):
        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )

        response = self._post_suggestion({"name": "Arda", "kind": "character"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            WorldEntity.objects.filter(
                project=self.project, canonical_name="Arda"
            ).count(),
            1,
        )
        self.assertEqual(response.json()["updated_entity_ids"], [str(entity.id)])
        self.assertTrue(
            SceneNode.objects.filter(scene=self.scene, name="Arda").exists()
        )

    def test_suggestion_apply_rejects_an_existing_entity_of_a_different_kind(self):
        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="prop"
        )

        response = self._post_suggestion({"name": "Arda", "kind": "character"})

        self.assertEqual(response.status_code, 400, response.content)
        entity.refresh_from_db()
        self.assertEqual(entity.kind, "prop")
        self.assertEqual(WorldEntity.objects.count(), 1)


class FilmAssetApiTests(TransactionTestCase):
    """Task 4: film asset ingest, analysis and 2D->3D conversion endpoints."""

    def setUp(self):
        self.user = User.objects.create(
            email="film-asset@example.com", username="film-asset"
        )
        self.other = User.objects.create(
            email="film-asset-other@example.com", username="film-asset-other"
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.media_root, ignore_errors=True))
        media_override = override_settings(MEDIA_ROOT=self.media_root)
        media_override.enable()
        self.addCleanup(media_override.disable)

    # -- helpers ---------------------------------------------------------
    def _auth(self, user=None):
        self.client.cookies["emog_at"] = tokens.create_access_token(
            user or self.user
        )

    def _post(self, path, payload):
        return self.client.post(
            path, data=json.dumps(payload), content_type="application/json"
        )

    def _project(self, user=None, title="Film"):
        return FilmProject.objects.create(user=user or self.user, title=title)

    @staticmethod
    def _png_bytes():
        from PIL import Image

        buffer = BytesIO()
        Image.new("RGB", (2, 2), (12, 34, 56)).save(buffer, format="PNG")
        return buffer.getvalue()

    @staticmethod
    def _jpeg_bytes():
        from PIL import Image

        buffer = BytesIO()
        Image.new("RGB", (2, 2), (12, 34, 56)).save(buffer, format="JPEG")
        return buffer.getvalue()

    @staticmethod
    def _valid_glb_bytes():
        import struct

        json_chunk = json.dumps(
            {
                "asset": {"version": "2.0"},
                "buffers": [{"byteLength": 8}],
                "bufferViews": [
                    {"buffer": 0, "byteOffset": 0, "byteLength": 8}
                ],
            }
        ).encode("utf-8")
        while len(json_chunk) % 4:
            json_chunk += b" "
        bin_chunk = b"\x00" * 8
        total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
        buf = b"glTF" + struct.pack("<II", 2, total)
        buf += struct.pack("<II", len(json_chunk), 0x4E4F534A) + json_chunk
        buf += struct.pack("<II", len(bin_chunk), 0x004E4942) + bin_chunk
        return buf

    def _upload(self, project, *, filename="ref.png", content=None, kind=None,
                entity=None, name=None):
        data = {
            "file": SimpleUploadedFile(
                filename,
                self._png_bytes() if content is None else content,
                content_type="image/png",
            )
        }
        if kind is not None:
            data["kind"] = kind
        if entity is not None:
            data["entity_id"] = str(entity.id)
        if name is not None:
            data["name"] = name
        return self.client.post(
            f"/api/film/projects/{project.id}/assets/", data=data
        )

    def _uploaded_asset(self, project, **kwargs):
        resp = self._upload(project, **kwargs)
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.json()["asset"]

    def _enable_public_media_origin(self, origin="https://media.emog.test"):
        """Configure a public media origin and stub DNS resolution.

        The public URL guard resolves the origin hostname; stubbing the
        resolver keeps the test hermetic (no real DNS/network call).  The
        origin is a public hostname on purpose: ``testserver``/loopback must
        never be treated as publicly safe.
        """
        override = override_settings(FRONTEND_URL=origin)
        override.enable()
        self.addCleanup(override.disable)
        patcher = mock.patch(
            "agent_app.scene_generation._resolve_host_addresses",
            return_value=["93.184.216.34"],
            create=True,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _enable_meshy_provider(self):
        provider_settings = override_settings(
            SCENE_GENERATION={"providers": {"meshy": {"api_key": "test-key"}}}
        )
        provider_settings.enable()
        self.addCleanup(provider_settings.disable)

    @staticmethod
    def _fake_meshy(job, conf):
        """Stand-in for the external Meshy provider hook (no network)."""
        from django.core.files.base import ContentFile

        from agent_app.models import SceneAsset as _SceneAsset

        asset = _SceneAsset.objects.create(
            user=job.user,
            scene=job.scene,
            name="converted.glb",
            file_type="gltf",
            metadata={"provider": "meshy", "mock": True},
        )
        asset.file.save("converted.glb", ContentFile(b"mock-glb"), save=True)
        job.output_asset = asset
        job.status = "completed"
        job.progress = 100
        job.result = {
            **(job.result or {}),
            "provider": "meshy",
            "asset_id": str(asset.id),
        }

    # -- upload ----------------------------------------------------------
    def test_upload_2d_asset_creates_scene_and_world_asset(self):
        self._auth()
        project = self._project()

        resp = self._upload(project, kind="2d_image")

        self.assertEqual(resp.status_code, 201, resp.content)
        body = resp.json()
        self.assertTrue(body["ok"])
        asset = body["asset"]
        self.assertEqual(asset["kind"], "2d_image")
        self.assertEqual(asset["source"], "upload")
        self.assertEqual(asset["status"], "pending")
        self.assertEqual(asset["analysis"], {})
        self.assertEqual(asset["derived_from"], [])
        self.assertIsNone(asset["transform_job_id"])
        self.assertEqual(asset["project_id"], str(project.id))
        self.assertIsNone(asset["world_entity_id"])

        world_asset = WorldAsset.objects.get(id=asset["id"])
        self.assertIsNotNone(world_asset.scene_asset_id)
        scene_asset = SceneAsset.objects.get(id=world_asset.scene_asset_id)
        self.assertEqual(scene_asset.user_id, self.user.id)
        self.assertEqual(scene_asset.file_type, "image")
        self.assertTrue(scene_asset.file.name)

        library = Scene.objects.get(id=scene_asset.scene_id)
        self.assertEqual(library.user_id, self.user.id)
        self.assertTrue((library.meta or {}).get("internal"))
        self.assertGreater(scene_asset.file.size, 0)
        self.assertTrue(Path(scene_asset.file.path).exists())

    def test_upload_3d_model_asset_creates_3d_model_world_asset(self):
        self._auth()
        project = self._project()

        resp = self.client.post(
            f"/api/film/projects/{project.id}/assets/",
            data={
                "file": SimpleUploadedFile(
                    "model.glb",
                    self._valid_glb_bytes(),
                    content_type="model/gltf-binary",
                ),
                "kind": "3d_model",
            },
        )

        self.assertEqual(resp.status_code, 201, resp.content)
        asset = resp.json()["asset"]
        self.assertEqual(asset["kind"], "3d_model")
        self.assertEqual(asset["source"], "upload")
        self.assertEqual(asset["status"], "pending")
        scene_asset = SceneAsset.objects.get(id=asset["scene_asset_id"])
        self.assertEqual(scene_asset.file_type, "gltf")
        self.assertEqual(scene_asset.user_id, self.user.id)
        self.assertGreater(scene_asset.file.size, 0)

    def test_upload_reuses_single_owned_library_scene(self):
        self._auth()
        project = self._project()

        first = self._uploaded_asset(project)
        second = self._uploaded_asset(project, filename="second.png")

        self.assertEqual(Scene.objects.filter(user=self.user).count(), 1)
        self.assertEqual(
            WorldAsset.objects.get(id=first["id"]).scene_asset.scene_id,
            WorldAsset.objects.get(id=second["id"]).scene_asset.scene_id,
        )

    def test_upload_rejects_invalid_files_without_mutation(self):
        self._auth()
        project = self._project()

        cases = (
            ("bad.png", b"not a png", "image/png", "invalid_file_content"),
            (
                "mismatch.png",
                self._jpeg_bytes(),
                "image/png",
                "invalid_file_content",
            ),
            ("evil.py", b"print(1)", "text/x-python", "unsupported_file_type"),
            ("bad.glb", b"not glb", "model/gltf-binary", "invalid_file_content"),
            (
                "buffer.bin",
                b"\x00" * 32,
                "application/octet-stream",
                "unsupported_file_type",
            ),
        )
        for filename, content, content_type, error_code in cases:
            with self.subTest(filename=filename):
                resp = self.client.post(
                    f"/api/film/projects/{project.id}/assets/",
                    data={
                        "file": SimpleUploadedFile(
                            filename, content, content_type=content_type
                        )
                    },
                )
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json().get("ok"))
                self.assertEqual(resp.json().get("code"), error_code)

        self.assertEqual(SceneAsset.objects.count(), 0)
        self.assertEqual(WorldAsset.objects.count(), 0)
        self.assertEqual(Scene.objects.count(), 0)
        self.assertEqual(SceneGenerationJob.objects.count(), 0)

    def test_upload_rejects_kind_mismatch_without_mutation(self):
        self._auth()
        project = self._project()

        resp = self._upload(project, kind="3d_model")

        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(SceneAsset.objects.count(), 0)
        self.assertEqual(WorldAsset.objects.count(), 0)

    def test_upload_binds_entity_from_same_project(self):
        self._auth()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )

        resp = self._upload(project, kind="2d_image", entity=entity)

        self.assertEqual(resp.status_code, 201, resp.content)
        asset = resp.json()["asset"]
        self.assertEqual(asset["world_entity_id"], str(entity.id))
        stored = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(stored.world_entity_id, entity.id)

    def test_upload_rejects_foreign_and_cross_project_entities(self):
        self._auth()
        project = self._project()
        foreign_project = self._project(user=self.other, title="Foreign")
        cross_project = self._project(title="Other")

        foreign_entity = WorldEntity.objects.create(
            project=foreign_project, canonical_name="Foreign", kind="character"
        )
        cross_project_entity = WorldEntity.objects.create(
            project=cross_project, canonical_name="Cross", kind="prop"
        )

        for entity in (foreign_entity, cross_project_entity):
            with self.subTest(entity=str(entity.id)):
                resp = self._upload(project, entity=entity)
                self.assertEqual(resp.status_code, 404, resp.content)

        self.assertEqual(SceneAsset.objects.count(), 0)
        self.assertEqual(WorldAsset.objects.count(), 0)

    def test_upload_requires_auth_and_owner(self):
        project = self._project()
        foreign_project = self._project(user=self.other, title="Foreign")

        unauth = self.client.post(
            f"/api/film/projects/{project.id}/assets/",
            data={"file": SimpleUploadedFile("ref.png", self._png_bytes(),
                                            content_type="image/png")},
        )
        self.assertEqual(unauth.status_code, 401)

        self._auth()
        resp = self.client.post(
            f"/api/film/projects/{foreign_project.id}/assets/",
            data={"file": SimpleUploadedFile("ref.png", self._png_bytes(),
                                            content_type="image/png")},
        )
        missing_id = "00000000-0000-0000-0000-000000000000"
        missing = self.client.post(
            f"/api/film/projects/{missing_id}/assets/",
            data={"file": SimpleUploadedFile("ref.png", self._png_bytes(),
                                            content_type="image/png")},
        )
        self.assertEqual(resp.status_code, 404, resp.content)
        self.assertEqual(missing.status_code, 404, missing.content)
        self.assertEqual(resp.content, missing.content)
        self.assertEqual(SceneAsset.objects.count(), 0)

    # -- analyze ---------------------------------------------------------
    def test_analyze_stores_structured_metadata(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project, kind="2d_image")

        resp = self._post(
            f"/api/film/assets/{asset['id']}/analyze/",
            {
                "analysis": {
                    "description": "kirmizi telefon referansi",
                    "tags": ["prop", "phone"],
                    "confidence": 0.8,
                }
            },
        )

        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["asset"]["status"], "ready")
        analysis = body["asset"]["analysis"]
        self.assertEqual(analysis["description"], "kirmizi telefon referansi")
        self.assertEqual(analysis["tags"], ["prop", "phone"])
        self.assertAlmostEqual(analysis["confidence"], 0.8)
        self.assertEqual(analysis["detected_kind"], "2d_image")

        stored = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(stored.status, "ready")
        self.assertEqual(stored.analysis["tags"], ["prop", "phone"])

    def test_analyze_without_payload_stores_local_analysis(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)

        resp = self._post(f"/api/film/assets/{asset['id']}/analyze/", {})

        self.assertEqual(resp.status_code, 200, resp.content)
        analysis = resp.json()["asset"]["analysis"]
        self.assertEqual(analysis["detected_kind"], "2d_image")
        self.assertEqual(analysis["file_type"], "image")
        self.assertEqual(WorldAsset.objects.get(id=asset["id"]).status, "ready")

    def test_analyze_rejects_malformed_payloads_without_mutation(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)
        baseline = self._post(
            f"/api/film/assets/{asset['id']}/analyze/",
            {"analysis": {"description": "baseline"}},
        )
        self.assertEqual(baseline.status_code, 200, baseline.content)

        malformed = (
            {"analysis": "not-an-object"},
            {"analysis": {"tags": "prop"}},
            {"analysis": {"tags": [1, 2]}},
            {"analysis": {"confidence": "high"}},
            {"analysis": {"confidence": 5}},
            {"analysis": {"description": 5}},
            {"analysis": {"detected_kind": "not-a-kind"}},
            {"analysis": {"dimensions": {"width": "wide"}}},
            {"analysis": {"suggestions": []}},
        )
        for payload in malformed:
            with self.subTest(payload=payload):
                resp = self._post(
                    f"/api/film/assets/{asset['id']}/analyze/", payload
                )
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json().get("ok"))

        broken = self.client.post(
            f"/api/film/assets/{asset['id']}/analyze/",
            data="{not-json",
            content_type="application/json",
        )
        self.assertEqual(broken.status_code, 400, broken.content)

        stored = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(stored.analysis["description"], "baseline")
        self.assertEqual(stored.status, "ready")
        self.assertFalse(
            WorldEntityStateRevision.objects.filter(
                world_entity__project=project
            ).exists()
        )

    def test_analyze_rejects_out_of_range_confidence_without_mutation(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)

        for payload in (
            {"analysis": {"confidence": 10 ** 400}},
            {"analysis": {"confidence": 1.5}},
            {"analysis": {"confidence": -0.1}},
            {"analysis": {"confidence": "0.5"}},
            {"analysis": {"confidence": True}},
        ):
            with self.subTest(payload=payload):
                resp = self._post(
                    f"/api/film/assets/{asset['id']}/analyze/", payload
                )
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json().get("ok"))

        self.assertEqual(WorldAsset.objects.get(id=asset["id"]).analysis, {})

    def test_analyze_requires_auth_and_owner(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)

        self.client.cookies["emog_at"] = tokens.create_access_token(self.other)
        resp = self._post(f"/api/film/assets/{asset['id']}/analyze/", {})
        missing_id = "00000000-0000-0000-0000-000000000000"
        missing = self._post(f"/api/film/assets/{missing_id}/analyze/", {})
        self.assertEqual(resp.status_code, 404, resp.content)
        self.assertEqual(missing.status_code, 404, missing.content)
        self.assertEqual(resp.content, missing.content)

        self.client.cookies.pop("emog_at")
        unauth = self._post(f"/api/film/assets/{asset['id']}/analyze/", {})
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(WorldAsset.objects.get(id=asset["id"]).analysis, {})

    # -- convert ---------------------------------------------------------
    def test_convert_without_provider_returns_failed_not_configured_job(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project,
            canonical_name="Arda",
            kind="character",
            identity_lock=["face"],
            state={"identity": {"face": "original"}},
        )
        asset = self._uploaded_asset(project, entity=entity)
        entity.state = {
            "identity": {"face": "original"},
            "model": {
                "primary_asset_id": str(asset["id"]),
                "representation": "2d",
                "source_assets": [str(asset["id"])],
            },
        }
        entity.save(update_fields=["state", "updated_at"])
        entity_state_before = copy.deepcopy(entity.state)
        entity_state_json_before = json.dumps(
            entity.state, sort_keys=True, separators=(",", ":")
        )
        asset_ids_before = set(WorldAsset.objects.values_list("id", flat=True))
        revisions_before = list(
            entity.revisions.order_by("id").values(
                "id", "source", "patch", "snapshot"
            )
        )

        resp = self._post(
            f"/api/film/assets/{asset['id']}/convert/", {"target": "3d_model"}
        )

        self.assertEqual(resp.status_code, 202, resp.content)
        job = resp.json()["job"]
        self.assertEqual(job["status"], "failed")
        self.assertTrue(job["error"])
        self.assertIn("not configured", job["error"].lower())
        self.assertTrue(job["result"].get("not_configured"))
        self.assertIsNone(job["output_asset_id"])

        # No fake 3D output and no derived asset.
        self.assertEqual(WorldAsset.objects.count(), 1)
        self.assertEqual(
            set(WorldAsset.objects.values_list("id", flat=True)),
            asset_ids_before,
        )
        self.assertFalse(
            WorldAsset.objects.exclude(id=asset["id"]).exists()
        )
        self.assertFalse(SceneAsset.objects.filter(file_type="gltf").exists())
        source = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(source.status, "failed")
        self.assertEqual(str(source.transform_job_id), job["id"])
        self.assertIn("conversion", source.analysis)
        self.assertTrue(source.analysis["conversion"].get("not_configured"))

        entity.refresh_from_db()
        self.assertEqual(entity.state, entity_state_before)
        self.assertEqual(
            json.dumps(entity.state, sort_keys=True, separators=(",", ":")),
            entity_state_json_before,
        )
        self.assertEqual(
            entity.state["model"]["primary_asset_id"], str(asset["id"])
        )
        self.assertEqual(
            list(
                entity.revisions.order_by("id").values(
                    "id", "source", "patch", "snapshot"
                )
            ),
            revisions_before,
        )

    def test_convert_with_unconfigured_provider_fails_explicitly(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        asset = self._uploaded_asset(project)

        resp = self._post(
            f"/api/film/assets/{asset['id']}/convert/",
            {"target": "3d_model", "provider": "meshy"},
        )

        self.assertEqual(resp.status_code, 202, resp.content)
        job = resp.json()["job"]
        self.assertEqual(job["status"], "failed")
        self.assertTrue(job["result"].get("not_configured"))
        self.assertIn("not configured", job["error"].lower())
        self.assertIsNone(job["output_asset_id"])
        self.assertEqual(WorldAsset.objects.count(), 1)

    def test_convert_completed_creates_derived_asset_and_updates_entity(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project,
            canonical_name="Arda",
            kind="character",
            identity_lock=["face"],
            state={"identity": {"face": "original"}},
        )
        asset = self._uploaded_asset(project, entity=entity)

        self._enable_meshy_provider()
        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ):
            resp = self._post(
                f"/api/film/assets/{asset['id']}/convert/",
                {
                    "target": "3d_model",
                    "provider": "meshy",
                    "mode": "image_to_3d",
                    "background": False,
                },
            )

        self.assertEqual(resp.status_code, 202, resp.content)
        job = resp.json()["job"]
        self.assertEqual(job["status"], "completed")
        self.assertTrue(job["output_asset_id"])

        derived = WorldAsset.objects.exclude(id=asset["id"]).get()
        self.assertEqual(derived.kind, "3d_model")
        self.assertEqual(derived.source, "generated")
        self.assertEqual(derived.status, "ready")
        self.assertEqual(derived.project_id, project.id)
        self.assertEqual(derived.world_entity_id, entity.id)
        self.assertEqual(str(derived.scene_asset_id), job["output_asset_id"])
        self.assertEqual(len(derived.derived_from), 1)
        self.assertEqual(derived.derived_from[0]["asset_id"], asset["id"])
        self.assertEqual(derived.derived_from[0]["kind"], "2d_image")

        source = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(source.status, "ready")
        self.assertEqual(str(source.transform_job_id), job["id"])
        self.assertEqual(
            source.analysis["conversion"]["derived_asset_id"], str(derived.id)
        )

        entity.refresh_from_db()
        self.assertEqual(
            entity.state["model"]["primary_asset_id"], str(derived.id)
        )
        self.assertEqual(entity.state["identity"]["face"], "original")
        revisions = list(entity.revisions.all())
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].source, "asset_convert")

    def test_convert_rejects_invalid_payloads_without_creating_job(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)

        for payload in (
            {"target": "texture"},
            {"target": "3d_model", "provider": "bogus"},
            {"target": "3d_model", "provider": "procedural"},
            {"target": "3d_model", "mode": "text_to_3d"},
            {"target": 5},
        ):
            with self.subTest(payload=payload):
                resp = self._post(
                    f"/api/film/assets/{asset['id']}/convert/", payload
                )
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json().get("ok"))

        self.assertEqual(SceneGenerationJob.objects.count(), 0)
        self.assertEqual(WorldAsset.objects.count(), 1)
        self.assertEqual(
            WorldAsset.objects.get(id=asset["id"]).status, "pending"
        )

    def test_convert_job_can_be_deferred_and_run_from_studio_endpoint(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        asset = self._uploaded_asset(project, entity=entity)

        self._enable_meshy_provider()

        queued = self._post(
            f"/api/film/assets/{asset['id']}/convert/",
            {
                "target": "3d_model",
                "provider": "meshy",
                "mode": "image_to_3d",
                "run": False,
            },
        )
        self.assertEqual(queued.status_code, 202, queued.content)
        job_id = queued.json()["job"]["id"]
        self.assertEqual(queued.json()["job"]["status"], "pending")
        self.assertEqual(
            WorldAsset.objects.get(id=asset["id"]).status, "converting"
        )

        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ) as provider:
            run = self._post(f"/api/3d-jobs/{job_id}/run/", {})
        self.assertEqual(run.status_code, 200, run.content)
        self.assertEqual(run.json()["job"]["status"], "completed")
        self.assertEqual(provider.call_count, 1)

        derived = WorldAsset.objects.exclude(id=asset["id"]).get()
        self.assertEqual(derived.kind, "3d_model")
        self.assertEqual(derived.derived_from[0]["asset_id"], asset["id"])
        entity.refresh_from_db()
        self.assertEqual(
            entity.state["model"]["primary_asset_id"], str(derived.id)
        )
        self.assertEqual(entity.revisions.count(), 1)
        self.assertEqual(entity.revisions.first().source, "asset_convert")

        provider_outputs = SceneAsset.objects.filter(file_type="gltf").count()
        self.assertEqual(provider_outputs, 1)

        # Re-running the same completed job must not call the provider again
        # and must not duplicate the provider output, the derived asset or
        # the entity revision.
        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ) as provider:
            again = self._post(f"/api/3d-jobs/{job_id}/run/", {})
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(provider.call_count, 0)
        self.assertEqual(WorldAsset.objects.count(), 2)
        self.assertEqual(SceneAsset.objects.filter(file_type="gltf").count(), 1)
        self.assertEqual(entity.revisions.count(), 1)
        self.assertEqual(
            str(again.json()["job"]["output_asset_id"]),
            str(derived.scene_asset_id),
        )

    def test_convert_ignores_client_supplied_input_path(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        asset = self._uploaded_asset(project)

        resp = self._post(
            f"/api/film/assets/{asset['id']}/convert/",
            {
                "target": "3d_model",
                "input_path": "http://127.0.0.1/secret.png",
            },
        )

        self.assertEqual(resp.status_code, 202, resp.content)
        job = resp.json()["job"]
        self.assertNotIn("127.0.0.1", job["input_path"])
        self.assertNotIn("secret.png", job["input_path"])
        self.assertTrue(
            job["input_path"].startswith("https://media.emog.test/media/")
        )

    def test_convert_uses_configured_public_origin_not_request_host(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        asset = self._uploaded_asset(project)

        # The deployment accepts arbitrary hosts (ALLOWED_HOSTS == '*'), so
        # the request Host must never leak into the provider-facing URL.
        self.client.defaults["HTTP_HOST"] = "attacker.example.test"

        resp = self._post(
            f"/api/film/assets/{asset['id']}/convert/", {"target": "3d_model"}
        )

        self.assertEqual(resp.status_code, 202, resp.content)
        input_path = resp.json()["job"]["input_path"]
        self.assertNotIn("attacker.example.test", input_path)
        self.assertNotIn("testserver", input_path)
        self.assertTrue(
            input_path.startswith("https://media.emog.test/media/")
        )

    def test_convert_rejects_non_public_media_origin(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)

        # A loopback/private origin is not publicly reachable and must never
        # be forwarded to a provider.
        private = override_settings(FRONTEND_URL="http://127.0.0.1:8002")
        private.enable()
        self.addCleanup(private.disable)

        resp = self._post(
            f"/api/film/assets/{asset['id']}/convert/", {"target": "3d_model"}
        )

        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(resp.json()["code"], "invalid_input_path")
        self.assertEqual(SceneGenerationJob.objects.count(), 0)
        self.assertEqual(
            WorldAsset.objects.get(id=asset["id"]).status, "pending"
        )

    def test_convert_requires_readable_2d_source(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()

        # A 3D model asset is not a valid 2D->3D source.
        model_asset = self._uploaded_asset(
            project, filename="model.glb", content=self._valid_glb_bytes()
        )
        resp = self._post(
            f"/api/film/assets/{model_asset['id']}/convert/",
            {"target": "3d_model"},
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(resp.json()["code"], "unsupported_source_kind")

        # An asset without a stored file has no readable source either.
        orphan = WorldAsset.objects.create(
            project=project, kind="2d_image", name="orphan.png"
        )
        resp = self._post(
            f"/api/film/assets/{orphan.id}/convert/", {"target": "3d_model"}
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(resp.json()["code"], "missing_asset_source")

        self.assertEqual(SceneGenerationJob.objects.count(), 0)

    def test_convert_rejects_malformed_execution_flags(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        asset = self._uploaded_asset(project)

        for payload in (
            {"target": "3d_model", "run": "maybe"},
            {"target": "3d_model", "background": "sometimes"},
            {"target": "3d_model", "run": 2},
            {"target": "3d_model", "background": []},
            {"target": "3d_model", "run": {"value": True}},
        ):
            with self.subTest(payload=payload):
                resp = self._post(
                    f"/api/film/assets/{asset['id']}/convert/", payload
                )
                self.assertEqual(resp.status_code, 400, resp.content)
                self.assertFalse(resp.json().get("ok"))

        self.assertEqual(SceneGenerationJob.objects.count(), 0)
        self.assertEqual(
            WorldAsset.objects.get(id=asset["id"]).status, "pending"
        )

    def test_convert_requires_auth_and_owner(self):
        self._auth()
        project = self._project()
        asset = self._uploaded_asset(project)

        self.client.cookies["emog_at"] = tokens.create_access_token(self.other)
        resp = self._post(
            f"/api/film/assets/{asset['id']}/convert/", {"target": "3d_model"}
        )
        missing_id = "00000000-0000-0000-0000-000000000000"
        missing = self._post(
            f"/api/film/assets/{missing_id}/convert/", {"target": "3d_model"}
        )
        self.assertEqual(resp.status_code, 404, resp.content)
        self.assertEqual(missing.status_code, 404, missing.content)
        self.assertEqual(resp.content, missing.content)

        self.client.cookies.pop("emog_at")
        unauth = self._post(
            f"/api/film/assets/{asset['id']}/convert/", {"target": "3d_model"}
        )
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(SceneGenerationJob.objects.count(), 0)

    # -- conversion lineage / idempotency --------------------------------
    def test_sync_is_idempotent_for_the_same_conversion_job(self):
        from agent_app import scene_generation

        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        asset = self._uploaded_asset(project, entity=entity)
        self._enable_meshy_provider()

        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ) as provider:
            resp = self._post(
                f"/api/film/assets/{asset['id']}/convert/",
                {
                    "target": "3d_model",
                    "provider": "meshy",
                    "mode": "image_to_3d",
                    "background": False,
                },
            )
        self.assertEqual(resp.status_code, 202, resp.content)
        job_id = resp.json()["job"]["id"]
        self.assertEqual(provider.call_count, 1)

        # Applying the same job again must be a no-op.
        for _ in range(3):
            scene_generation.sync_asset_conversion_state(job_id)

        self.assertEqual(provider.call_count, 1)
        self.assertEqual(WorldAsset.objects.count(), 2)
        self.assertEqual(SceneAsset.objects.filter(file_type="gltf").count(), 1)
        entity.refresh_from_db()
        self.assertEqual(entity.revisions.count(), 1)

    def test_second_distinct_conversion_creates_new_derived_asset(self):
        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        asset = self._uploaded_asset(project, entity=entity)
        self._enable_meshy_provider()

        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ):
            first = self._post(
                f"/api/film/assets/{asset['id']}/convert/",
                {
                    "target": "3d_model",
                    "provider": "meshy",
                    "mode": "image_to_3d",
                    "background": False,
                },
            )
        self.assertEqual(first.status_code, 202, first.content)
        first_job = first.json()["job"]["id"]
        first_derived = WorldAsset.objects.exclude(id=asset["id"]).get()

        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ):
            second = self._post(
                f"/api/film/assets/{asset['id']}/convert/",
                {
                    "target": "3d_model",
                    "provider": "meshy",
                    "mode": "image_to_3d",
                    "background": False,
                },
            )
        self.assertEqual(second.status_code, 202, second.content)
        second_job = second.json()["job"]["id"]
        self.assertNotEqual(first_job, second_job)

        derived_assets = list(WorldAsset.objects.exclude(id=asset["id"]))
        self.assertEqual(len(derived_assets), 2)
        second_derived = [
            asset_row
            for asset_row in derived_assets
            if asset_row.id != first_derived.id
        ][0]

        # The new conversion owns the lineage of the source now.
        source = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(source.status, "ready")
        self.assertEqual(
            source.analysis["conversion"]["derived_asset_id"],
            str(second_derived.id),
        )
        self.assertEqual(source.analysis["conversion"]["job_id"], second_job)
        records = source.analysis["conversions"]
        self.assertEqual(len(records), 2)
        self.assertEqual(
            {record["job_id"] for record in records}, {first_job, second_job}
        )

        # The derived asset of the *first* job keeps its own lineage.
        first_derived.refresh_from_db()
        self.assertEqual(first_derived.derived_from[0]["job_id"], first_job)
        self.assertEqual(second_derived.derived_from[0]["job_id"], second_job)
        self.assertEqual(
            second_derived.derived_from[0]["asset_id"], asset["id"]
        )

        entity.refresh_from_db()
        self.assertEqual(
            entity.state["model"]["primary_asset_id"], str(second_derived.id)
        )
        self.assertEqual(entity.revisions.count(), 2)

    def test_concurrent_sync_creates_single_derived_asset(self):
        import threading

        from django.db import close_old_connections

        from agent_app import scene_generation

        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        asset = self._uploaded_asset(project, entity=entity)
        self._enable_meshy_provider()

        queued = self._post(
            f"/api/film/assets/{asset['id']}/convert/",
            {
                "target": "3d_model",
                "provider": "meshy",
                "mode": "image_to_3d",
                "run": False,
            },
        )
        self.assertEqual(queued.status_code, 202, queued.content)
        job_id = queued.json()["job"]["id"]

        # The provider produced its output, but the world state was not
        # applied yet: two concurrent syncs must still apply it once.
        from django.core.files.base import ContentFile

        job = SceneGenerationJob.objects.get(id=job_id)
        output = SceneAsset.objects.create(
            user=self.user,
            scene=job.scene,
            name="converted.glb",
            file_type="gltf",
        )
        output.file.save("converted.glb", ContentFile(b"mock-glb"), save=True)
        job.output_asset = output
        job.status = "completed"
        job.progress = 100
        job.save()

        barrier = threading.Barrier(2)
        errors = []

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=20)
                scene_generation.sync_asset_conversion_state(job_id)
            except Exception as exc:  # pragma: no cover - diagnostic only
                errors.append(exc)
            finally:
                close_old_connections()

        # Force both syncs to reach the derived-asset creation at the same
        # time, so the race is deterministic instead of timing dependent.
        # Only the first round waits: a retry (after a transient database
        # lock) must not block on the already released barrier again.
        create_barrier = threading.Barrier(2)
        original_create = WorldAsset.objects.create
        create_state = {"calls": 0}
        create_state_lock = threading.Lock()

        def _blocking_create(*args, **kwargs):
            with create_state_lock:
                create_state["calls"] += 1
                first_round = create_state["calls"] <= 2
            if first_round:
                try:
                    create_barrier.wait(timeout=5)
                except Exception:
                    pass
            return original_create(*args, **kwargs)

        with mock.patch.object(
            WorldAsset.objects, "create", side_effect=_blocking_create
        ):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)

        self.assertFalse([t for t in threads if t.is_alive()])
        self.assertEqual(errors, [])
        self.assertEqual(
            WorldAsset.objects.exclude(id=asset["id"]).count(), 1
        )
        entity.refresh_from_db()
        self.assertEqual(entity.revisions.count(), 1)
        self.assertEqual(
            entity.revisions.first().source, "asset_convert"
        )

    def test_concurrent_run_of_same_conversion_job_calls_provider_once(self):
        import threading
        import time

        from django.db import close_old_connections

        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        asset = self._uploaded_asset(project, entity=entity)
        self._enable_meshy_provider()

        queued = self._post(
            f"/api/film/assets/{asset['id']}/convert/",
            {
                "target": "3d_model",
                "provider": "meshy",
                "mode": "image_to_3d",
                "run": False,
            },
        )
        self.assertEqual(queued.status_code, 202, queued.content)
        job_id = queued.json()["job"]["id"]

        entered = threading.Event()
        calls = []

        def _slow_meshy(job, conf):
            calls.append(str(job.id))
            entered.set()
            time.sleep(0.3)
            return self._fake_meshy(job, conf)

        def worker():
            close_old_connections()
            try:
                self._post(f"/api/3d-jobs/{job_id}/run/", {})
            finally:
                close_old_connections()

        with mock.patch(
            "agent_app.scene_generation._run_meshy", side_effect=_slow_meshy
        ):
            first = threading.Thread(target=worker)
            first.start()
            self.assertTrue(entered.wait(timeout=20))
            second = threading.Thread(target=worker)
            second.start()
            first.join(timeout=60)
            second.join(timeout=60)

        self.assertFalse([t for t in (first, second) if t.is_alive()])
        # The provider is only called once, so only one provider output and
        # one derived asset can exist.
        self.assertEqual(len(calls), 1)
        self.assertEqual(SceneAsset.objects.filter(file_type="gltf").count(), 1)
        self.assertEqual(
            WorldAsset.objects.exclude(id=asset["id"]).count(), 1
        )
        entity.refresh_from_db()
        self.assertEqual(entity.revisions.count(), 1)

    def test_entity_patch_failure_marks_conversion_failed(self):
        from agent_app import scene_generation

        self._auth()
        self._enable_public_media_origin()
        project = self._project()
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        asset = self._uploaded_asset(project, entity=entity)
        self._enable_meshy_provider()

        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ) as provider:
            with mock.patch(
                "agent_app.film_world.apply_world_entity_patch",
                side_effect=RuntimeError("entity patch exploded"),
            ):
                resp = self._post(
                    f"/api/film/assets/{asset['id']}/convert/",
                    {
                        "target": "3d_model",
                        "provider": "meshy",
                        "mode": "image_to_3d",
                        "background": False,
                    },
                )

        self.assertEqual(resp.status_code, 202, resp.content)
        job = resp.json()["job"]
        # The conversion must not be reported as a success.
        self.assertNotEqual(job["status"], "completed")
        self.assertTrue(job["error"])
        self.assertEqual(job["result"]["world_sync"]["status"], "failed")

        # Nothing was applied: no derived asset, no revision, no state change.
        self.assertEqual(WorldAsset.objects.count(), 1)
        entity.refresh_from_db()
        self.assertNotIn("model", entity.state)
        self.assertFalse(entity.revisions.exists())

        source = WorldAsset.objects.get(id=asset["id"])
        self.assertEqual(source.status, "failed")
        self.assertTrue(source.analysis["conversion"]["error"])

        # The provider output exists, so a retry can reuse it.
        output_asset_id = job["output_asset_id"]
        self.assertTrue(output_asset_id)
        self.assertEqual(provider.call_count, 1)

        # -- retry through the real Studio run endpoint -------------------
        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ) as provider:
            retry = self._post(f"/api/3d-jobs/{job['id']}/run/", {})

        self.assertEqual(retry.status_code, 200, retry.content)
        # The provider is not called again ...
        self.assertEqual(provider.call_count, 0)
        retried = retry.json()["job"]
        # ... the existing provider output is reused ...
        self.assertEqual(retried["output_asset_id"], output_asset_id)
        self.assertEqual(
            SceneAsset.objects.filter(file_type="gltf").count(), 1
        )
        # ... and the world state is applied successfully.
        self.assertEqual(retried["status"], "completed")
        self.assertEqual(retried["result"]["world_sync"]["status"], "applied")
        self.assertFalse(retried["error"])

        derived = WorldAsset.objects.exclude(id=asset["id"]).get()
        self.assertEqual(derived.kind, "3d_model")
        self.assertEqual(derived.source, "generated")
        self.assertEqual(derived.status, "ready")
        self.assertEqual(str(derived.scene_asset_id), output_asset_id)
        self.assertEqual(len(derived.derived_from), 1)
        self.assertEqual(derived.derived_from[0]["asset_id"], asset["id"])
        self.assertEqual(derived.derived_from[0]["job_id"], job["id"])

        entity.refresh_from_db()
        self.assertEqual(
            entity.state["model"]["primary_asset_id"], str(derived.id)
        )
        revisions = list(entity.revisions.all())
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].source, "asset_convert")

        source.refresh_from_db()
        self.assertEqual(source.status, "ready")
        self.assertEqual(
            source.analysis["conversion"]["derived_asset_id"], str(derived.id)
        )

        # -- a further idempotent retry/sync creates no duplicates ---------
        with mock.patch(
            "agent_app.scene_generation._run_meshy",
            side_effect=self._fake_meshy,
        ) as provider:
            again = self._post(f"/api/3d-jobs/{job['id']}/run/", {})
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(provider.call_count, 0)
        self.assertEqual(again.json()["job"]["status"], "completed")
        self.assertEqual(
            again.json()["job"]["result"]["world_sync"]["status"], "applied"
        )
        self.assertEqual(WorldAsset.objects.count(), 2)
        self.assertEqual(SceneAsset.objects.filter(file_type="gltf").count(), 1)
        entity.refresh_from_db()
        self.assertEqual(entity.revisions.count(), 1)

        # A direct sync of the same job is idempotent as well.
        scene_generation.sync_asset_conversion_state(job["id"])
        self.assertEqual(WorldAsset.objects.count(), 2)
        entity.refresh_from_db()
        self.assertEqual(entity.revisions.count(), 1)

    # -- upload atomicity ------------------------------------------------
    def test_upload_is_atomic_when_database_write_fails(self):
        self._auth()
        project = self._project()

        with mock.patch(
            "agent_app.models.WorldAsset.objects.create",
            side_effect=RuntimeError("database write exploded"),
        ):
            resp = self._upload(project)

        self.assertEqual(resp.status_code, 500, resp.content)
        self.assertFalse(resp.json().get("ok"))

        # No partial rows ...
        self.assertEqual(WorldAsset.objects.count(), 0)
        self.assertEqual(SceneAsset.objects.count(), 0)
        self.assertEqual(Scene.objects.count(), 0)
        self.assertEqual(SceneGenerationJob.objects.count(), 0)
        # ... and no leftover file.
        stored = [
            path
            for path in self.media_root.rglob("*")
            if path.is_file()
        ]
        self.assertEqual(stored, [])


class FilmAssetConversionGuardTests(TestCase):
    """The procedural provider must never fake an image->3D conversion."""

    def test_procedural_image_to_3d_job_fails_explicitly(self):
        from agent_app import scene_generation
        from agent_app.models import SceneGenerationJob as _Job

        user = User.objects.create(email="guard@example.com", username="guard")
        job = _Job.objects.create(
            user=user,
            provider="procedural",
            mode="image_to_3d",
            prompt="convert",
        )

        result = scene_generation.run_generation_job(str(job.id), background=False)

        result.refresh_from_db()
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.error)
        self.assertIsNone(result.output_asset_id)
        self.assertEqual(SceneAsset.objects.count(), 0)

    def test_conversion_job_cannot_write_into_another_users_world(self):
        from agent_app import scene_generation
        from agent_app.models import SceneGenerationJob as _Job

        owner = User.objects.create(email="owner@example.com", username="owner")
        attacker = User.objects.create(
            email="attacker@example.com", username="attacker"
        )
        project = FilmProject.objects.create(user=owner, title="Owned")
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        source = WorldAsset.objects.create(
            project=project,
            world_entity=entity,
            kind="2d_image",
            name="ref.png",
        )
        job = _Job.objects.create(
            user=attacker,
            provider="procedural",
            mode="image_to_3d",
            parameters={"world_asset_id": str(source.id)},
        )

        scene_generation.run_generation_job(str(job.id), background=False)

        source.refresh_from_db()
        entity.refresh_from_db()
        self.assertEqual(WorldAsset.objects.count(), 1)
        self.assertIsNone(source.transform_job_id)
        self.assertNotIn("model", entity.state)
        self.assertFalse(entity.revisions.exists())

    def test_meshy_image_to_3d_without_source_does_not_use_text_to_3d(self):
        """An image job without a source URL must fail, never text-to-3D."""
        from agent_app import scene_generation
        from agent_app.models import SceneGenerationJob as _Job

        provider_settings = override_settings(
            SCENE_GENERATION={"providers": {"meshy": {"api_key": "test-key"}}}
        )
        provider_settings.enable()
        self.addCleanup(provider_settings.disable)

        user = User.objects.create(email="meshy@example.com", username="meshy")
        job = _Job.objects.create(
            user=user,
            provider="meshy",
            mode="image_to_3d",
            prompt="convert",
            input_path="",
        )

        calls = []

        def _fake_http(method, url, **kwargs):
            calls.append((method, url))
            if method == "POST":
                return 200, {"result": "task-1"}, "{}"
            return 400, {"status": "FAILED"}, "{}"

        with mock.patch(
            "agent_app.scene_generation._http_json", side_effect=_fake_http
        ):
            result = scene_generation.run_generation_job(
                str(job.id), background=False
            )

        result.refresh_from_db()
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.error)
        self.assertIsNone(result.output_asset_id)
        # No provider call at all: neither image-to-3D nor text-to-3D.
        self.assertEqual(calls, [])

    def test_meshy_image_to_3d_rejects_private_source_url(self):
        from agent_app import scene_generation
        from agent_app.models import SceneGenerationJob as _Job

        provider_settings = override_settings(
            SCENE_GENERATION={"providers": {"meshy": {"api_key": "test-key"}}}
        )
        provider_settings.enable()
        self.addCleanup(provider_settings.disable)

        user = User.objects.create(email="ssrf@example.com", username="ssrf")
        job = _Job.objects.create(
            user=user,
            provider="meshy",
            mode="image_to_3d",
            prompt="convert",
            input_path="http://127.0.0.1:8002/media/secret.png",
        )

        calls = []

        def _fake_http(method, url, **kwargs):
            calls.append((method, url))
            if method == "POST":
                return 200, {"result": "task-1"}, "{}"
            return 400, {"status": "FAILED"}, "{}"

        with mock.patch(
            "agent_app.scene_generation._http_json", side_effect=_fake_http
        ):
            result = scene_generation.run_generation_job(
                str(job.id), background=False
            )

        result.refresh_from_db()
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.output_asset_id)
        self.assertEqual(calls, [])
