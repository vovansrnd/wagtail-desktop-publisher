"""Д67-C(P) Issue #12: контекстный HTML close и entity-decoded scheme.

1. Raw-text/template закрывающий тег внутри quoted attribute value или
   комментария НЕ завершает HTML-контекст (opening tag потребляется
   целиком, template close ищется контекстным сканером).
2. Scheme classification выполняется на entity-DECODED URL — encoded
   scheme (ht&#116;ps://) распознаётся как remote, а не как локальный файл.
"""
import os
import tempfile
from unittest import mock

from django.test import TestCase

from wagtail_desktop_publisher.core.sync import (
    Article,
    SyncEngine,
    SyncError,
    WagtailAPI,
    iter_image_destinations,
)

from tests.test_sync_hardening import _png_bytes


class RawTextCloseInAttributeTests(TestCase):
    """Дефект 1: закрывающий `</script>` внутри quoted attribute value
    opening tag'а не завершает raw-text контекст."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue12-1-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((80, 80, 80)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 920, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 921, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def _dests(self, article):
        return [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                in iter_image_destinations(article.body)]

    def test_script_close_in_quoted_attr_does_not_close_rawtext(self):
        """Репродюсер из Issue #12: `</script>` в значении data-note
        атрибута не завершает raw-text; fake-script.png не сканируется;
        real image после script обрабатывается."""
        article = self._md(
            '<script data-note="</script>">\n'
            "  const example = '<img src=\"fake-script.png\">';\n"
            "</script>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("fake-script.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_called_once()
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_style_close_in_quoted_attr_does_not_close_rawtext(self):
        article = self._md(
            '<style data-note="</style>">\n'
            "  body { background: url(\"fake-style.png\"); }\n"
            "</style>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("fake-style.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_textarea_close_in_quoted_attr_does_not_close_rawtext(self):
        article = self._md(
            '<textarea data-note="</textarea>">\n'
            "  ![x](fake-textarea.png)\n"
            "</textarea>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("fake-textarea.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])


class TemplateContextCloseTests(TestCase):
    """Дефект 1 (template): `</template>` в комментарии, quoted attr или
    script/style внутри template не закрывает inert-контекст."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue12-2-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((81, 81, 81)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 922, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 923, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def _dests(self, article):
        return [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                in iter_image_destinations(article.body)]

    def test_template_close_in_comment_does_not_close_inert(self):
        article = self._md(
            "<template>\n"
            "  <!-- </template> -->\n"
            "  <img src=\"comment-inside-template.png\">\n"
            "</template>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("comment-inside-template.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_called_once()
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_template_close_in_quoted_attr_does_not_close_inert(self):
        article = self._md(
            '<template>\n'
            '  <div data-note="</template>">\n'
            '    <img src="attribute-inside-template.png">\n'
            "  </div>\n"
            "</template>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("attribute-inside-template.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_script_inside_template_ignored(self):
        article = self._md(
            "<template>\n"
            "  <script>var s = '</template>';</script>\n"
            '  <img src="script-inside-template.png">\n'
            "</template>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("script-inside-template.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_nested_template_inert_context(self):
        article = self._md(
            "<template>\n"
            "  <template>\n"
            '    <img src="inner-template.png">\n'
            "  </template>\n"
            '  <img src="outer-template.png">\n'
            "</template>\n\n"
            "![real](images/real.png)"
        )
        dests = self._dests(article)
        self.assertNotIn("inner-template.png", dests)
        self.assertNotIn("outer-template.png", dests)
        self.assertEqual(dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])


class EntityDecodedSchemeTests(TestCase):
    """Дефект 2: scheme classification на entity-DECODED URL — encoded
    scheme распознаётся как remote; decoded local path проходит preflight."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue12-3-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/local.png"), "wb") as fh:
            fh.write(_png_bytes((82, 82, 82)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 924, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 925, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)

    def test_entity_encoded_remote_scheme_pass_through(self):
        """`ht&#116;ps://` decoded → `https://` → remote (pass-through)."""
        self._md('<img src="ht&#116;ps://cdn.example/image.png">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        body_html = self.created[0]["body"]
        # pass-through: raw entity-encoded форма сохранена в payload
        # (scanner классифицирует как remote, не заменяет)
        self.assertIn("ht&#116;ps://cdn.example/image.png", body_html)

    def test_entity_encoded_scheme_in_srcset_remote(self):
        self._md('<img srcset="ht&#116;ps://cdn.example/image.png 1x, '
                 'images/local.png 2x">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        # remote candidate — pass-through; local — загружен и заменён
        self.api.upload_image.assert_called_once()
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        self.assertIn("ht&#116;ps://cdn.example/image.png 1x", body_html)
        self.assertIn("https://site/media/local.png 2x", body_html)

    def test_numeric_entity_in_scheme_prefix(self):
        """`&#116;` (decimal) и `&#x74;` (hex) — оба decode в 't'."""
        for body in ('<img src="&#116;tps://cdn.example/img.png">',
                     '<img src="&#x74;tps://cdn.example/img.png">'):
            self._md(body)
            result = self.engine.sync(self.md_path, parent_id=1)
            self.assertTrue(result.ok)
            self.api.upload_image.assert_not_called()
            self.assertIn("cdn.example/img.png", self.created[-1]["body"])
            self.created.clear()

    def test_uppercase_entity_scheme(self):
        """`&#72;&#84;&#84;&#80;83://` decoded → `HTTPS://` → remote."""
        self._md('<img src="&#72;&#84;&#84;&#80;83://cdn.example/img.png">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        self.assertIn("cdn.example/img.png", self.created[-1]["body"])

    def test_local_entity_decoded_path_still_preflighted(self):
        """`images&#47;local.png` decoded → `images/local.png` → local
        filesystem path → preflight/upload работают как прежде."""
        self._md('<img src="images&#47;local.png">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])
        self.assertIn('src="https://site/media/local.png"', self.created[0]["body"])
