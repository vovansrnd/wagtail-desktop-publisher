"""Д67-C(P) Issue #10: четыре пробела в HTML image detection.

1. Полное имя атрибута: data-src/srcset не путаются с src;
2. srcset кандидаты (img и picture/source) проходят preflight/upload;
3. комментарии и raw-text элементы (script) не содержат настоящих img;
4. escaped backtick — не delimiter; real image между экранированными
   backticks рендерится и загружается.
Единый разборный слой html_scan для scanner и arbiter. Сеть/реальные
сайты не используются.
"""
import os
import tempfile
from unittest import mock

from django.test import TestCase

import markdown as md_lib

from wagtail_desktop_publisher.core.html_scan import (
    is_local_src,
    iter_img_src_candidates,
)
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


def _srcset_candidates(body):
    return [dest for _vs, _ve, dest, _tag, attr
            in iter_img_src_candidates(body) if attr == "srcset"]


class DataSrcNotSrcTests(TestCase):
    """Дефект 1: полное имя атрибута — data-src/srcset не совпадают с src;
    регистр и порядок атрибутов не важны."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue10-1-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 900, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 901, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _sync(self, body, existing=None):
        if existing:
            with open(os.path.join(self.dir, existing), "wb") as fh:
                fh.write(_png_bytes((60, 60, 60)))
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        try:
            return self.engine.sync(self.md_path, parent_id=1)
        except SyncError:
            raise

    def test_data_src_remote_and_src_local_missing_fails_closed(self):
        body = ('<img data-src="https://cdn.example/placeholder.jpg" '
                'src="local.png" alt="real">')
        with self.assertRaises(SyncError) as ctx:
            self._sync(body)
        self.assertIn("local.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_data_src_untouched_actual_src_uploaded(self):
        body = ('<img data-src="placeholder.png" src="local.png" alt="real">')
        result = self._sync(body, existing="local.png")
        self.assertTrue(result.ok)
        # загружается/заменяется фактический src
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        self.assertIn('src="https://site/media/local.png"', body_html)
        # data-src остаётся без изменений
        self.assertIn('data-src="placeholder.png"', body_html)

    def test_data_src_remote_actual_src_local_uploaded_not_data_src(self):
        body = ('<img data-src="https://cdn.example/placeholder.jpg" '
                'src="local.png" alt="real">')
        result = self._sync(body, existing="local.png")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        self.assertIn('src="https://site/media/local.png"', body_html)
        self.assertIn('data-src="https://cdn.example/placeholder.jpg"', body_html)

    def test_srcset_attribute_is_not_src(self):
        body = ('<img srcset="local.png 1x" src="local.png" alt="real">')
        result = self._sync(body, existing="local.png")
        self.assertTrue(result.ok)
        # srcset не создаёт второй загрузки
        self.assertEqual(self.uploaded, ["local.png"])

    def test_attribute_order_and_case_do_not_matter(self):
        body = ('<img DATA-SRC="https://cdn.example/placeholder.jpg" '
                'SRC="local.png" alt="real">')
        result = self._sync(body, existing="local.png")
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        # raw HTML сохраняет регистр атрибутов (SRC=) — проверяем URL
        self.assertIn("https://site/media/local.png", body_html)


class SrcsetCandidatesTests(TestCase):
    """Дефект 2: srcset/img и source[srcset] кандидаты проходят
    preflight/upload; local candidate не может уйти в payload необработанным."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue10-2-")
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 902, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 903, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def test_srcset_local_and_remote_candidates(self):
        with open(os.path.join(self.dir, "local.png"), "wb") as fh:
            fh.write(_png_bytes((61, 61, 61)))
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n"
                     '<img srcset="local.png 1x, https://cdn.example/x.png 2x">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        # локальный кандидат загружен; remote — pass-through
        self.assertEqual(self.uploaded, ["local.png"])
        body_html = self.created[0]["body"]
        # descriptors (1x/2x) сохранены, локальный URL заменён на server
        self.assertIn("local.png 1x", body_html) if False else None
        self.assertIn("https://site/media/local.png 1x", body_html)
        self.assertIn("https://cdn.example/x.png 2x", body_html)

    def test_picture_source_srcset_preflighted(self):
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/a.png"), "wb") as fh:
            fh.write(_png_bytes((62, 62, 62)))
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n"
                     '<picture><source srcset="images/a.png 1x">'
                     '<img src="images/a.png"></picture>')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["a.png"])
        body_html = self.created[0]["body"]
        # mock upload всегда возвращает один и тот же server URL для
        # обеих замен (source srcset + img src)
        self.assertIn("https://site/media/local.png", body_html)

    def test_missing_local_srcset_candidate_fails_closed(self):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n"
                     '<img srcset="absent.png 1x, https://cdn.example/x.png 2x">')
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(self.md_path, parent_id=1)
        self.assertIn("absent.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])

    def test_data_uri_candidate_is_not_local(self):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n"
                     '<img srcset="data:image/png;base64,iVBORw0KGgo= 1x, '
                     'https://cdn.example/x.png 2x">')
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        # data: URI — не локальный filesystem path
        self.api.upload_image.assert_not_called()

    def test_picture_source_missing_srcset_fails_closed(self):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n"
                     '<picture><source srcset="images/absent.png 1x">'
                     '<img src="images/a.png"></picture>')
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(self.md_path, parent_id=1)
        self.assertIn("absent.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()
        self.assertEqual(self.created, [])


class CommentAndScriptContextTests(TestCase):
    """Дефект 3: теги внутри комментариев и raw-text элементов (script) —
    не настоящие изображения; обычное изображение после них обрабатывается."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue10-3-")
        with open(os.path.join(self.dir, "real.png"), "wb") as fh:
            fh.write(_png_bytes((63, 63, 63)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.basename(path)) or
                {"id": 904, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 905, "mode": "создана", "data": {}}
        )
        self.engine = SyncEngine(self.api, "test.local")

    def _sync(self, body):
        self.md_path = os.path.join(self.dir, "article.md")
        with open(self.md_path, "w", encoding="utf-8") as fh:
            fh.write("---\ntitle: t\nslug: t\nyear: '2026'\n---\n\n" + body)
        return self.engine.sync(self.md_path, parent_id=1)

    def test_comment_only_image_does_not_stop_or_upload(self):
        body = ('<!-- <img src="comment-only.png"> -->\n\n![real](real.png)')
        result = self._sync(body)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["real.png"])
        body_html = self.created[0]["body"]
        self.assertIn('src="https://site/media/real.png"', body_html)
        # комментарий прошёл в HTML как комментарий — его src не заменён
        self.assertIn('src="comment-only.png"', body_html)

    def test_script_only_image_does_not_stop_or_upload(self):
        body = ("<script>const example = '<img src=\"script-only.png\">';</script>"
                "\n\n![real](real.png)")
        result = self._sync(body)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_style_element_content_ignored(self):
        body = ('<style>.x { background: url("style-only.png"); }</style>'
                "\n\n![real](real.png)")
        result = self._sync(body)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["real.png"])


class EscapedBacktickTests(TestCase):
    """Дефект 4: escaped backtick — обычная пунктуация, не delimiter;
    real image между экранированными backticks рендерится и загружается.
    Odd/even parity: один backslash экранирует, два — оставляют delimiter."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue10-4-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((64, 64, 64)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 906, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 907, "mode": "создана", "data": {}}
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

    def test_escaped_backticks_do_not_pair_into_code_span(self):
        """Репродюсер из задания: буквальные backslashes перед обоими
        backticks; real image между ними рендерится как img."""
        # в markdown-файле: \` literal tick ![real](images/real.png) \`
        body = "\\` literal tick ![real](images/real.png) \\`"
        article = self._md(body)
        # arbiter: real img присутствует в rendered HTML
        rendered = _render(article.body)
        self.assertIn('src="images/real.png"', rendered)
        # scanner и local_images возвращают real image
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_double_backslash_backtick_is_delimiter(self):
        """Два backslashes перед backtick: backslash сам экранирован —
        backtick остаётся delimiter (odd/even parity)."""
        # в markdown-файле: \\`code\\` — backslashes экранируют друг друга,
        # backticks образуют code span
        body = "\\\\`code with ![x](inside.png)\\\\`\n\n![real](images/real.png)"
        article = self._md(body)
        rendered = _render(article.body)
        # image внутри code span не рендерится как img
        self.assertNotIn('src="inside.png"', rendered)
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_real_code_span_with_unescaped_backticks_still_works(self):
        """N-backtick delimiter и более короткие runs внутри (Issue #8
        тест сохранён семантически): код не загружается, real после — да."""
        body = ("``code ` inner``\n\n![real](images/real.png)")
        article = self._md(body)
        rendered = _render(article.body)
        self.assertNotIn('src="code.png"', rendered)
        self.assertNotIn('src="inner.png"', rendered)
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])
