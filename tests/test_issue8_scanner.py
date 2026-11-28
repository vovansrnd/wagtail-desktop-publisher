"""Д67-C(P) Issue #8: четыре дефекта image-scanner.

Согласование scanner'а с фактическим Python-Markdown (arbiter): shortcut
не перехватывает inline, balanced parens, code spans по длине backtick-run,
raw HTML <img src>. Сеть и реальные сайты не используются.
"""
import os
import tempfile
from unittest import mock

from django.test import TestCase

import markdown as md_lib

from wagtail_desktop_publisher.core.sync import (
    Article,
    SyncEngine,
    SyncError,
    WagtailAPI,
    iter_image_destinations,
)

from tests.test_sync_hardening import _png_bytes

MD_EXTENSIONS = ["extra", "sane_lists"]


def _render(body):
    return md_lib.markdown(body, extensions=MD_EXTENSIONS)


class ShortcutDoesNotInterceptInlineTests(TestCase):
    """Дефект 1: shortcut-токен с тем же началом, что у inline-изображения,
    не должен отбрасывать inline-токен (priorитет более длинного)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue8-1-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 700, "download_url": "https://site/media/logo.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 701, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return path

    def test_iter_returns_single_inline_token(self):
        body = "![logo](images/logo.png)\n\n[logo]: https://example.com/remote.png"
        tokens = [
            (dest, mode) for _fs, _fe, _is, _ie, dest, mode, _alt
            in iter_image_destinations(body)
        ]
        # ровно один токен: inline с точным destination
        self.assertEqual(tokens, [("images/logo.png", "inline")])

    def test_missing_file_sync_fails_before_api_calls(self):
        path = self._write("missing.md", "![logo](images/logo.png)\n\n[logo]: https://example.com/remote.png")
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(path, parent_id=1)
        self.assertIn("images/logo.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_existing_file_uploaded_once_and_payload_clean(self):
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/logo.png"), "wb") as fh:
            fh.write(_png_bytes((3, 3, 3)))
        path = self._write("existing.md", "![logo](images/logo.png)\n\n[logo]: https://example.com/remote.png")
        result = self.engine.sync(path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["logo.png"])
        body = self.created[0]["body"]
        self.assertIn('src="https://site/media/logo.png"', body)
        self.assertNotIn('src="images/logo.png"', body)

    def test_unused_reference_definition_does_not_change_inline_semantics(self):
        # определение [logo] не используется reference-формой — inline
        # изображение разрешается строго по inline destination
        path = self._write(
            "unused.md",
            "![logo](images/other.png)\n\n[logo]: https://example.com/remote.png",
        )
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(path, parent_id=1)
        # inline destination (images/other.png), а не определение
        self.assertIn("images/other.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()

    def test_local_definition_does_not_override_inline_destination(self):
        # reference definition указывает на другой ЛОКАЛЬНЫЙ файл — inline
        # image разрешается строго по inline destination
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/logo.png"), "wb") as fh:
            fh.write(_png_bytes((5, 5, 5)))
        with open(os.path.join(self.dir, "images/other.png"), "wb") as fh:
            fh.write(_png_bytes((6, 6, 6)))
        path = self._write("local-def.md", "![logo](images/logo.png)\n\n[logo]: images/other.png")
        result = self.engine.sync(path, parent_id=1)
        self.assertTrue(result.ok)
        # загружен именно inline destination, не файл из определения
        self.assertEqual(self.uploaded, ["logo.png"])


class BalancedParenDestinationTests(TestCase):
    """Дефект 2: destination с балансированными скобками — photo(1).png."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue8-2-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 702, "download_url": "https://site/media/photo.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 703, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _write(self, name, body, image_name="images/photo(1).png", image_bytes=None):
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        img_path = os.path.join(self.dir, image_name)
        with open(img_path, "wb") as fh:
            fh.write(image_bytes or _png_bytes((31, 31, 31)))
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return path, img_path

    def test_existing_paren_filename_uploaded_with_exact_destination(self):
        path, img_path = self._write("paren.md", "![photo](images/photo(1).png)")
        article = Article(path)
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/photo(1).png"])
        result = self.engine.sync(path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/photo(1).png"])
        body = self.created[0]["body"]
        self.assertIn('src="https://site/media/photo.png"', body)

    def test_missing_paren_filename_fails_closed(self):
        path, _img = self._write("paren-missing.md", "![photo](images/photo(1).png)")
        os.remove(os.path.join(self.dir, "images/photo(1).png"))
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(path, parent_id=1)
        self.assertIn("photo(1).png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_unbalanced_destination_not_an_upload_token(self):
        # несбалансированный destination, который renderer не считает
        # изображением, не должен становиться upload-токеном
        path, _img = self._write("paren-unbalanced.md", "![photo](images/photo(1.png")
        rendered = _render("![photo](images/photo(1.png")
        # arbiter: renderer не создал img для несбалансированной скобки
        if "src=" not in rendered:
            article = Article(path)
            dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                     in iter_image_destinations(article.body)]
            self.assertNotIn("images/photo(1.png", dests)


class CodeSpanBacktickLengthTests(TestCase):
    """Дефект 3: code span учитывает длину backtick-run; fake image внутри
    кода не загружается и не роняет sync."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue8-3-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 707, "download_url": "https://site/media/logo.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 704, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)

    def test_double_backtick_span_with_inner_single_backtick_and_fake_image(self):
        body = "``text ` inner ![x](missing.png)``\n\nТекст после."
        self._md(body)
        # arbiter: renderer не выдаёт img src для fake image
        rendered = _render(body)
        self.assertNotIn('src="missing.png"', rendered)
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.uploaded, [])
        # fake image отсутствует на диске — и это не мешает sync
        self.assertFalse(os.path.exists(os.path.join(self.dir, "missing.png")))

    def test_multiline_code_span_with_fake_image(self):
        body = "``начало\n![x](missing.png)\nпродолжение``\n\nТекст после."
        self._md(body)
        rendered = _render(body)
        self.assertNotIn('src="missing.png"', rendered)
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.uploaded, [])

    def test_real_image_outside_code_span_still_uploaded(self):
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/logo.png"), "wb") as fh:
            fh.write(_png_bytes((8, 8, 8)))
        body = (
            "``text ` inner``\n\n"
            "![logo](images/logo.png)"
        )
        self._md(body)
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_called_once()
        self.assertIn('src="https://site/media/logo.png"', self.created[0]["body"])


class RawHtmlImageTests(TestCase):
    """Дефект 4: raw HTML <img src="..."> — renderer сохраняет его как
    настоящий HTML image; локальный src обязан пройти preflight/upload."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue8-4-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 705, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 706, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _write_md(self, body, with_file=None):
        if with_file:
            with open(os.path.join(self.dir, with_file), "wb") as fh:
                fh.write(_png_bytes((41, 41, 41)))
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)

    def test_inline_html_img_local_src_uploaded_and_replaced(self):
        self._write_md('<img src="local.png">', with_file="local.png")
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])
        body = self.created[0]["body"]
        self.assertIn('src="https://site/media/local.png"', body)
        # локальный относительный src не остался в payload
        self.assertNotIn('src="local.png"', body)

    def test_remote_html_img_pass_through(self):
        self._write_md('<img src="https://example.com/remote.png">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        self.assertIn('src="https://example.com/remote.png"', self.created[0]["body"])

    def test_missing_local_html_img_fails_closed_before_api(self):
        self._write_md('<img src="absent.png">')
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(self.md_path, parent_id=1)
        self.assertIn("absent.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_html_img_inside_code_block_not_uploaded(self):
        self._write_md("```\n<img src=\"in-code.png\">\n```\n\n![real](real.png)\n\nТекст")
        with open(os.path.join(self.dir, "real.png"), "wb") as fh:
            fh.write(_png_bytes((44, 44, 44)))
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["real.png"])
