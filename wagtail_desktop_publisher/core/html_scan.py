# core/html_scan.py — единый HTML-разбор для scanner'а и arbiter'а (Issue #10).
#
# Один разборный слой для source HTML и rendered HTML: оба этапа используют
# одни и те же функции — scanner и arbiter не могут разойтись из-за
# копирования regex. Понимает HTML5 attribute grammar (quoted double/
# single/unquoted values), комментарии и raw-text элементы (script/style/
# textarea/title), извлекает src и srcset-кандидаты img/source тегов,
# декодирует entities для filesystem lookup.
import re
from html import unescape

_TAG_NAME_RE = re.compile(r"<([a-zA-Z][^\s/>]*)")
_ATTR_NAME_RE = re.compile(r"[a-zA-Z_:][\w:.\-]*")
_ATTR_VALUE_RE = re.compile(
    r"""=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<uq>[^\s>]*))"""
)
_RAW_TEXT_ELEMENTS = {"script", "style", "textarea", "title"}

# схемные/серверные префиксы, которые не являются локальными путями
_REMOTE_PREFIXES = ("http://", "https://", "//", "data:", "/media/", "/static/")


def is_local_src(src):
    """True, если src трактуется как локальный filesystem path. Remote
    схемы (http/https/protocol-relative), data: URI и серверные /media/
    /static — не локальные (pass-through)."""
    stripped = src.strip()
    return not stripped.lower().startswith(_REMOTE_PREFIXES)


def non_tag_spans(text):
    """Спаны, внутри которых HTML-теги не являются настоящими: комментарии
    `<!-- … -->` и содержимое raw-text элементов (script/style/textarea/
    title). Теги внутри них не сканируются (Issue #10, дефект 3)."""
    spans = []
    lower = text.lower()
    i = 0
    n = len(text)
    while i < n:
        if lower.startswith("<!--", i):
            end = lower.find("-->", i + 4)
            end = n if end == -1 else end + 3
            spans.append((i, end))
            i = end
            continue
        if lower.startswith("<script", i) or lower.startswith("<style", i) \
                or lower.startswith("<textarea", i) or lower.startswith("<title", i):
            m = _TAG_NAME_RE.match(text, i)
            if m is None:
                i += 1
                continue
            tag = m.group(1).lower()
            gt = text.find(">", m.end())
            if gt == -1:
                break
            close = lower.find("</" + tag, gt)
            if close == -1:
                spans.append((i, n))
                break
            close_end = lower.find(">", close)
            end = n if close_end == -1 else close_end + 1
            spans.append((i, end))
            i = end
            continue
        i += 1
    return spans


def _in_spans(pos, spans):
    return any(s <= pos < e for s, e in spans)


def _iter_start_tags(text, wanted_names):
    """Yield (tag_name, tag_start, tag_end, attrs) для start-тегов вне
    comments/raw-text. attrs — список (name_lower, value_raw,
    value_start, value_end); value_start/value_end — span значения в
    исходном тексте (для позиционной замены)."""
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
        m = _TAG_NAME_RE.match(text, i)
        if m is None:
            i += 1
            continue
        tag_name = m.group(1).lower()
        if tag_name not in wanted_names:
            i += 1
            continue
        # парсинг атрибутов до '>' (кавычки уважаются)
        attrs = []
        j = m.end()
        broken = False
        while j < n:
            if text[j] == ">":
                break
            if text[j].isspace():
                j += 1
                continue
            am = _ATTR_NAME_RE.match(text, j)
            if am is None:
                if text[j] == "/" and j + 1 < n and text[j + 1] == ">":
                    j += 1
                    continue
                # не атрибут — мусорный символ; пропустить (не роняя парсер)
                j += 1
                continue
            name = am.group(0).lower()
            j = am.end()
            vm = _ATTR_VALUE_RE.match(text, j)
            if vm is None:
                attrs.append((name, "", j, j))
                continue
            j = vm.end()
            group = vm.lastgroup
            value_start = vm.start(group)
            value_end = vm.end(group)
            value = text[value_start:value_end]
            attrs.append((name, value, value_start, value_end))
        else:
            broken = True
        if broken:
            i += 1
            continue
        if j >= n:
            i = n
            continue
        tag_end = j + 1
        yield tag_name, i, tag_end, attrs
        i = tag_end


def parse_srcset(value):
    """Кандидаты srcset: [(url, start, end, is_remote)] — span'ы в ИСХОДНОМ
    значении атрибута. Разбиение по запятым (как в HTML srcset parser:
    URL заканчивается на whitespace или запятую). data: URI содержит
    запятые — фрагмент-продолжение сразу после data:-кандидата помечается
    remote-continuation (неоднозначная форма, не filesystem path)."""
    candidates = []
    pos = 0
    n = len(value)
    prev_started_with_data = False
    while pos <= n:
        comma = value.find(",", pos)
        part = value[pos:] if comma == -1 else value[pos:comma]
        stripped = part.lstrip()
        offset = pos + (len(part) - len(stripped))
        url = None
        start = end = None
        if stripped:
            url_end = len(stripped)
            for k, ch in enumerate(stripped):
                if ch.isspace():
                    url_end = k
                    break
            url = stripped[:url_end]
            if url:
                start = offset
                end = offset + url_end
        is_remote = False
        if url:
            if prev_started_with_data:
                # продолжение data: URI, разрезанного внутренней запятой
                is_remote = True
            if url.lower().startswith("data:"):
                is_remote = True
            candidates.append((url, start, end, is_remote))
            prev_started_with_data = url.lower().startswith("data:")
        if comma == -1:
            break
        pos = comma + 1
    return candidates


def iter_img_src_candidates(text):
    """Единый разборный слой (scanner и arbiter): yield
    (value_start, value_end, dest) для каждого локального и remote
    image-источника:
    - <img src="...">
    - <img srcset="cand1, cand2"> — по кандидату
    - <source srcset="..."> — по кандидату
    Remote/http(s)/protocol-relative/data:/media/static кандидаты
    возвращаются тоже (arbiter решает pass-through), но помечены
    is_local=False через is_local_src()."""
    wanted = {"img", "source"}
    for tag_name, _tag_start, tag_end, attrs in _iter_start_tags(text, wanted):
        for name, value, v_start, v_end in attrs:
            if name == "src" and tag_name == "img":
                # флаг — is_remote: src локален ⇔ не remote
                yield v_start, v_end, value, tag_name, "src", not is_local_src(value)
            elif name == "srcset":
                for url, c_start, c_end, is_remote in parse_srcset(value):
                    yield (v_start + c_start, v_start + c_end, url, tag_name,
                           "srcset", is_remote or not is_local_src(url))
