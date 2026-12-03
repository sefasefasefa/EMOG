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
