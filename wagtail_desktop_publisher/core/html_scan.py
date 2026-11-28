# core/html_scan.py — единый разборный слой HTML для scanner'а и arbiter'а
# (Issue #10/#11): последовательная HTML-токенизация всех тегов (не поиск
# подстрок), комментарии, raw-text элементы, inert template, HTML5
# attribute grammar (quoted double/single/unquoted), entity decoding,
# srcset tokenizer по HTML-алгоритму. Scanner и arbiter используют одни и
# те же функции — расхождение из-за копий regex невозможно.
import re
from html import unescape

_TAG_NAME_RE = re.compile(r"<([a-zA-Z][^\s/>]*)")
_ATTR_NAME_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:.\-]*")
_WS_RE = re.compile(r"[ \t\n\r\f]+")
_RAW_TEXT_ELEMENTS = {"script", "style", "textarea", "title"}
_PUNCT_ESC_RE = re.compile(r"\\([!-/:-@\[-`{-~])")

# схемные/серверные префиксы, которые не являются локальными путями
_REMOTE_PREFIXES = ("http://", "https://", "//", "data:", "/media/", "/static/")
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")


def _unescape_dest(dest_raw):
    """Раскрывает backslash-escapes в markdown destination: renderer видит
    декодированный URL, filesystem resolution использует тот же путь."""
    return _PUNCT_ESC_RE.sub(r"\1", dest_raw)


def is_local_src(src):
    """True, если src трактуется как локальный filesystem path. Явная
    схема (http/https/data/ftp/mailto/…), protocol-relative `//` и
    серверные /media/, /static/ — не локальные (pass-through)."""
    stripped = src.strip()
    if _SCHEME_RE.match(stripped):
        return False
    return not stripped.startswith(_REMOTE_PREFIXES)


def non_tag_spans(text):
    """Спаны, внутри которых HTML-теги не являются настоящими: комментарии
    `<!-- … -->`, содержимое raw-text элементов (script/style/textarea/
    title) и inert содержимое template (с учётом вложенности).

    Issue #12: opening tag потребляется ЦЕЛИКОМ через _parse_start_tag
    (quoted attr values уважаются) до начала поиска закрывающего тега;
    template close ищется контекстным сканером _scan_template_close(),
    который учитывает комментарии, quoted attrs, raw-text и nested
    template — текстовые совпадения в комментариях/атрибутах не
    закрывают контекст."""
    spans = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            end = n if end == -1 else end + 3
            spans.append((i, end))
            i = end
            continue
        if text.startswith("</", i):
            m = re.match(r"</[a-zA-Z][^>\s]*\s*>?", text[i:], re.I)
            if m:
                i += m.end()
                continue
            i += 1
            continue
        if text[i] != "<":
            i += 1
            continue
        parsed = _parse_start_tag(text, i)
        if parsed is None:
            i += 1
            continue
        name = parsed["name"]
        tag_end = parsed["end"]
        self_closing = text[tag_end - 2:tag_end] == "/>"
        if name in _RAW_TEXT_ELEMENTS and not self_closing:
            # raw-text (Issue #12): opening tag потреблен ЦЕЛИКОМ через
            # _parse_start_tag (quoted attrs уважены — '</script>' внутри
            # data-note не завершает тег); закрывающий тег ищется только
            # ПОСЛЕ полного opening tag
            close = re.search(r"</" + name + r"\s*>", text[tag_end:], re.I)
            end = (tag_end + close.end()) if close else n
            spans.append((i, end))
            i = end
            continue
        if name == "template" and not self_closing:
            inner_end = _scan_template_close(text, tag_end)
            spans.append((i, inner_end))
            i = inner_end
            continue
        # ordinary start tag — потреблен целиком (quoted attrs уважены)
        i = tag_end
        continue
    return spans


def _scan_template_close(text, pos):
    """Контекстный сканер для поиска закрывающего </template> из pos
    (после полного opening tag). Учитывает: комментарии, quoted attribute
    values (opening tag потребляется целиком до входа в содержимое),
    raw-text элементы (script/style пропускают содержимое), вложенные
    template. '</template>' в комментарии или в quoted атрибуте не
    закрывает inert-контекст. Возвращает позицию после закрывающего
    </template> (или n при незакрытом шаблоне)."""
    depth = 1
    i = pos
    n = len(text)
    while i < n and depth > 0:
        if text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            i = n if end == -1 else end + 3
            continue
        if text.startswith("</", i):
            m = re.match(r"</([a-zA-Z][^>\s]*)\s*>?", text[i:], re.I)
            if m:
                tag = m.group(1).lower()
                if tag == "template":
                    depth -= 1
                    if depth == 0:
                        return i + m.end()
                i += m.end()
                continue
            i += 1
            continue
        if text[i] != "<":
            i += 1
            continue
        parsed = _parse_start_tag(text, i)
        if parsed is None:
            i += 1
            continue
        name = parsed["name"]
        tag_end = parsed["end"]
        self_closing = text[tag_end - 2:tag_end] == "/>"
        if name == "template" and not self_closing:
            depth += 1
            i = tag_end
            continue
        if name in _RAW_TEXT_ELEMENTS and not self_closing:
            # raw-text внутри template: пропустить содержимое до
            # закрывающего (только ВАЛИДНЫЙ закрывающий тег)
            close = re.search(r"</" + name + r"\s*>", text[tag_end:], re.I)
            i = (tag_end + close.end()) if close else n
            continue
        # ordinary tag — потреблен целиком (quoted attrs уважены)
        i = tag_end
    return n


def _parse_start_tag(text, i):
    """Разбор start tag в text[i:] ('<name …'). Возвращает dict с name,
    attrs ([(name_lower, value_raw, v_start, v_end)]) и end (индекс после
    '>'), или None, если это не валидный start tag. Поддерживает '>'
    внутри quoted значений, single/double/unquoted values и '/>'."""
    n = len(text)
    m = _TAG_NAME_RE.match(text, i)
    if m is None:
        return None
    name = m.group(1).lower()
    j = m.end()
    attrs = []
    while j < n:
        if text[j] == ">":
            return {"name": name, "attrs": attrs, "end": j + 1}
        if text[j] == "/" and j + 1 < n and text[j + 1] == ">":
            return {"name": name, "attrs": attrs, "end": j + 2}
        if text[j].isspace():
            j += 1
            continue
        am = _ATTR_NAME_RE.match(text, j)
        if am is None:
            return None
        attr_name = am.group(0).lower()
        j = am.end()
        k = j
        while k < n and text[k] in " \t\n\r\f":
            k += 1
        if k < n and text[k] == "=":
            k += 1
            while k < n and text[k] in " \t\n\r\f":
                k += 1
            if k < n and text[k] in "\"'":
                quote = text[k]
                q_end = text.find(quote, k + 1)
                if q_end == -1:
                    return None
                attrs.append((attr_name, text[k + 1:q_end], k + 1, q_end))
                j = q_end + 1
            else:
                vs = k
                while k < n and text[k] not in " \t\n\r\f>":
                    k += 1
                attrs.append((attr_name, text[vs:k], vs, k))
                j = k
        else:
            attrs.append((attr_name, "", j, j))
    return None


def iter_img_tag_attrs(text):
    """Yield (attr_name_lower, value_raw, value_start, value_end, tag_name)
    для src/srcset атрибутов img/source тегов ВНЕ comments/raw-text/
    template. value_raw — исходная закодированная форма; decoded значение
    получается через html.unescape вызывающей стороной. Один разборный
    слой для scanner'а и arbiter'а."""
    skipped = non_tag_spans(text)
    lower = text.lower()
    n = len(text)
    i = 0
    while i < n:
        if any(s <= i < e for s, e in skipped):
            s, e = next((s, e) for s, e in skipped if s <= i < e)
            i = e
            continue
        if lower[i] != "<" or lower.startswith("</", i) or lower.startswith("<!--", i):
            i += 1
            continue
        parsed = _parse_start_tag(text, i)
        if parsed is None:
            i += 1
            continue
        tag_name = parsed["name"]
        if tag_name in ("img", "source"):
            for attr_name, value_raw, v_start, v_end in parsed["attrs"]:
                if attr_name in ("src", "srcset"):
                    yield attr_name, value_raw, v_start, v_end, tag_name
        i = parsed["end"]


def parse_srcset(value):
    """srcset tokenizer по HTML-алгоритму: URL кандидата заканчивается на
    whitespace; для кандидатов, начинающихся с `data:`, запятые ВНУТРИ
    URL принадлежат URI (URL заканчивается на whitespace). Возвращает
    [(url, start, end, is_remote)] — span'ы в ИСХОДНОМ значении атрибута;
    is_remote: data: URI (включая multi-comma), явная схема,
    protocol-relative, /media/, /static/."""
    candidates = []
    i = 0
    n = len(value)
    while i < n:
        while i < n and (value[i].isspace() or value[i] == ","):
            i += 1
        if i >= n:
            break
        start = i
        is_data = value.startswith("data:", i)
        if is_data:
            # data: URI — запятые внутри URL; URL заканчивается на whitespace
            while i < n and not value[i].isspace():
                i += 1
        else:
            while i < n and not value[i].isspace() and value[i] != ",":
                i += 1
        url = value[start:i]
        if url:
            is_remote = is_data
            candidates.append((url, start, i, is_remote))
        else:
            break
        # пропустить descriptor (width/pixel density) до запятой:
        # descriptors отделяются whitespace, сами содержат только не-запятые
        while i < n and value[i] != ",":
            i += 1
    return candidates


def unescape_src(value):
    """Декодирует HTML character references в значении URL-атрибута
    (ровно один уровень: encoded форма в HTML, decoded — filesystem
    path, который рендерит браузер)."""
    return unescape(value)


def iter_img_src_candidates(text):
    """Compat-слой поверх iter_img_tag_attrs: yield
    (value_start, value_end, value_decoded, tag_name, attr_name, is_remote)
    для src/srcset атрибутов img/source. value_decoded — HTML entity
    decoded форма ( Issue #12: scheme classification выполняется на
    decoded URL, raw offsets сохранены для позиционной замены).
    is_remote: data:/явная схема/protocol-relative/media/static."""
    for attr_name, value_raw, v_start, v_end, tag_name in iter_img_tag_attrs(text):
        if attr_name == "src":
            decoded = unescape(value_raw)
            yield v_start, v_end, decoded, tag_name, attr_name, not is_local_src(decoded)
        else:  # srcset
            for url, c_start, c_end, is_data in parse_srcset(value_raw):
                decoded_url = unescape(url)
                is_remote = is_data or not is_local_src(decoded_url)
                yield v_start + c_start, v_start + c_end, decoded_url, tag_name, attr_name, is_remote


def html_tag_spans(text):
    """Спаны ВСЕХ start tags (любое имя) вне comments/raw-text/template.
    Используется для исключения image-токенов внутри значений атрибутов
    HTML-тегов (Issue #11, дефект 1: fake `<img>` внутри значения
    атрибута другого тега не является настоящим изображением)."""
    spans = []
    skipped = non_tag_spans(text)
    lower = text.lower()
    n = len(text)
    i = 0
    while i < n:
        if any(s <= i < e for s, e in skipped):
            s, e = next((s, e) for s, e in skipped if s <= i < e)
            i = e
            continue
        if lower[i] != "<" or lower.startswith("</", i) or lower.startswith("<!--", i):
            i += 1
            continue
        parsed = _parse_start_tag(text, i)
        if parsed is None:
            i += 1
            continue
        spans.append((i, parsed["end"]))
        i = parsed["end"]
    return spans
