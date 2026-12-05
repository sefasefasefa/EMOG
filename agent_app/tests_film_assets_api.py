"""Tests for the project asset library endpoint used by the Studio Film tab.

The Studio Film console needs a durable, project-scoped asset list.  The
route ``/api/film/projects/<id>/assets/`` therefore answers both ``GET``
(list the project's ``WorldAsset`` rows) and ``POST`` (upload a new asset).

Every assertion here is ownership scoped: a foreign project id must never
reveal whether it exists, and the response must only contain assets that
belong to the requested project.
"""

import shutil
import tempfile
from datetime import timedelta
from io import BytesIO
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from agent_app import tokens
from agent_app.models import (
    FilmProject,
    Scene,
    User,
    WorldAsset,
    WorldEntity,
)


class FilmProjectAssetsApiTests(TestCase):
    """GET/POST behaviour of ``/api/film/projects/<id>/assets/``."""

    def setUp(self):
        self.user = User.objects.create(
            email="film-assets-owner@example.com", username="film-assets-owner"
        )
        self.other = User.objects.create(
            email="film-assets-other@example.com", username="film-assets-other"
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda: shutil.rmtree(self.media_root, ignore_errors=True)
        )
        media_override = override_settings(MEDIA_ROOT=self.media_root)
        media_override.enable()
        self.addCleanup(media_override.disable)

    # -- helpers ---------------------------------------------------------
    def _auth(self, user=None):
        self.client.cookies["emog_at"] = tokens.create_access_token(
            user or self.user
        )

    def _project(self, user=None, title="Film"):
        return FilmProject.objects.create(user=user or self.user, title=title)

    @staticmethod
    def _png_bytes():
        from PIL import Image

        buffer = BytesIO()
        Image.new("RGB", (2, 2), (12, 34, 56)).save(buffer, format="PNG")
        return buffer.getvalue()

    def _upload(self, project, *, filename="ref.png", name=None):
        data = {
            "file": SimpleUploadedFile(
                filename,
                self._png_bytes(),
                content_type="image/png",
            )
        }
        if name is not None:
            data["name"] = name
        return self.client.post(
            f"/api/film/projects/{project.id}/assets/", data=data
        )

    # -- GET -------------------------------------------------------------
    def test_get_assets_requires_authentication(self):
        project = self._project()
        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 401, resp.content)

    def test_get_assets_returns_only_the_requested_project_assets(self):
        project = self._project(title="Mine")
        other_project = self._project(title="Also mine")
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Arda", kind="character"
        )
        mine = WorldAsset.objects.create(
            project=project,
            world_entity=entity,
            kind="2d_image",
            name="mine.png",
            status="ready",
        )
        WorldAsset.objects.create(
            project=other_project,
            kind="3d_model",
            name="other.glb",
            status="ready",
        )
        self._auth(self.user)

        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 200, resp.content)
        payload = resp.json()
        self.assertTrue(payload.get("ok"))
        ids = [asset.get("id") for asset in payload.get("assets", [])]
        self.assertEqual(ids, [str(mine.id)])
        self.assertEqual(payload["assets"][0]["project_id"], str(project.id))
        self.assertEqual(payload["assets"][0]["name"], "mine.png")

    def test_get_assets_is_ownership_scoped(self):
        foreign = self._project(user=self.other, title="Foreign")
        WorldAsset.objects.create(
            project=foreign, kind="2d_image", name="secret.png"
        )
        self._auth(self.user)

        resp = self.client.get(f"/api/film/projects/{foreign.id}/assets/")
        self.assertEqual(resp.status_code, 404, resp.content)
        self.assertNotIn(b"secret.png", resp.content)

    def test_get_assets_unknown_project_is_404(self):
        self._auth(self.user)
        resp = self.client.get(
            "/api/film/projects/11111111-1111-1111-1111-111111111111/assets/"
        )
        self.assertEqual(resp.status_code, 404, resp.content)

    def test_get_assets_empty_project_returns_empty_list(self):
        project = self._project()
        self._auth(self.user)
        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json().get("assets"), [])

    def test_get_assets_returns_newest_first(self):
        project = self._project()
        first = WorldAsset.objects.create(
            project=project, kind="2d_image", name="first.png"
        )
        second = WorldAsset.objects.create(
            project=project, kind="2d_image", name="second.png"
        )
        # ``created_at`` is ``auto_now_add`` and the host clock can place two
        # consecutive inserts in the same microsecond, so pin the timestamps
        # explicitly to make the ordering contract deterministic.
        stamp = timezone.now()
        WorldAsset.objects.filter(pk=first.pk).update(
            created_at=stamp - timedelta(hours=1)
        )
        WorldAsset.objects.filter(pk=second.pk).update(created_at=stamp)
        self._auth(self.user)
        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 200, resp.content)
        ids = [asset.get("id") for asset in resp.json().get("assets", [])]
        self.assertEqual(ids, [str(second.id), str(first.id)])

    def test_get_assets_breaks_created_at_ties_on_descending_id(self):
        project = self._project()
        left = WorldAsset.objects.create(
            project=project, kind="2d_image", name="left.png"
        )
        right = WorldAsset.objects.create(
            project=project, kind="2d_image", name="right.png"
        )
        stamp = timezone.now()
        WorldAsset.objects.filter(pk__in=[left.pk, right.pk]).update(
            created_at=stamp
        )
        self._auth(self.user)
        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 200, resp.content)
        ids = [asset.get("id") for asset in resp.json().get("assets", [])]
        self.assertEqual(
            ids, sorted([str(left.id), str(right.id)], reverse=True)
        )

    # -- POST still works on the same route ------------------------------
    def test_post_upload_still_works_on_the_same_route(self):
        project = self._project()
        self._auth(self.user)

        resp = self._upload(project, name="uploaded.png")
        self.assertEqual(resp.status_code, 201, resp.content)
        asset_id = resp.json()["asset"]["id"]

        listing = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(listing.status_code, 200, listing.content)
        ids = [asset.get("id") for asset in listing.json().get("assets", [])]
        self.assertIn(asset_id, ids)

    def test_post_upload_to_foreign_project_is_404(self):
        foreign = self._project(user=self.other)
        self._auth(self.user)
        resp = self._upload(foreign)
        self.assertEqual(resp.status_code, 404, resp.content)

    def test_listing_does_not_leak_other_users_assets(self):
        project = self._project()
        other_project = self._project(user=self.other)
        WorldAsset.objects.create(
            project=other_project, kind="2d_image", name="theirs.png"
        )
        self._auth(self.user)
        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 200, resp.content)
        names = [asset.get("name") for asset in resp.json().get("assets", [])]
        self.assertNotIn("theirs.png", names)


class FilmProjectAssetsSerializerTests(TestCase):
    """The listing payload carries everything the Film library renders."""

    def test_listing_payload_contains_the_film_library_fields(self):
        user = User.objects.create(
            email="film-assets-fields@example.com", username="film-assets-fields"
        )
        project = FilmProject.objects.create(user=user, title="Film")
        entity = WorldEntity.objects.create(
            project=project, canonical_name="Phone", kind="prop"
        )
        scene = Scene.objects.create(user=user, name="Shot scene")
        asset = WorldAsset.objects.create(
            project=project,
            world_entity=entity,
            kind="2d_image",
            name="phone.png",
            source="upload",
            status="ready",
            analysis={"detected_kind": "2d_image"},
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.client.cookies["emog_at"] = tokens.create_access_token(user)

        resp = self.client.get(f"/api/film/projects/{project.id}/assets/")
        self.assertEqual(resp.status_code, 200, resp.content)
        payload = resp.json()["assets"][0]
        for field in (
            "id",
            "project_id",
            "world_entity_id",
            "scene_asset_id",
            "name",
            "kind",
            "source",
            "status",
            "analysis",
            "derived_from",
            "transform_job_id",
            "created_at",
            "updated_at",
        ):
            with self.subTest(field=field):
                self.assertIn(field, payload)
        self.assertEqual(payload["id"], str(asset.id))
        self.assertEqual(payload["world_entity_id"], str(entity.id))
        self.assertIsNone(payload["scene_asset_id"])
        self.assertEqual(payload["analysis"], {"detected_kind": "2d_image"})
        self.assertTrue(Scene.objects.filter(pk=scene.pk).exists())
