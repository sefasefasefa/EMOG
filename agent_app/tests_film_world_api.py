import copy

from django.test import TestCase

from agent_app.models import (
    FilmProject,
    FilmSequence,
    FilmShot,
    Scene,
    SceneBinding,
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
