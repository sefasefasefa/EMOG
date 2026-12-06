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
