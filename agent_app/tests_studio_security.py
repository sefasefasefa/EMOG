from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings, Client
from pathlib import Path
import json, tempfile, shutil
from agent_app.models import User, Scene
from agent_app import tokens

class StudioSecurityTests(TestCase):
    def setUp(self):
        self.mr = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.mr, ignore_errors=True))
        self.override = override_settings(MEDIA_ROOT=self.mr, VIDEO_GENERATION={'offline':True,'media_root':str(self.mr),'output_dir':'videos','upload_dir':'uploads','max_upload': 100*1024*1024})
        self.override.enable(); self.addCleanup(self.override.disable)
        self.user = User.objects.create(email='sec@example.com', username='sec')
        self.client = Client(HTTP_HOST='testserver')
        self.client.cookies['emog_at'] = tokens.create_access_token(self.user)

    def test_video_upload_rejects_fake_mp4(self):
        r = self.client.post('/api/video/upload/', data={'file': SimpleUploadedFile('bad.mp4', b'not a real mp4', content_type='video/mp4')})
        self.assertEqual(r.status_code, 400, r.content)

    def test_video_generate_rejects_fake_mp4(self):
        r = self.client.post('/api/video/generate/', data={'prompt':'x','file': SimpleUploadedFile('bad.mp4', b'not a real mp4', content_type='video/mp4')})
        self.assertEqual(r.status_code, 400, r.content)

    def test_scene_asset_rejects_fake_glb(self):
        scene = Scene.objects.create(user=self.user, name='S')
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={'file': SimpleUploadedFile('bad.glb', b'not glb', content_type='model/gltf-binary')})
        self.assertEqual(r.status_code, 400, r.content)

    def test_scene_asset_rejects_fake_png(self):
        scene = Scene.objects.create(user=self.user, name='S')
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={'file': SimpleUploadedFile('bad.png', b'not png', content_type='image/png')})
        self.assertEqual(r.status_code, 400, r.content)

    def test_image_generate_rejects_private_input_path(self):
        from unittest import mock
        from types import SimpleNamespace
        with mock.patch('agent_app.image_views._call_generate') as gen:
            gen.return_value = SimpleNamespace(id='x', status='completed')
            r = self.client.post('/api/image/generate/', data=json.dumps({
                'prompt': 'x', 'input_path': 'http://127.0.0.1/secret.png', 'sync': True
            }), content_type='application/json')
        self.assertEqual(r.status_code, 400, r.content)

    def test_image_generate_rejects_non_http_input_path(self):
        r = self.client.post('/api/image/generate/', data=json.dumps({
            'prompt': 'x', 'input_path': '/etc/passwd', 'sync': True
        }), content_type='application/json')
        self.assertEqual(r.status_code, 400, r.content)

    def test_scene_asset_rejects_standalone_bin(self):
        scene = Scene.objects.create(user=self.user, name='S')
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={
            'file': SimpleUploadedFile('buffer.bin', b'\x00' * 32, content_type='application/octet-stream')
        })
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('.bin', r.json().get('error', '').lower())

    def test_scene_asset_rejects_invalid_glb_structure(self):
        scene = Scene.objects.create(user=self.user, name='S')
        # GLB header but invalid/truncated structure
        bad_glb = b'glTF' + b'\x00' * 40
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={
            'file': SimpleUploadedFile('bad.glb', bad_glb, content_type='model/gltf-binary')
        })
        self.assertEqual(r.status_code, 400, r.content)

    def test_scene_asset_accepts_valid_glb(self):
        import json, struct
        scene = Scene.objects.create(user=self.user, name='S')
        json_chunk = json.dumps({
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": 8}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 8}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 2, "type": "SCALAR"}],
        }).encode('utf-8')
        while len(json_chunk) % 4:
            json_chunk += b' '
        bin_chunk = b'\x00' * 8
        total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
        buf = b'glTF' + struct.pack('<II', 2, total)
        buf += struct.pack('<II', len(json_chunk), 0x4E4F534A) + json_chunk
        buf += struct.pack('<II', len(bin_chunk), 0x004E4942) + bin_chunk
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={
            'file': SimpleUploadedFile('ok.glb', buf, content_type='model/gltf-binary')
        })
        self.assertEqual(r.status_code, 201, r.content)

    def test_scene_asset_rejects_glb_accessor_out_of_bounds(self):
        import json, struct
        scene = Scene.objects.create(user=self.user, name='S')
        json_obj = {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": 8}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 8}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 10, "type": "VEC3"}],
        }
        jc = json.dumps(json_obj, separators=(',', ':')).encode()
        while len(jc) % 4:
            jc += b' '
        bc = b'\x00' * 8
        total = 12 + 8 + len(jc) + 8 + len(bc)
        buf = b'glTF' + struct.pack('<II', 2, total)
        buf += struct.pack('<II', len(jc), 0x4E4F534A) + jc
        buf += struct.pack('<II', len(bc), 0x004E4942) + bc
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={
            'file': SimpleUploadedFile('bad.glb', buf, content_type='model/gltf-binary')
        })
        self.assertEqual(r.status_code, 400, r.content)

    def test_scene_asset_rejects_gltf_external_buffer_uri(self):
        scene = Scene.objects.create(user=self.user, name='S')
        gltf = json.dumps({
            "asset": {"version": "2.0"},
            "buffers": [{"uri": "buffer.bin", "byteLength": 8}],
        }).encode('utf-8')
        r = self.client.post(f'/api/scenes/{scene.id}/assets/', data={
            'file': SimpleUploadedFile('scene.gltf', gltf, content_type='model/gltf+json')
        })
        self.assertEqual(r.status_code, 400, r.content)

    def test_video_upload_rejects_corrupt_mp4(self):
        # has ftyp but corrupt/undecodable container
        bad_mp4 = b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom' + b'\x00' * 200
        r = self.client.post('/api/video/upload/', data={
            'file': SimpleUploadedFile('bad.mp4', bad_mp4, content_type='video/mp4')
        })
        self.assertEqual(r.status_code, 400, r.content)

    def test_video_upload_rejected_when_ffmpeg_probe_unavailable(self):
        from unittest import mock
        # Magic bytes look like mp4; fail-closed when no ffmpeg probe is available.
        mp4_like = b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom' + b'\x00' * 200
        with mock.patch('agent_app.media_validation._ffmpeg_exe', return_value=None):
            r = self.client.post('/api/video/upload/', data={
                'file': SimpleUploadedFile('maybe.mp4', mp4_like, content_type='video/mp4')
            })
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn('probe', r.json().get('error', '').lower())
