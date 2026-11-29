"""Д67-C(P) Issue #11: четыре пробела HTML tokenizer'а.

1. Потребление всего start tag любого имени (fake `<img>` внутри значений
   атрибутов других тегов не сканируется);
2. точные границы tag names (scripture/style-guide/title-card — не
   script/style/title) и inert template (включая вложенный);
3. HTML entities в src/srcset декодируются ровно один раз для filesystem,
   raw span сохраняется для позиционной замены;
4. data: URI с несколькими запятыми — один remote candidate.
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


class FakeTagInAttributeTests(TestCase):
    """Дефект 1: tokenizer потребляет весь start tag — fake `<img>` внутри
    значения атрибута другого тега не порождает токен."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue11-1-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((70, 70, 70)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 910, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 911, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def test_fake_img_in_attribute_not_collected(self):
        article = self._md(
            '<div data-example="<img src=\'not-an-image.png\'>">\n'
            "  ordinary text\n"
            "</div>\n\n"
            "![real](images/real.png)"
        )
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/real.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/real.png"])

    def test_missing_fake_image_does_not_stop_sync(self):
        self._md(
            '<div data-example="<img src=\'not-an-image.png\'>">\n'
            "  ordinary text\n"
            "</div>\n\n"
            "![real](images/real.png)"
        )
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_gt_inside_quoted_attribute(self):
        """`>` внутри quoted значения не завершает тег."""
        article = self._md(
            '<div title="a > b with ![fake](fake.png)">text</div>\n\n'
            "![real](images/real.png)"
        )
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/real.png"])


class RawTextTagBoundaryTests(TestCase):
    """Дефект 2: точные границы tag names — `<scripture>` не является
    `<script>`; inert template (включая вложенный) не порождает токенов."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue11-2-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((71, 71, 71)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 912, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 913, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def _sync_md(self, body):
        article = self._md(body)
        return article, self.engine.sync(self.md_path, parent_id=1)

    def test_scripture_custom_tag_does_not_hide_real_image(self):
        article, result = self._sync_md(
            "<scripture>text</scripture>\n\n![real](images/real.png)")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_style_guide_custom_tag_does_not_hide_real_image(self):
        article, result = self._sync_md(
            "<style-guide>text</style-guide>\n\n![real](images/real.png)")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_title_card_custom_tag_does_not_hide_real_image(self):
        article, result = self._sync_md(
            "<title-card>text</title-card>\n\n![real](images/real.png)")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_template_content_inert_and_real_after_processed(self):
        article, result = self._sync_md(
            '<template><img src="template-only.png"></template>\n\n'
            "![real](images/real.png)")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/real.png"])

    def test_nested_template_closes_inert_context_correctly(self):
        article, result = self._sync_md(
            '<template><template><img src="inner.png"></template>'
            '<img src="outer-template.png"></template>\n\n'
            "![real](images/real.png)")
        self.assertTrue(result.ok)
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/real.png"])

    def test_real_script_element_still_ignored(self):
        article, result = self._sync_md(
            '<script>var x = 1;</script>\n\n![real](images/real.png)')
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])


class EntityDecodingTests(TestCase):
    """Дефект 3: HTML entities в src/srcset декодируются ровно один раз
    для filesystem lookup; raw span сохраняется для позиционной замены;
    named и numeric references в src и srcset."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue11-3-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/a&b.png"), "wb") as fh:
            fh.write(_png_bytes((72, 72, 72)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 914, "download_url": "https://site/media/entity.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 915, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def test_named_entity_resolves_to_decoded_file(self):
        article = self._md('<img src="images/a&amp;b.png">')
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        # decoded destination для filesystem lookup
        self.assertEqual(dests, ["images/a&b.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/a&b.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        # загружен именно декодированный файл, а не images/a&amp;b.png
        self.assertEqual(self.uploaded, ["images/a&b.png"])
        body_html = self.created[0]["body"]
        self.assertIn("https://site/media/entity.png", body_html)

    def test_numeric_decimal_entity(self):
        # &#38; — тот же '&'
        article = self._md('<img src="images/a&#38;b.png">')
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/a&b.png"])

    def test_numeric_hex_entity(self):
        article = self._md('<img src="images/a&#x26;b.png">')
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/a&b.png"])

    def test_entity_in_srcset(self):
        article = self._md(
            '<img srcset="images/a&amp;b.png 1x, https://cdn.example/x.png 2x">')
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        # remote srcset кандидат фильтруется из dests — он в payload
        self.assertEqual(dests, ["images/a&b.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/a&b.png"])


class MultiCommaDataUriTests(TestCase):
    """Дефект 4: data: URI с несколькими запятыми — один remote candidate;
    локальный кандидат после него загружается и подставляется."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue11-4-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((73, 73, 73)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 916, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 917, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def test_multi_comma_data_uri_single_remote_candidate(self):
        article = self._md(
            '<img srcset="data:text/plain,one,two 1x, images/real.png 2x">')
        # токены: data URI — remote (не локальный токен); real.png — локальный
        local_dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                       in iter_image_destinations(article.body)]
        self.assertEqual(local_dests, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        # data URI не привёл к поиску файлов "one"/"two"
        self.api.upload_image.assert_called_once()
        self.assertEqual(self.uploaded, ["images/real.png"])
        body_html = self.created[0]["body"]
        # data URI остался нетронутым
        self.assertIn("data:text/plain,one,two 1x", body_html)
        # локальный кандидат заменён на server URL
        self.assertIn("https://site/media/real.png 2x", body_html)

    def test_ftp_scheme_pass_through(self):
        article = self._md("![x](ftp://example.com/file.png)")
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        # ftp: — явная схема, не относительный filesystem path
        self.assertEqual(dests, [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        # страница создаётся без загрузки изображений (ftp: не filesystem)
        self.assertEqual(len(self.created), 1)
