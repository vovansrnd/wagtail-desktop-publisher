"""Д67-C(P) Issue #14: HTML parser follow-up — три дефекта.

1. Character references без завершающего semicolon: numeric decimal/hex
   без ';' и legacy named без ';' (longest match по таблице) декодируются
   в attribute-value state; attribute ambiguity rule — semicolonless
   reference, за которым следует '=' или ASCII alnum, НЕ декодируется
   (consumed chars сбрасываются литералом). Offset mapping сохранён.
2. srcset descriptor validator по WHATWG: valid non-negative integer —
   одна или более ASCII digits (leading zeros допустимы, числовое
   значение проверяется отдельно: 0 — error); valid floating-point —
   optional '-' (не '+'), цифры по обе стороны точки при её наличии,
   optional exponent со своим +/-; повторный 'h' descriptor — error
   (future-compat-h уже задан).
3. End-tag attribute tokenizer со state transitions: кавычка открывает
   quoted value ТОЛЬКО в позиции before-attribute-value; внутри unquoted
   значения кавычка — часть значения (parse error), токен завершается на
   первом '>' — следующий start tag не поглощается.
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


class SemicolonlessEntityTests(TestCase):
    """Дефект 1: character references без ';' и attribute ambiguity rule."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue14-1-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/local.png"), "wb") as fh:
            fh.write(_png_bytes((95, 95, 95)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 970, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 971, "mode": "создана", "data": {}}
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

    def test_numeric_semicolonless_space_in_srcset(self):
        """Репродюсер Issue #14: `&#32` без ';' декодируется в пробел —
        URL/descriptor границы браузерные; файл загружен; raw entity
        сохранён в payload (offset mapping: спан кандидата исключает
        entity)."""
        article = self._md('<img srcset="images/local.png&#32 1x">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
        body_html = self.created[0]["body"]
        self.assertIn("https://site/media/local.png&#32 1x", body_html)

    def test_numeric_semicolonless_ambiguity_stays_literal(self):
        """Attribute ambiguity rule: `&#32x` (за ref следует alnum) НЕ
        декодируется — decoded путь литеральный; файла нет → sync
        fail closed (никакой частичной загрузки)."""
        article = self._md('<img src="images&#32x.png">')
        self.assertEqual(self._dests(article), ["images&#32x.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images&#32x.png"])
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(self.md_path, parent_id=1)
        self.assertIn("images&#32x.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()

    def test_legacy_named_semicolonless_amp(self):
        """Репродюсер Issue #14: `&amp` без ';' (декодируется — за ref
        следует '.', не alnum/'=') → decoded путь `images/a&.png`
        проходит preflight/upload."""
        with open(os.path.join(self.dir, "images/a&.png"), "wb") as fh:
            fh.write(_png_bytes((96, 96, 96)))
        article = self._md('<img src="images/a&amp.png">')
        self.assertEqual(self._dests(article), ["images/a&.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/a&.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/a&.png"])
        self.assertIn('src="https://site/media/local.png"',
                      self.created[0]["body"])

    def test_legacy_named_ambiguity_stays_literal(self):
        """`&ampx` (за legacy ref следует alnum) НЕ декодируется —
        литеральный путь; файла нет → sync fail closed."""
        article = self._md('<img src="images/a&ampx.png">')
        self.assertEqual(self._dests(article), ["images/a&ampx.png"])
        with self.assertRaises(SyncError) as ctx:
            self.engine.sync(self.md_path, parent_id=1)
        self.assertIn("images/a&ampx.png", str(ctx.exception))
        self.api.upload_image.assert_not_called()

    def test_hex_semicolonless_decodes(self):
        """`&#x2F` без ';' декодируется в '/' — decoded локальный путь
        проходит preflight/upload."""
        article = self._md('<img src="images&#x2F;local.png">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])

    def test_uppercase_hex_semicolonless(self):
        """case-insensitive variant: `&#X2F` (uppercase X) декодируется."""
        article = self._md('<img src="images&#X2F;local.png">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])


class DescriptorValidationTests(TestCase):
    """Дефект 2: descriptor validator по WHATWG (leading zeros, float
    синтаксис, дубликат 'h')."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue14-2-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/local.png"), "wb") as fh:
            fh.write(_png_bytes((97, 97, 97)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 980, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 981, "mode": "создана", "data": {}}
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

    def test_leading_zero_width_valid(self):
        """Репродюсер Issue #14: `001w` — валидный descriptor (leading
        zeros допустимы, значение 1); кандидат preflight/upload'ится."""
        article = self._md('<img srcset="images/local.png 001w">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])

    def test_zero_width_invalid(self):
        """Числовое значение проверяется отдельно: `000w` — значение 0 —
        error; кандидат отброшен (браузер не загружает URL)."""
        article = self._md('<img srcset="images/local.png 000w">')
        self.assertEqual(self._dests(article), [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()

    def test_plus_sign_density_invalid(self):
        """Репродюсер Issue #14: `+1.5x` — leading '+' невалиден в valid
        floating-point (только optional '-'); кандидат отброшен."""
        article = self._md('<img srcset="images/local.png +1.5x">')
        self.assertEqual(self._dests(article), [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()

    def test_trailing_point_float_invalid(self):
        """Репродюсер Issue #14: `1.x` — после точки должна быть хотя бы
        одна цифра; кандидат отброшен."""
        article = self._md('<img srcset="images/local.png 1.x">')
        self.assertEqual(self._dests(article), [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()

    def test_repeated_h_descriptor_invalid(self):
        """Репродюсер Issue #14: `1h 2h 100w` — повторный 'h' (future-
        compat-h уже задан) — error; кандидат отброшен."""
        article = self._md('<img srcset="images/local.png 1h 2h 100w">')
        self.assertEqual(self._dests(article), [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()

    def test_w_then_h_valid(self):
        """Control: `100w 1h` — валидная комбинация (w, затем h; финальная
        проверка: future-h + width заданы); кандидат обрабатывается."""
        article = self._md('<img srcset="images/local.png 100w 1h">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])

    def test_exponent_density_valid(self):
        """Control: `1e+2x` — optional exponent со своим '+' валиден;
        кандидат обрабатывается."""
        article = self._md('<img srcset="images/local.png 1e+2x">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])

    def test_h_without_w_invalid(self):
        """Финальная проверка: future-compat-h без width — error."""
        article = self._md('<img srcset="images/local.png 1h">')
        self.assertEqual(self._dests(article), [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()


class EndTagAttributeStatesTests(TestCase):
    """Дефект 3: quote в unquoted end-tag attribute value — часть
    значения; токен завершается на первом '>'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue14-3-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((98, 98, 98)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 990, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 991, "mode": "создана", "data": {}}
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

    def test_quote_in_unquoted_value_ends_token_at_first_gt(self):
        """Репродюсер Issue #14: `</div data-note=abc"def>` — кавычка
        внутри unquoted значения — часть значения (parse error); токен
        завершается на первом '>' — следующий настоящий <img> НЕ
        поглощается и проходит preflight/upload."""
        article = self._md(
            '</div data-note=abc"def><img src="images/real.png">')
        self.assertEqual(self._dests(article), ["images/real.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_called_once()
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"',
                      self.created[0]["body"])

    def test_single_quote_in_unquoted_value(self):
        """Single-quote вариант: `</div data-note=abc'def>` — токен
        завершается на первом '>'; следующий img обрабатывается."""
        article = self._md(
            "</div data-note=abc'def><img src=\"images/real.png\">")
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_case_insensitive_variant(self):
        """case-insensitive/tag variant: `</DIV …><IMG SRC="…">`."""
        article = self._md(
            '</DIV data-note=abc"def><IMG SRC="images/real.png">')
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_junk_after_quoted_value_reconsumed(self):
        """after-attribute-value (quoted): прочий символ — parse error,
        reconsume в before attribute name — токен продолжается
        корректно и завершается на '>' после 'b'."""
        article = self._md(
            '</div data-note="a"b><img src="images/real.png">')
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_solidus_after_quoted_value(self):
        """`</div data-note="a"/>` — '/' после quoted значения →
        self-closing state → '>' завершает токен; следующий img
        обрабатывается."""
        article = self._md(
            '</div data-note="a"/><img src="images/real.png">')
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_quoted_value_with_gt_still_consumed_fully(self):
        """Control (регрессия Issue #13): quoted value с '>' внутри
        потребляется целиком — токен завершается на '>' ПОСЛЕ кавычки."""
        article = self._md(
            '</div data-note="a > b"><img src="images/real.png">')
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])
