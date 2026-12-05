from pathlib import Path

from django.test import SimpleTestCase, TestCase

from agent_app import tokens
from agent_app.models import User


STUDIO_TEMPLATE = (
    Path(__file__).resolve().parent / "templates" / "agent_app" / "studio.html"
)
MOJIBAKE_MARKERS = "\u00c3\u00c2\u00c4\u00c5\u00d0\u00d1"
TURKISH_CONTROLS = ("ü", "ş", "ğ", "ı", "İ", "ç", "ö", "→")


class StudioTemplateEncodingTests(SimpleTestCase):
    def test_studio_template_is_strict_utf8_without_mojibake_or_bom(self):
        raw = STUDIO_TEMPLATE.read_bytes()

        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "Studio template has a UTF-8 BOM")
        text = raw.decode("utf-8", errors="strict")
        for marker in MOJIBAKE_MARKERS:
            with self.subTest(mojibake_marker=marker):
                self.assertFalse(
                    marker in text,
                    f"Mojibake marker U+{ord(marker):04X} found in Studio template",
                )
        for character in TURKISH_CONTROLS:
            with self.subTest(turkish_control=character):
                self.assertTrue(
                    character in text,
                    f"Missing Turkish control character: {character}",
                )


class StudioRenderedEncodingTests(TestCase):
    def test_studio_page_renders_readable_utf8_turkish(self):
        user = User.objects.create(
            email="studio-encoding@example.com",
            username="studio-encoding",
        )
        self.client.defaults["HTTP_HOST"] = "testserver"
        self.client.cookies["emog_at"] = tokens.create_access_token(user)

        response = self.client.get("/studio/")

        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8", errors="strict")
        for text in ("Çalışma alanı / 3D", "Sahne", "Varlıklar", "Sınıf"):
            with self.subTest(rendered_text=text):
                self.assertTrue(text in body, f"Missing rendered Studio text: {text}")
        for marker in MOJIBAKE_MARKERS:
            with self.subTest(mojibake_marker=marker):
                self.assertFalse(
                    marker in body,
                    f"Mojibake marker U+{ord(marker):04X} found in rendered Studio page",
                )
