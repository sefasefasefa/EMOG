from django.test import TestCase

from agent_app import tokens
from agent_app.models import EntityClass, Scene, SceneGenerationJob, User


class StudioEntityJobApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="ej1@example.com", username="ej1")
        self.other = User.objects.create(email="ej2@example.com", username="ej2")
        self.client.defaults["HTTP_HOST"] = "testserver"

    def _auth(self, user=None):
        self.client.cookies["emog_at"] = tokens.create_access_token(user or self.user)

    def test_entity_class_create_validation(self):
        self._auth()
        resp = self.client.post("/api/entity-classes/", data={}, content_type="application/json")
        self.assertEqual(resp.status_code, 400)

    def test_entity_class_create_with_research_disabled(self):
        self._auth()
        resp = self.client.post(
            "/api/entity-classes/",
            data={
                "name": "Test Robot",
                "category": "robot",
                "research": False,
                "components_template": {"identity": {"name": "Test Robot"}},
                "skeleton_template": {"bones": []},
                "render_template": {"mesh": {}},
            },
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        cid = resp.json().get("class", {}).get("id")
        self.assertTrue(cid)
        obj = EntityClass.objects.get(id=cid)
        self.assertEqual(obj.user_id, self.user.id)

    def test_entity_class_detail_other_user_404(self):
        ec = EntityClass.objects.create(user=self.other, name="OtherClass")
        self._auth(self.user)
        resp = self.client.get(f"/api/entity-classes/{ec.id}/")
        self.assertEqual(resp.status_code, 404)

    def test_3d_job_create_and_scope(self):
        self._auth()
        scene = Scene.objects.create(user=self.user, name="S1")
        resp = self.client.post(
            "/api/3d-jobs/",
            data={"scene_id": str(scene.id), "provider": "procedural", "mode": "procedural", "prompt": "küp", "run": False},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        job_id = resp.json().get("job", {}).get("id")
        self.assertTrue(SceneGenerationJob.objects.filter(id=job_id, user=self.user).exists())

        # other user's job detail should 404
        other_job = SceneGenerationJob.objects.create(user=self.other, prompt="x")
        detail = self.client.get(f"/api/3d-jobs/{other_job.id}/")
        self.assertEqual(detail.status_code, 404)
