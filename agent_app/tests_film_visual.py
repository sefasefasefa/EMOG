"""Film entity visual representation coverage."""

import json
import shutil
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, TestCase, override_settings

from agent_app import film_planner, film_visual, scene_views, tokens
from agent_app.media_validation import _validate_gltf_json_obj
from agent_app.models import (
    FilmProject,
    FilmSequence,
    FilmShot,
    Scene,
    SceneAsset,
    SceneBinding,
    SceneNode,
    User,
    WorldAsset,
    WorldEntity,
)


class _Entity:
    def __init__(self, kind="character", state=None, components=None, name="Arda"):
        self.kind = kind
        self.state = state or {}
        self.components = components or {}
        self.canonical_name = name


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
        self.assertEqual([round(v, 2) for v in skin], [0.86, 0.76, 0.68, 1.0])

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


@override_settings(FILM_LLM_ENABLED=False)
class FilmVisualDatabaseTests(TestCase):
    """These tests drive the describe endpoint with narrow deterministic
    messages, so the built-in LLM planner stays disabled and no test can
    reach a live provider."""

    def setUp(self):
        self.user = User.objects.create(
            email="film-visual@example.com", username="film-visual"
        )
        self.other = User.objects.create(
            email="film-visual-other@example.com", username="film-visual-other"
        )
        self.project = FilmProject.objects.create(user=self.user, title="Film")
        self.sequence = FilmSequence.objects.create(
            project=self.project, name="Sequence", order=1
        )
        self.scene = Scene.objects.create(user=self.user, name="Shot scene")
        self.shot = FilmShot.objects.create(
            project=self.project,
            sequence=self.sequence,
            scene=self.scene,
            order=1,
            title="Shot 1",
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.client.cookies["emog_at"] = tokens.create_access_token(self.user)
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.media_root, ignore_errors=True))
        media_override = override_settings(MEDIA_ROOT=self.media_root)
        media_override.enable()
        self.addCleanup(media_override.disable)

    def _describe(self, message="Karakter Arda kirmizi tişört giyiyor"):
        return self.client.post(
            f"/api/film/shots/{self.shot.id}/describe/",
            data=json.dumps({"message": message}),
            content_type="application/json",
        )

    def _node(self, name="Arda"):
        return SceneNode.objects.get(scene=self.scene, name=name)

    def _bind_library_asset(self):
        library = Scene.objects.create(
            user=self.user,
            name="Film library",
            meta={"purpose": "film_asset_library", "internal": True},
        )
        scene_asset = SceneAsset.objects.create(
            user=self.user,
            scene=library,
            name="library.gltf",
            file_type="gltf",
        )
        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Library object", kind="prop"
        )
        node = SceneNode.objects.create(
            scene=self.scene,
            name="Library object",
            asset=scene_asset,
        )
        world_asset = WorldAsset.objects.create(
            project=self.project,
            world_entity=entity,
            scene_asset=scene_asset,
            name="Library object",
            kind="3d_model",
            source="upload",
            status="ready",
        )
        SceneBinding.objects.create(
            scene=self.scene,
            node=node,
            world_entity=entity,
            world_asset=world_asset,
            binding_type="prop",
        )
        return scene_asset, node

    @override_settings(FILM_LLM_ENABLED=False)
    def test_describe_creates_a_placeholder_asset_and_binds_it_to_the_node(self):
        response = self._describe()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SceneNode.objects.filter(scene=self.scene, name="Arda").count(), 1)
        self.assertEqual(SceneAsset.objects.filter(scene=self.scene).count(), 1)
        scene_asset = SceneAsset.objects.get(scene=self.scene)
        self.assertEqual(scene_asset.file_type, "gltf")
        self.assertEqual(self._node().asset_id, scene_asset.id)
        with scene_asset.file.open("rb") as source:
            gltf = json.load(source)
        self.assertTrue(_validate_gltf_json_obj(gltf))
        self.assertIn("materials", gltf)
        self.assertTrue(
            any(
                (color := material["pbrMetallicRoughness"]["baseColorFactor"])[0] > color[1]
                and color[0] > color[2]
                for material in gltf["materials"]
            )
        )

    def test_placeholder_is_recorded_as_a_world_asset_with_lineage(self):
        response = self._describe()
        self.assertEqual(response.status_code, 200, response.content)
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Arda")
        scene_asset = SceneAsset.objects.get(scene=self.scene)

        assets = WorldAsset.objects.filter(world_entity=entity)
        self.assertEqual(assets.count(), 1)
        asset = assets.get()
        self.assertEqual(asset.kind, "3d_model")
        self.assertEqual(asset.source, "generated")
        self.assertEqual(asset.status, "ready")
        self.assertEqual(asset.world_entity_id, entity.id)
        self.assertEqual(asset.scene_asset_id, scene_asset.id)
        self.assertIs(asset.analysis["placeholder"], True)

    def test_placeholder_never_writes_the_canonical_primary_asset(self):
        response = self._describe()
        self.assertEqual(response.status_code, 200, response.content)

        entity = WorldEntity.objects.get(project=self.project, canonical_name="Arda")
        self.assertIsNone(entity.state.get("model", {}).get("primary_asset_id"))

    def test_reapplying_the_same_plan_does_not_create_a_second_asset(self):
        first = self._describe()
        second = self._describe()
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 200, second.content)
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Arda")

        self.assertEqual(SceneAsset.objects.filter(scene=self.scene).count(), 1)
        self.assertEqual(WorldAsset.objects.filter(world_entity=entity).count(), 1)

    def test_entity_with_a_real_primary_asset_gets_no_placeholder(self):
        entity = WorldEntity.objects.create(
            project=self.project, canonical_name="Arda", kind="character"
        )
        scene_asset = SceneAsset.objects.create(
            user=self.user,
            scene=self.scene,
            name="real.gltf",
            file_type="gltf",
        )
        world_asset = WorldAsset.objects.create(
            project=self.project,
            world_entity=entity,
            scene_asset=scene_asset,
            name="real.gltf",
            kind="3d_model",
            source="upload",
            status="ready",
        )
        entity.state = {"model": {"primary_asset_id": str(world_asset.id)}}
        entity.save(update_fields=["state", "updated_at"])

        response = self._describe()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(SceneAsset.objects.filter(scene=self.scene).count(), 1)
        self.assertEqual(self._node().asset_id, scene_asset.id)
        self.assertEqual(WorldAsset.objects.filter(world_entity=entity).count(), 1)

    def test_real_primary_asset_replaces_an_existing_placeholder(self):
        response = self._describe()
        self.assertEqual(response.status_code, 200, response.content)
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Arda")
        generated = WorldAsset.objects.get(world_entity=entity, source="generated")
        node = self._node()
        self.assertEqual(node.asset_id, generated.scene_asset_id)
        scene_asset = SceneAsset.objects.create(
            user=self.user,
            scene=self.scene,
            name="real.gltf",
            file_type="gltf",
        )
        world_asset = WorldAsset.objects.create(
            project=self.project,
            world_entity=entity,
            scene_asset=scene_asset,
            name="real.gltf",
            kind="3d_model",
            source="upload",
            status="ready",
        )
        entity.state["model"] = {"primary_asset_id": str(world_asset.id)}
        entity.save(update_fields=["state", "updated_at"])

        response = self._describe()

        self.assertEqual(response.status_code, 200, response.content)
        node.refresh_from_db()
        binding = SceneBinding.objects.get(scene=self.scene, world_entity=entity)
        self.assertEqual(node.asset_id, scene_asset.id)
        self.assertEqual(binding.world_asset_id, world_asset.id)
        self.assertEqual(
            WorldAsset.objects.filter(world_entity=entity, source="generated").count(),
            1,
        )

    def test_sound_entity_gets_no_representation(self):
        plan = {
            "entities": [{"name": "Ruzgar", "kind": "sound", "state_patch": {}}],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
        }
        film_planner.apply_plan(
            plan, project=self.project, shot=self.shot, user=self.user, source="prompt"
        )

        entity = WorldEntity.objects.get(project=self.project, kind="sound")
        binding = SceneBinding.objects.get(scene=self.scene, world_entity=entity)
        self.assertIsNone(binding.node.asset_id)
        self.assertEqual(SceneAsset.objects.filter(scene=self.scene).count(), 0)
        self.assertEqual(WorldAsset.objects.filter(world_entity=entity).count(), 0)

    def test_new_entities_are_placed_on_distinct_grid_slots(self):
        first = self._describe("Karakter Arda kirmizi tişört giyiyor")
        second = self._describe("Karakter Elif mavi gömlek giyiyor")
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 200, second.content)

        arda = self._node("Arda")
        elif_node = self._node("Elif")
        arda_position = arda.components["transform"]["position"]
        elif_position = elif_node.components["transform"]["position"]
        self.assertNotEqual(arda_position, elif_position)
        self.assertEqual(arda_position, [-2.4, 0.0, -1.2])
        self.assertEqual(elif_position, [-0.8, 0.0, -1.2])

    def test_a_manually_moved_node_keeps_its_position(self):
        response = self._describe()
        self.assertEqual(response.status_code, 200, response.content)
        node = self._node()
        node.components["transform"]["position"] = [5.0, 0.0, 5.0]
        node.save(update_fields=["components", "updated_at"])

        response = self._describe()

        self.assertEqual(response.status_code, 200, response.content)
        node.refresh_from_db()
        self.assertEqual(node.components["transform"]["position"], [5.0, 0.0, 5.0])
        self.assertEqual(SceneAsset.objects.filter(scene=self.scene).count(), 1)

    def test_explicit_canonical_position_wins_over_the_grid(self):
        entity = WorldEntity.objects.create(
            project=self.project,
            canonical_name="Arda",
            kind="character",
            state={"transform": {"position": [1.0, 0.0, 2.0]}},
        )
        plan = {
            "entities": [{"name": "Arda", "kind": "character", "state_patch": {}}],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
        }

        film_planner.apply_plan(
            plan, project=self.project, shot=self.shot, user=self.user, source="prompt"
        )

        binding = SceneBinding.objects.get(scene=self.scene, world_entity=entity)
        self.assertEqual(
            binding.node.components["transform"]["position"], [1.0, 0.0, 2.0]
        )

    def test_component_position_wins_over_the_grid_on_the_first_binding(self):
        entity = WorldEntity.objects.create(
            project=self.project,
            canonical_name="Arda",
            kind="character",
            components={"transform": {"position": [1.0, 0.0, 2.0]}},
            state={},
        )
        plan = {
            "entities": [{"name": "Arda", "kind": "character", "state_patch": {}}],
            "scene_updates": {},
            "timeline_actions": [],
            "notes": [],
        }

        film_planner.apply_plan(
            plan, project=self.project, shot=self.shot, user=self.user, source="prompt"
        )

        bindings = SceneBinding.objects.filter(scene=self.scene, world_entity=entity)
        self.assertEqual(bindings.count(), 1)
        self.assertEqual(
            bindings.get().node.components["transform"]["position"],
            [1.0, 0.0, 2.0],
        )

    def test_node_identity_carries_the_entity_kind(self):
        response = self._describe()
        self.assertEqual(response.status_code, 200, response.content)

        self.assertEqual(self._node().components["identity"]["kind"], "character")

    def test_canonical_transform_overrides_a_manual_node_position(self):
        response = self._describe()
        self.assertEqual(response.status_code, 200, response.content)
        node = self._node()
        node.components["transform"]["position"] = [5.0, 0.0, 5.0]
        node.save(update_fields=["components", "updated_at"])
        entity = WorldEntity.objects.get(project=self.project, canonical_name="Arda")
        entity.state["transform"] = {"position": [1.0, 0.0, 2.0]}
        entity.save(update_fields=["state", "updated_at"])

        response = self._describe()

        self.assertEqual(response.status_code, 200, response.content)
        node.refresh_from_db()
        self.assertEqual(node.components["transform"]["position"], [1.0, 0.0, 2.0])

    def test_scene_payload_delivers_the_asset_a_node_references(self):
        scene_asset, node = self._bind_library_asset()

        payload = scene_views._serialize_scene(self.scene, include_children=True)

        asset_ids = {asset["id"] for asset in payload["assets"]}
        self.assertIn(str(scene_asset.id), asset_ids)
        payload_node = next(node_data for node_data in payload["nodes"] if node_data["id"] == str(node.id))
        self.assertEqual(payload_node["asset_id"], str(scene_asset.id))

    def test_scene_payload_still_lists_the_scenes_own_assets(self):
        referenced, _node = self._bind_library_asset()
        own = SceneAsset.objects.create(
            user=self.user,
            scene=self.scene,
            name="own.gltf",
            file_type="gltf",
        )
        SceneNode.objects.create(scene=self.scene, name="Own asset node", asset=own)

        payload = scene_views._serialize_scene(self.scene, include_children=True)

        asset_ids = [asset["id"] for asset in payload["assets"]]
        self.assertEqual(set(asset_ids), {str(referenced.id), str(own.id)})
        self.assertEqual(len(asset_ids), len(set(asset_ids)))

    def test_scene_payload_never_leaks_a_foreign_users_asset(self):
        foreign_scene = Scene.objects.create(user=self.other, name="Foreign scene")
        node_foreign_asset = SceneAsset.objects.create(
            user=self.other,
            scene=foreign_scene,
            name="foreign-node.gltf",
            file_type="gltf",
        )
        scene_foreign_asset = SceneAsset.objects.create(
            user=self.other,
            scene=self.scene,
            name="foreign-scene.gltf",
            file_type="gltf",
        )
        node = SceneNode.objects.create(
            scene=self.scene,
            name="Foreign asset node",
            asset=node_foreign_asset,
        )

        payload = scene_views._serialize_scene(self.scene, include_children=True)

        asset_ids = {asset["id"] for asset in payload["assets"]}
        self.assertNotIn(str(node_foreign_asset.id), asset_ids)
        self.assertNotIn(str(scene_foreign_asset.id), asset_ids)
        payload_node = next(node_data for node_data in payload["nodes"] if node_data["id"] == str(node.id))
        self.assertEqual(payload_node["asset_id"], str(node_foreign_asset.id))
