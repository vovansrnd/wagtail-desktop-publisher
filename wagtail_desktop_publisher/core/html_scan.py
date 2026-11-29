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


from html.entities import html5 as _HTML5_ENTITIES

_CHARREF_FULL_RE = re.compile(r"&([a-zA-Z][a-zA-Z0-9]*);")
_CHARREF_NAME_RE = re.compile(r"&([a-zA-Z][a-zA-Z0-9]*)")
_CHARREF_NUM_RE = re.compile(r"&#(?:[0-9]+|[xX][0-9a-fA-F]+);?")


def _match_charref(text, i):
    """Character reference match в attribute-value state по HTML
    tokenizer'у (Issue #14, дефект 1). Возвращает (ref, end) — строку
    reference и позицию после неё, или None, если reference нет:
    - '&#' + decimal/hex digits + опциональный ';' (numeric без ';'
      допускается — missing-semicolon parse error не отменяет decode);
    - '&' + name + ';' — полная форма (name+';' в таблице html5);
    - '&' + legacy name без ';' — longest match по таблице html5.
    """
    n = len(text)
    if i + 1 >= n:
        return None
    c = text[i + 1]
    if c == "#":
        m = _CHARREF_NUM_RE.match(text, i)
        return (m.group(0), m.end()) if m else None
    if c.isascii() and c.isalpha():
        m = _CHARREF_FULL_RE.match(text, i)
        if m and (m.group(1) + ";") in _HTML5_ENTITIES:
            return m.group(0), m.end()
        m = _CHARREF_NAME_RE.match(text, i)
        name = m.group(1)
        for L in range(len(name), 1, -1):
            if name[:L] in _HTML5_ENTITIES:
                return "&" + name[:L], i + 1 + L
        return None
    return None


def _decode_entities_with_offsets(raw):
    """Декодирует HTML character references в raw значении атрибута
    (attribute-value state по HTML tokenizer'у). Возвращает (decoded,
    offsets) где decoded — декодированная строка, offsets[j] = raw
    позиция decoded символа j; offsets[len(decoded)] = raw позиция после
    последнего символа (для span end расчёта).
    Issue #13, дефект 3: entity decode ДО srcset parsing.
    Issue #14, дефект 1: numeric без ';' и legacy named без ';'
    декодируются (longest match по таблице); attribute ambiguity rule:
    semicolonless reference, за которым следует '=' или ASCII alnum, НЕ
    декодируется — consumed chars сбрасываются литералом."""
    decoded_chars = []
    offsets = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == "&":
            m = _match_charref(raw, i)
            if m:
                ref, end = m
                if (not ref.endswith(";") and end < n
                        and (raw[end] == "="
                             or (raw[end].isascii() and raw[end].isalnum()))):
                    # attribute ambiguity rule — ref остаётся литералом
                    for k in range(i, end):
                        decoded_chars.append(raw[k])
                        offsets.append(k)
                    i = end
                    continue
                entity_decoded = unescape(ref)
                for ch in entity_decoded:
                    decoded_chars.append(ch)
                    offsets.append(i)
                i = end  # absolute position, not relative increment
                continue
        decoded_chars.append(raw[i])
        offsets.append(i)
        i += 1
    offsets.append(n)  # sentinel
    return "".join(decoded_chars), offsets


def is_local_src(src):
    """True, если src трактуется как локальный filesystem path. Явная
    схема (http/https/data/ftp/mailto/…), protocol-relative `//` и
    серверные /media/, /static/ — не локальные (pass-through)."""
    stripped = src.strip()
    if _SCHEME_RE.match(stripped):
        return False
    return not stripped.startswith(_REMOTE_PREFIXES)


def _skip_end_tag(text, i):
    """Полный end tag token по HTML tokenizer'у (Issue #13, дефект 1:
    атрибуты в end tag — parse error, но токен потребляется; Issue #14,
    дефект 3: attribute states). Стейт-машина: before attribute name /
    attribute name / after attribute name / self-closing / before
    attribute value / value (double-quoted, single-quoted, unquoted) /
    after quoted value. Кавычка открывает quoted value ТОЛЬКО в позиции
    before-attribute-value (после '=' и опционального whitespace); внутри
    UNQUOTED значения кавычка — часть значения (parse error), '>' не
    поглощается. '/' + '>' завершают токен; '/' + прочее — reconsume в
    before attribute name. EOF до '>' — незакрытый токен (None →
    вызывающий fail-closed). Возвращает позицию после '>' или None."""
    n = len(text)
    # '</' уже проверено вызывающим; tag name state: до whitespace/'/'/'>'
    j = i + 2
    m = re.match(r"[a-zA-Z][^\s/>]*", text[j:])
    if not m:
        return None
    j += m.end()
    state = "before_attr_name"
    while j < n:
        c = text[j]
        if state == "before_attr_name":
            if c in " \t\n\r\f":
                j += 1
            elif c == ">":
                return j + 1
            elif c == "/":
                state = "self_closing"
                j += 1
            elif c == "=":
                # parse error: имя атрибута '=' → before attribute value
                state = "before_attr_value"
                j += 1
            else:
                state = "attr_name"  # reconsume, не advance
        elif state == "attr_name":
            if c in " \t\n\r\f":
                state = "after_attr_name"
                j += 1
            elif c == ">":
                return j + 1
            elif c == "/":
                state = "self_closing"
                j += 1
            elif c == "=":
                state = "before_attr_value"
                j += 1
            else:
                j += 1
        elif state == "after_attr_name":
            if c in " \t\n\r\f":
                j += 1
            elif c == ">":
                return j + 1
            elif c == "/":
                state = "self_closing"
                j += 1
            elif c == "=":
                state = "before_attr_value"
                j += 1
            else:
                state = "attr_name"  # reconsume, не advance
        elif state == "self_closing":
            if c == ">":
                return j + 1
            # parse error: reconsume в before attribute name
            state = "before_attr_name"  # не advance
        elif state == "before_attr_value":
            if c in " \t\n\r\f":
                j += 1
            elif c == '"':
                state = "value_dq"
                j += 1
            elif c == "'":
                state = "value_sq"
                j += 1
            elif c == ">":
                # parse error: emit токена (пустое значение)
                return j + 1
            else:
                state = "value_uq"  # reconsume
        elif state == "value_dq":
            if c == '"':
                state = "after_value_quoted"
                j += 1
            else:
                j += 1
        elif state == "value_sq":
            if c == "'":
                state = "after_value_quoted"
                j += 1
            else:
                j += 1
        elif state == "value_uq":
            if c in " \t\n\r\f":
                state = "before_attr_name"
                j += 1
            elif c == ">":
                return j + 1
            else:
                # '"' "'" '<' '=' '`' — parse error, но часть значения
                j += 1
        else:  # after_value_quoted
            if c in " \t\n\r\f":
                state = "before_attr_name"
                j += 1
            elif c == ">":
                return j + 1
            elif c == "/":
                state = "self_closing"
                j += 1
            else:
                # parse error: reconsume в before attribute name
                state = "before_attr_name"  # не advance
    return None


def _find_raw_text_close(text, pos, name):
    """Поиск закрывающего end tag token для raw-text элемента name из pos.
    Issue #13, дефект 1: end tag может содержать атрибуты (parse error по
    HTML5, но токен потребляется целиком) — '</script foo="bar">'
    закрывает script так же, как '</script>'. Quoted значения уважаются
    ('>' внутри кавычек не завершает токен). После имени тега ожидается
    whitespace, '>' или '/' (</scripty> не закрывает script).
    Возвращает позицию после '>' или None."""
    n = len(text)
    pat = "</" + name
    lower = text.lower()
    i = pos
    while i <= n - len(pat):
        j = lower.find(pat, i)
        if j == -1:
            return None
        k = j + len(pat)
        if k < n and (text[k].isspace() or text[k] in ">/"):
            end = _skip_end_tag(text, j)
            if end is not None:
                return end
        i = j + 1
    return None


def non_tag_spans(text):
    """Спаны, внутри которых HTML-теги не являются настоящими: комментарии
    `<!-- … -->`, содержимое raw-text элементов (script/style/textarea/
    title), inert содержимое template (с учётом вложенности) и end tag
    token'ы целиком (Issue #13, дефект 1: атрибуты в end tag — parse
    error, но токен потребляется; содержимое quoted attr значений внутри
    end tag не является настоящим HTML/markdown).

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
            # Issue #12/#13, дефект 1: end tag token потребляется ЦЕЛИКОМ —
            # атрибуты в end tag (parse error, но токен потребляется,
            # quoted значения уважаются). Токен входит в спаны:
            # содержимое quoted attr значений end tag не является
            # настоящим HTML/markdown.
            end = _skip_end_tag(text, i)
            if end is not None:
                spans.append((i, end))
                i = end
            else:
                i += 2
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
        # Issue #13, дефект 2: trailing solidus на не-void HTML элементе
        # игнорируется парсером — элемент остаётся открытым.
        # self_closing check убран: <template/> и <script/> НЕ закрывают
        if name in _RAW_TEXT_ELEMENTS:
            # raw-text (Issue #12): opening tag потреблен ЦЕЛИКОМ через
            # _parse_start_tag (quoted attrs уважены); закрывающий тег
            # ищется только ПОСЛЕ полного opening tag. Issue #13, дефект 1:
            # end tag с атрибутами тоже закрывает raw-text (токен
            # потребляется целиком)
            end = _find_raw_text_close(text, tag_end, name)
            if end is None:
                end = n
            spans.append((i, end))
            i = end
            continue
        if name == "template":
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
            end = _skip_end_tag(text, i)
            if end is not None:
                # Issue #13, дефект 1: имя тега выделяется token-разбором
                # (не до первого '>' — оно может быть внутри quoted attr)
                nm = re.match(r"[a-zA-Z][^\s/>]*", text[i + 2:])
                tag = nm.group(0).lower() if nm else ""
                if tag == "template":
                    depth -= 1
                    if depth == 0:
                        return end
                i = end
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
        # Issue #13, дефект 2: trailing solidus игнорируется — элемент открыт
        if name == "template":
            depth += 1
            i = tag_end
            continue
        if name in _RAW_TEXT_ELEMENTS:
            # raw-text внутри template: пропустить содержимое до
            # закрывающего (только ВАЛИДНЫЙ закрывающий тег; end tag
            # с атрибутами тоже закрывает — Issue #13, дефект 1)
            close = _find_raw_text_close(text, tag_end, name)
            i = n if close is None else close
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
        if lower.startswith("</", i):
            # Issue #13, дефект 1: end tag token потребляется ЦЕЛИКОМ —
            # содержимое quoted attr значений внутри end tag не является
            # настоящим HTML и не сканируется
            end = _skip_end_tag(text, i)
            i = end if end is not None else i + 1
            continue
        if lower[i] != "<" or lower.startswith("<!--", i):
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


_SRCSET_WS = " \t\n\r\f"  # ASCII whitespace по HTML-алгоритму
# valid non-negative integer по HTML — одна или более ASCII digits
# (leading zeros допустимы; числовое значение проверяется отдельно)
_SRCSET_INT_RE = re.compile(r"^[0-9]+$")
# valid floating-point number по HTML: optional '-', НЕ '+'; при точке —
# цифры по обе стороны; optional exponent со своим +/- (Issue #14, дефект 2)
_SRCSET_FLOAT_RE = re.compile(
    r"^-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")


def _srcset_descriptors_valid(descriptors):
    """Descriptor parser по HTML-алгоритму srcset (Issue #14, дефект 2 —
    numeric value проверяется отдельно от синтаксиса, дубликат 'h' —
    error): 'w' — valid non-negative integer (значение 0 — error; width
    или density уже заданы — error); 'x' — valid floating-point
    (значение < 0 — error; width/density/future-h уже заданы — error);
    'h' — parse error, но записывается как future-compat-h (значение 0 —
    error; future-h ИЛИ density уже заданы — error); всё прочее — error.
    Финальная проверка: future-compat-h без width — error. Возвращает
    True, если список descriptor'ов валиден (кандидат добавляется), иначе
    False (кандидат отбрасывается, как в браузере)."""
    width = density = future_h = False
    for d in descriptors:
        if d.endswith("w") and _SRCSET_INT_RE.match(d[:-1]):
            if width or density:
                return False
            if int(d[:-1]) == 0:
                return False
            width = True
        elif d.endswith("x") and _SRCSET_FLOAT_RE.match(d[:-1]):
            if width or density or future_h:
                return False
            if float(d[:-1]) < 0:
                return False
            density = True
        elif d.endswith("h") and _SRCSET_INT_RE.match(d[:-1]):
            if future_h or density:
                return False
            if int(d[:-1]) == 0:
                return False
            future_h = True
        else:
            return False
    if future_h and not width:
        return False
    return True


def parse_srcset(value):
    """srcset tokenizer по HTML-алгоритму WHATWG (Issue #13, дефект 3 —
    значение уже entity-decoded): URL кандидата — последовательность
    символов, не являющихся ASCII whitespace; запятые ВНУТРИ URL
    принадлежат URL (images/a,b.png — ОДИН кандидат); запятые в начале
    кандидата пропускаются splitting loop'ом (parse error, но
    обрабатывается), trailing запятые URL снимаются (кандидат без
    descriptor'ов; спан исключает снятые запятые). Descriptor tokenizer:
    whitespace → push, запятая → advance + push + jump, '(' … ')' →
    parens, прочее после whitespace → rewind на 1 символ. Descriptor
    parser валидирует w/x/h — кандидат с недопустимым descriptor'ом
    отбрасывается (как в браузере). Возвращает [(url, start, end,
    is_remote)] — спаны в переданном (decoded) значении; is_remote:
    явная схема, protocol-relative, /media/, /static/ (data: покрыт
    _SCHEME_RE)."""
    candidates = []
    i = 0
    n = len(value)
    while i < n:
        # splitting loop: skip [ASCII whitespace, comma]+
        while i < n and (value[i] in _SRCSET_WS or value[i] == ","):
            i += 1
        if i >= n:
            break
        # URL: collect до ASCII whitespace (запятые внутри — часть URL)
        start = i
        while i < n and value[i] not in _SRCSET_WS:
            i += 1
        url = value[start:i]
        url_stripped = url.rstrip(",")
        if not url_stripped:
            break
        valid = True
        if url == url_stripped:
            # descriptor tokenizer: whitespace → push; запятая → advance +
            # push + jump; '(' → parens; прочее после whitespace → rewind
            descriptors = []
            while i < n and value[i] in _SRCSET_WS:
                i += 1
            current = []
            state = "in"
            while i < n:
                c = value[i]
                if state == "in":
                    if c in _SRCSET_WS:
                        if current:
                            descriptors.append("".join(current))
                            current = []
                        state = "after"
                        i += 1
                    elif c == ",":
                        i += 1
                        if current:
                            descriptors.append("".join(current))
                            current = []
                        break  # jump to descriptor parser
                    elif c == "(":
                        current.append(c)
                        state = "parens"
                        i += 1
                    else:
                        current.append(c)
                        i += 1
                elif state == "parens":
                    if c == ")":
                        state = "in"
                    current.append(c)
                    i += 1
                else:  # after: whitespace остаётся; прочее — rewind → in
                    if c in _SRCSET_WS:
                        i += 1
                    else:
                        state = "in"  # не advance — символ переразбирается
            if current:
                descriptors.append("".join(current))
            valid = _srcset_descriptors_valid(descriptors)
        # trailing запятая: снимается, кандидат без descriptor'ов (спан
        # исключает снятые запятые — позиционная замена сохраняет
        # разделитель и соседних кандидатов)
        if valid:
            # Issue #13: значение entity-decoded, is_local_src
            # классифицирует декодированную схему корректно
            candidates.append((
                url_stripped, start, start + len(url_stripped),
                not is_local_src(url_stripped)))
    return candidates


def unescape_src(value):
    """Декодирует HTML character references в значении URL-атрибута
    (ровно один уровень: encoded форма в HTML, decoded — filesystem
    path, который рендерит браузер)."""
    return unescape(value)


def iter_img_src_candidates(text):
    """Yield (value_start, value_end, value_decoded, tag_name, attr_name,
    is_remote) для src/srcset атрибутов img/source.

    Issue #13, дефект 3: entity decode выполняется ДО srcset parsing —
    сначала декодируется весь attr value, затем применяется srcset
    tokenizer к decoded значению (как в браузерном HTML tokenizer).
    Raw offsets восстанавливаются через offset mapping для позиционной
    замены. decoded value используется для scheme classification и
    filesystem lookup."""
    for attr_name, value_raw, v_start, v_end, tag_name in iter_img_tag_attrs(text):
        decoded_value, offsets = _decode_entities_with_offsets(value_raw)

        if attr_name == "src":
            is_remote = not is_local_src(decoded_value)
            yield v_start, v_end, decoded_value, tag_name, attr_name, is_remote
        else:  # srcset
            candidates = parse_srcset(decoded_value)
            for url, d_start, d_end, is_remote in candidates:
                # Map decoded span back to raw offsets. offsets
                # отсчитываются от value_raw, поэтому + v_start даёт
                # абсолютные позиции в полном тексте (как для src).
                raw_start = (offsets[d_start] + v_start) if d_start < len(offsets) else v_end
                raw_end = (offsets[d_end] + v_start) if d_end < len(offsets) else v_end
                yield raw_start, raw_end, url, tag_name, attr_name, is_remote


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
        if lower.startswith("</", i):
            # Issue #13, дефект 1: end tag token потребляется ЦЕЛИКОМ
            end = _skip_end_tag(text, i)
            i = end if end is not None else i + 1
            continue
        if lower[i] != "<" or lower.startswith("<!--", i):
            i += 1
            continue
        parsed = _parse_start_tag(text, i)
        if parsed is None:
            i += 1
            continue
        spans.append((i, parsed["end"]))
        i = parsed["end"]
    return spans
