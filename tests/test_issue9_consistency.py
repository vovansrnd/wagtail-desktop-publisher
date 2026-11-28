"""Д67-C(P) Issue #9: четыре недоработки image-scanner.

1. HTML-mode замена сохраняет все атрибуты тега (меняется только значение
   src; одинарные/двойные кавычки; несколько img в одном документе);
2. unquoted HTML src не обходит scanner/arbiter; protocol-relative src —
   remote pass-through;
3. code span scanner реализует delimiter-run matching (обе проверки:
   renderer без img src И scanner/local_images без fake destination);
4. balanced parentheses произвольной глубины; escaped parens разрешаются
   в renderer's decoded URL; несбалансированный синтаксис не токен.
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


# ==========================================================================
# Дефект 1 — HTML-mode замена сохраняет атрибуты тега
# ==========================================================================
class HtmlAttributesPreservedTests(TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue9-1-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 800, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 801, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")
        with open(os.path.join(self.dir, "local.png"), "wb") as fh:
            fh.write(_png_bytes((50, 50, 50)))

    def _sync_md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return self.engine.sync(self.md_path, parent_id=1)

    def test_double_quoted_img_all_attributes_preserved(self):
        body = ('<img src="local.png" alt="Diagram" class="wide" width="640" '
                'loading="lazy" data-x="y">')
        result = self._sync_md(body)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        # src заменён на server URL
        self.assertIn("https://site/media/local.png", body_html)
        # все прочие атрибуты сохранены
        self.assertIn('alt="Diagram"', body_html)
        self.assertIn('class="wide"', body_html)
        self.assertIn('width="640"', body_html)
        self.assertIn('loading="lazy"', body_html)
        self.assertIn('data-x="y"', body_html)
        # это именно HTML img, а не Markdown-строка с alt=None
        self.assertNotIn("![None]", body_html)
        self.assertNotIn("![", body_html)

    def test_single_quoted_img_preserved(self):
        result = self._sync_md("<img src='local.png' alt='Single'>")
        self.assertTrue(result.ok)
        body_html = self.created[0]["body"]
        self.assertIn("https://site/media/local.png", body_html)
        self.assertIn("alt='Single'", body_html)

    def test_multiple_img_tags_in_one_document(self):
        with open(os.path.join(self.dir, "second.png"), "wb") as fh:
            fh.write(_png_bytes((51, 51, 51)))
        # вторая загрузка вернёт другой id/url — mock фиксирует по имени
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 800 + len(self.uploaded),
                 "download_url": f"https://site/media/{os.path.basename(path)}"}
            )
        )
        body = ('<img src="local.png" alt="First">\n\n'
                '<img src="second.png" alt="Second" class="thumb">')
        result = self._sync_md(body)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png", "second.png"])
        body_html = self.created[0]["body"]
        self.assertIn('src="https://site/media/local.png"', body_html)
        self.assertIn('src="https://site/media/second.png"', body_html)
        self.assertIn('alt="First"', body_html)
        self.assertIn('alt="Second"', body_html)
        self.assertIn('class="thumb"', body_html)

    def test_original_markdown_not_rewritten_to_server_url(self):
        self._sync_md('<img src="local.png" alt="Diagram">')
        on_disk = open(self.md_path, encoding="utf-8").read()
        body = on_disk.split("---\n\n", 1)[1]
        self.assertIn('src="local.png"', body)
        self.assertNotIn("https://site/media", body)


# ==========================================================================
# Дефект 2 — unquoted HTML src
# ==========================================================================
class UnquotedHtmlSrcTests(TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue9-2-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 802, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 803, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _sync_md(self, body, with_file=None):
        if with_file:
            with open(os.path.join(self.dir, with_file), "wb") as fh:
                fh.write(_png_bytes((52, 52, 52)))
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return self.engine.sync(self.md_path, parent_id=1)

    def test_unquoted_missing_src_fails_closed(self):
        with self.assertRaises(SyncError) as ctx:
            self._sync_md("<img src=local.png>")
        self.assertIn("local.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_unquoted_existing_src_uploaded_and_replaced(self):
        result = self._sync_md("<img src=local.png>", with_file="local.png")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        self.assertIn("https://site/media/local.png", body_html)
        self.assertNotIn('src=local.png', body_html)

    def test_single_quoted_still_correct(self):
        result = self._sync_md("<img src='local.png'>", with_file="local.png")
        self.assertTrue(result.ok)
        self.assertIn("https://site/media/local.png", self.created[0]["body"])
        self.assertEqual(self.uploaded, ["local.png"])
        self.assertIn("https://site/media/local.png", self.created[0]["body"])

    def test_double_quoted_still_correct(self):
        result = self._sync_md('<img src="local.png">', with_file="local.png")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])

    def test_remote_html_src_pass_through(self):
        result = self._sync_md('<img src=https://example.com/x.png>')
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        self.assertIn("https://example.com/x.png", self.created[0]["body"])

    def test_protocol_relative_html_src_pass_through(self):
        result = self._sync_md("<img src=//example.com/x.png>")
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()
        # protocol-relative src не ищется на диске и не ломает preflight;
        # статья публикуется с этим src как с remote
        self.assertEqual(len(self.created), 1)
        body_html = self.created[0]["body"]
        self.assertIn("//example.com/x.png", body_html)


# ==========================================================================
# Дефект 3 — code span delimiter-run matching (обе стороны контракта)
# ==========================================================================
class CodeSpanDelimiterRunTests(TestCase):
    """Для обоих примеров обязаны выполняться ВСЕ проверки: renderer не
    выдаёт img src; iter_image_destinations НЕ возвращает fake destination;
    Article.local_images() НЕ возвращает fake destination; sync не загружает
    fake file и успешно продолжает; реальное изображение после code span
    распознаётся, preflight-ится и подставляется."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue9-3-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((53, 53, 53)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 804, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 805, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _md(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return Article(self.md_path)

    def _assert_fake_not_collected(self, article, fake_dest="missing.png"):
        scanner_dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                         in iter_image_destinations(article.body)]
        self.assertNotIn(fake_dest, scanner_dests)
        local_rels = [rel for rel, _abs in article.local_images()]
        self.assertNotIn(fake_dest, local_rels)

    def test_double_backtick_span_inner_single_backtick_fake_image(self):
        body = ("``some ` text ![x](missing.png)``\n\n"
                "![real](images/real.png)")
        article = self._md(body)
        # renderer не выдаёт img src для fake image
        rendered = _render(article.body)
        self.assertNotIn('src="missing.png"', rendered)
        # scanner и local_images НЕ возвращают fake destination
        self._assert_fake_not_collected(article)
        # sync: fake не загружен; real распознан, preflight-нут и подставлен
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        body_html = self.created[0]["body"]
        self.assertNotIn('src="missing.png"', body_html)
        self.assertIn('src="https://site/media/real.png"', body_html)

    def test_multiline_code_span_fake_image(self):
        body = ("``начало\n![x](missing.png)\nпродолжение``\n\n"
                "![real](images/real.png)")
        article = self._md(body)
        rendered = _render(article.body)
        self.assertNotIn('src="missing.png"', rendered)
        self._assert_fake_not_collected(article)
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertNotIn('src="missing.png"', self.created[0]["body"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_real_image_after_code_span_rendered_and_replaced(self):
        body = ("``code ` span``\n\n"
                "![real](images/real.png)")
        article = self._md(body)
        rendered = _render(article.body)
        self.assertIn('src="images/real.png"', rendered)
        self._assert_fake_not_collected(article)
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])


# ==========================================================================
# Дефект 4 — balanced parentheses произвольной глубины + escaped parens
# ==========================================================================
class BalancedParenDepthTests(TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue9-4-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 806, "download_url": "https://site/media/photo.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 807, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _prepare(self, body, image_rel="images/photo(a(b)).png", image_bytes=None):
        img_path = os.path.join(self.dir, image_rel)
        os.makedirs(os.path.dirname(img_path), exist_ok=True)
        with open(img_path, "wb") as fh:
            fh.write(image_bytes or _png_bytes((54, 54, 54)))
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return img_path

    def test_two_level_parens_exact_destination_and_upload(self):
        body = "![photo](images/photo(a(b)).png)"
        img_path = self._prepare(body)
        article = Article(self.md_path)
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        self.assertEqual(dests, ["images/photo(a(b)).png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/photo(a(b)).png"])
        body_html = self.created[0]["body"]
        self.assertIn('src="https://site/media/photo.png"', body_html)

    def test_missing_nested_path_fails_closed(self):
        body = "![photo](images/photo(a(b)).png)"
        img_path = self._prepare(body)
        os.remove(img_path)
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(self.md_path, parent_id=1)
        self.assertIn("photo(a(b)).png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_three_level_parens(self):
        body = "![photo](images/photo(a(b(c))).png)"
        img_path = self._prepare(body, image_rel="images/photo(a(b(c))).png")
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/photo(a(b(c))).png"])

    def test_escaped_parens_decoded_to_renderer_url(self):
        """Python-Markdown раскрывает \\( → '(' в destination: scanner и
        filesystem resolution видят декодированный путь photo(1).png."""
        body = "![photo](images/photo\\(1\\).png)"
        img_path = self._prepare(body, image_rel="images/photo(1).png")
        article = Article(self.md_path)
        dests = [dest for _fs, _fe, _is, _ie, dest, _mode, _alt
                 in iter_image_destinations(article.body)]
        # scanner видит ДЕКОДИРОВАННЫЙ путь — как в renderer's src
        rendered = _render(article.body)
        self.assertIn("images/photo(1).png", rendered)
        self.assertEqual(dests, ["images/photo(1).png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/photo(1).png"])
        body_html = self.created[0]["body"]
        self.assertIn('src="https://site/media/photo.png"', body_html)
