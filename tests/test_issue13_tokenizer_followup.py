"""Д67-C(P) Issue #13: HTML tokenizer follow-up — три дефекта.

1. Закрывающие теги потребляются ЦЕЛИКОМ: end tag с атрибутами — parse
   error по HTML5, но токен потребляется целиком (quoted значения
   уважаются); закрывающий тег с атрибутами закрывает raw-text/template
   контекст ('</script foo="bar">' закрывает script); содержимое quoted
   attr значений внутри end tag не является настоящим HTML и не
   сканируется.
2. Trailing solidus на не-void HTML элементах игнорируется парсером:
   <template/>, <script/>, <style/> НЕ самозакрыты — элемент остаётся
   открытым (inert/raw-text контекст продолжается до валидного
   закрывающего тега).
3. srcset разбирается ПОСЛЕ entity decoding: декодированное значение
   подаётся в srcset tokenizer (как в браузерном HTML tokenizer); entity
   может менять границы URL/descriptor; offset mapping возвращает raw
   позиции для позиционной замены.

Каждый репродюсер покрыт case-insensitive/tag/source вариантами.
"""
import os
import tempfile
from unittest import mock

from django.test import TestCase

from wagtail_desktop_publisher.core.sync import (
    Article,
    SyncEngine,
    WagtailAPI,
    iter_image_destinations,
)

from tests.test_sync_hardening import _png_bytes


class EndTagTokenConsumptionTests(TestCase):
    """Дефект 1: end tag с атрибутами потребляется ЦЕЛИКОМ."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue13-1-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((90, 90, 90)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 940, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 941, "mode": "создана", "data": {}}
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

    def test_end_tag_quoted_attr_md_token_not_scanned(self):
        """Markdown-токен (`![x](fake-endtag.png)`) внутри quoted attr
        значения end tag — не настоящий image-токен: не сканируется,
        sync проходит. Body в raw-HTML блоке (python-markdown передаёт
        строку verbatim). `>` внутри quoted value НЕ используется:
        python-markdown завершает свой тег по первому `>` и отбрасывает
        остаток строки — в отрендеренной форме закрывающая кавычка
        теряется, и HTML-токенизатор законно поглощает последующий
        <img> в атрибуты end tag (браузерное поведение) — arbiter тогда
        не видит изображение и sync не загружает его."""
        article = self._md(
            '<div class="outer">\n'
            '</div data-note="fake ![x](fake-endtag.png) text">\n'
            "</div>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        local = [rel for rel, _abs in article.local_images()]
        self.assertEqual(local, ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_end_tag_gt_in_single_quoted_value(self):
        """`>` внутри single-quoted значения end tag не завершает токен."""
        article = self._md(
            "</div data-note='a > b <img src=\"fake-single.png\">'>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_end_tag_case_insensitive(self):
        """case-insensitive variant: `</DIV DATA-NOTE="…">`."""
        article = self._md(
            '</DIV DATA-NOTE="<img src=\'fake-upper.png\'>">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])

    def test_script_close_with_attrs_closes_rawtext(self):
        """Репродюсер Issue #13: `</script foo="bar">` закрывает raw-text
        (end tag token с атрибутами потребляется целиком); изображение
        после script обрабатывается."""
        article = self._md(
            '<script>var x = 1;</script foo="bar">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_called_once()
        self.assertEqual(self.uploaded, ["images/real.png"])
        self.assertIn('src="https://site/media/real.png"', self.created[0]["body"])

    def test_script_close_attrs_gt_inside_value(self):
        """`>` внутри quoted значения закрывающего тега не завершает
        токен — закрывающим является последний `>` после кавычки."""
        article = self._md(
            '<script>var x = 1;</script data-end="a > b">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])

    def test_style_close_attrs_case_insensitive(self):
        """case-insensitive variant: `<STYLE>…</STYLE DATA-TYPE="…">`."""
        article = self._md(
            '<STYLE>body { color: red; }</STYLE DATA-TYPE="inline">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_textarea_close_attrs(self):
        article = self._md(
            '<textarea>content</textarea rows="2" cols="3">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])

    def test_template_close_with_attrs(self):
        """template variant: `</template data-mode="inert">` закрывает
        inert-контекст; изображение после template обрабатывается."""
        article = self._md(
            "<template>\n"
            '<img src="inside-template.png">\n'
            '</template data-mode="inert">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_end_tag_attrs_inside_template_not_close(self):
        """`</div data-note="</template>">` внутри template — токен
        потреблён целиком, `</template>` внутри кавычек НЕ закрывает
        inert-контекст."""
        article = self._md(
            "<template>\n"
            '</div data-note="</template>">\n'
            '<img src="still-inside.png">\n'
            "</template>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])

    def test_scripty_prefix_name_does_not_close(self):
        """Control: `</scripty foo="x">` — другое имя тега, НЕ закрывает
        script (raw-text продолжается до EOF — HTML-семантика)."""
        article = self._md(
            '<script>var x = 1;</scripty foo="x">\n\n'
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), [])


class TrailingSolidusTests(TestCase):
    """Дефект 2: trailing solidus на не-void элементах игнорируется
    парсером — элемент остаётся открытым."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue13-2-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/real.png"), "wb") as fh:
            fh.write(_png_bytes((91, 91, 91)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 950, "download_url": "https://site/media/real.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 951, "mode": "создана", "data": {}}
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

    def test_template_solidus_not_self_closing(self):
        """Репродюсер Issue #13: `<template/>` НЕ самозакрыт — содержимое
        до валидного `</template>` остаётся inert."""
        article = self._md(
            "<template/>\n"
            '<img src="after-solidus.png">\n'
            "</template>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_script_solidus_not_self_closing(self):
        """`<script/>` НЕ самозакрыт — содержимое до `</script>` является
        raw-text; fake img внутри не сканируется."""
        article = self._md(
            "<script/>var s = '<img src=\"fake-solidus.png\">';</script>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_style_solidus_not_self_closing(self):
        article = self._md(
            "<style/>body { background: url(fake-style.png); }</style>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])

    def test_solidus_uppercase_variants(self):
        """case-insensitive variant: `<TEMPLATE/>…</TEMPLATE>`."""
        article = self._md(
            "<TEMPLATE/>\n"
            '<img src="fake-upper-template.png">\n'
            "</TEMPLATE>\n\n"
            "![real](images/real.png)"
        )
        self.assertEqual(self._dests(article), ["images/real.png"])

    def test_void_img_solidus_still_processed(self):
        """Control: void element (img) с trailing solidus — обычный тег,
        изображение обрабатывается как прежде."""
        article = self._md('<img src="images/real.png"/>\n')
        self.assertEqual(self._dests(article), ["images/real.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/real.png"])

    def test_br_solidus_opens_nothing(self):
        """Control: `<br/>` не открывает raw-text/template контекст."""
        article = self._md("<br/>\n\n![real](images/real.png)")
        self.assertEqual(self._dests(article), ["images/real.png"])


class SrcsetAfterEntityDecodeTests(TestCase):
    """Дефект 3: srcset разбирается ПОСЛЕ entity decoding."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wdp-issue13-3-")
        os.makedirs(os.path.join(self.dir, "images"), exist_ok=True)
        with open(os.path.join(self.dir, "images/local.png"), "wb") as fh:
            fh.write(_png_bytes((92, 92, 92)))
        self.api = WagtailAPI("https://example.invalid/api/v3", "test-token")
        self.uploaded = []
        self.api.upload_image = mock.Mock(
            side_effect=lambda path, year, slug, title: (
                self.uploaded.append(os.path.relpath(path, self.dir)) or
                {"id": 960, "download_url": "https://site/media/local.png"}
            )
        )
        self.created = []
        self.api.create_page = lambda payload, page_type, parent_id, publish: (
            self.created.append(payload) or {"id": 961, "mode": "создана", "data": {}}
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

    def test_entity_space_creates_url_descriptor_boundary(self):
        """Репродюсер Issue #13: entity может менять границы URL/descriptor
        — `&#32;` декодируется в whitespace ПОСЛЕ которого отделяется
        descriptor; разбор raw значения дал бы один URL-кандидат."""
        article = self._md(
            '<img srcset="images/local.png&#32;1x, '
            'https://cdn.example/x.png 2x">'
        )
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
        body_html = self.created[0]["body"]
        # заменён декодированный кандидат; raw `&#32;` сохранён —
        # рендерится браузером как whitespace перед descriptor
        self.assertIn("https://site/media/local.png&#32;1x", body_html)
        self.assertIn("https://cdn.example/x.png 2x", body_html)

    def test_entity_encoded_remote_on_source_tag(self):
        """tag/source variant: `<source srcset=…>` с entity-encoded
        remote кандидатом (pass-through) и локальным (загружен)."""
        article = self._md(
            "<picture>\n"
            '<source srcset="ht&#116;ps://cdn.example/x.png 1x, '
            'images/local.png 2x">\n'
            "</picture>"
        )
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
        body_html = self.created[0]["body"]
        self.assertIn("ht&#116;ps://cdn.example/x.png 1x", body_html)
        self.assertIn("https://site/media/local.png 2x", body_html)

    def test_entity_inside_local_candidate_replacement_span(self):
        """Entity ВНУТРИ локального кандидата: raw span покрывает encoded
        форму целиком — позиционная замена не оставляет фрагментов."""
        article = self._md(
            '<img srcset="images/local&#46;png 1x, '
            'https://cdn.example/x.png 2x">'
        )
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
        body_html = self.created[0]["body"]
        self.assertNotIn("&#46;", body_html)
        self.assertIn("https://site/media/local.png 1x", body_html)

    def test_srcset_attr_case_insensitive(self):
        """case-insensitive attr variant: `SRCSET`."""
        article = self._md('<img SRCSET="images/local.png 1x">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
        self.assertIn("https://site/media/local.png", self.created[0]["body"])

    def test_img_tag_case_insensitive(self):
        """case-insensitive tag variant: `<IMG SRCSET=…>`."""
        article = self._md('<IMG SRCSET="images/local.png 1x">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])

    def test_data_uri_multi_comma_then_entity_local(self):
        """Комбинированный случай: data: URI с несколькими запятыми —
        один remote candidate; локальный кандидат с entity загружен."""
        article = self._md(
            '<img srcset="data:text/plain,one,two 1x, '
            'images/local&#46;png 2x">'
        )
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
        body_html = self.created[0]["body"]
        self.assertIn("data:text/plain,one,two 1x", body_html)
        self.assertIn("https://site/media/local.png 2x", body_html)

    def test_url_with_internal_comma_single_candidate(self):
        """Acceptance Issue #13: запятая ВНУТРИ URL не разбивает кандидата
        — `images/a,b.png 1x` это ОДИН локальный кандидат (фиктивные
        `images/a` / `b.png` не порождаются); файл a,b.png загружается."""
        with open(os.path.join(self.dir, "images/a,b.png"), "wb") as fh:
            fh.write(_png_bytes((93, 93, 93)))
        article = self._md(
            '<img srcset="images/a,b.png 1x, https://cdn.example/x.png 2x">')
        self.assertEqual(self._dests(article), ["images/a,b.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/a,b.png"])

    def test_trailing_comma_url_without_descriptor(self):
        """Trailing запятая URL снимается (кандидат без descriptor'ов):
        `images/local.png, images/second.png` — ДВА локальных кандидата,
        оба загружены; спан первого исключает запятую — разделитель
        сохранён в payload."""
        with open(os.path.join(self.dir, "images/second.png"), "wb") as fh:
            fh.write(_png_bytes((94, 94, 94)))
        article = self._md('<img srcset="images/local.png, images/second.png">')
        self.assertEqual(self._dests(article),
                         ["images/local.png", "images/second.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded,
                         ["images/local.png", "images/second.png"])
        body_html = self.created[0]["body"]
        self.assertIn("https://site/media/local.png,", body_html)

    def test_invalid_descriptor_candidate_dropped(self):
        """Descriptor parser: недопустимый descriptor ('junk') — кандидат
        отбрасывается (браузер не загружает URL); scanner и arbiter
        согласованы (одна функция разбора), sync проходит без загрузки."""
        article = self._md('<img srcset="images/local.png 1x junk">')
        self.assertEqual(self._dests(article), [])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.api.upload_image.assert_not_called()

    def test_float_descriptor_candidate_kept(self):
        """Валидный floating-point descriptor (1.5x) — кандидат
        обрабатывается как прежде."""
        article = self._md('<img srcset="images/local.png 1.5x">')
        self.assertEqual(self._dests(article), ["images/local.png"])
        result = self.engine.sync(self.md_path, parent_id=1)
        self.assertTrue(result.ok)
        self.assertEqual(self.uploaded, ["images/local.png"])
