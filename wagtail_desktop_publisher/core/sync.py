# core/sync.py — движок синхронизации Markdown ↔ Wagtail (v2).
#
# Принципы:
# 1. Локальный .md — источник истины. Пути картинок в тексте остаются
#    относительными: серверные URL подставляются только в payload.
# 2. Frontmatter хранит состояние синхронизации: wagtail_id, content_hash,
#    карту картинок (путь → id/url/хэш файла), published, slug.
# 3. content_hash (sha256 от заголовка, текста и excerpt) позволяет
#    пропустить синхронизацию неизменённой статьи — Wagtail на каждый
#    PATCH создаёт ревизию, поэтому «холостые» отправки недопустимы.
# 4. Картинки дедуплицируются через карту в frontmatter + хэш файла.
import datetime
import hashlib
import json
import os
import re
import tempfile

import frontmatter
import markdown as md_lib
import requests

from .config import theme_for_host
from .html_scan import _SCHEME_RE, non_tag_spans, html_tag_spans, iter_img_src_candidates

_LOCAL_SKIP = ("http://", "https://", "/media/", "/static/")

# Markdown-изображения: обычная форма ![alt](dest), optional quoted title
# ![alt](dest "title") и angle-bracket destination ![alt](<path with spaces>).
# plain-destination не содержит пробелов — поэтому quoted title отделяется
# однозначно (исправление M4: прежний regex захватывал title в путь).
_FENCE_OPEN_RE = re.compile(r"(`{3,}|~{3,})(.*)$")
_REF_DEF_RE = re.compile(
    r"^\s{0,3}\[(?P<label>[^\]]+)\]:\s*"
    r"(?:<(?P<angle>[^>]*)>|(?P<plain>\S+))"
    r'(?:\s+\"(?P<title>[^\"]*)\")?\s*$'
)
_REF_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\[(?P<label>[^\]]*)\]")
# shortcut НЕ перехватывает начало inline-изображения: lookahead и на "(",
# и на "[" (Issue #8, дефект 1)
_SHORTCUT_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]+)\](?!\[)(?!\()")

# ASCII punctuation, экранируемая backslash'ом (CommonMark)
_PUNCT_ESC_RE = re.compile(r"\\([!-/:-@\[-`{-~])")


def _unescape_dest(dest_raw):
    """Раскрывает backslash-escapes: renderer видит декодированный URL
    (Python-Markdown превращает escape в символ), filesystem resolution
    обязан использовать тот же декодированный путь."""
    return _PUNCT_ESC_RE.sub(r"\1", dest_raw)


def _scan_inline_image(text, bang):
    """Ручной сканер inline-изображения в text[bang:] ('![…').

    Возвращает (full_start, full_end, dest_start, dest_end, alt, dest)
    или None. dest — декодированный (escapes раскрыты) путь; скобки
    поддерживаются на произвольной глубине счётчиком (как
    LinkInlineProcessor.getLink в Python-Markdown); опциональный quoted
    title; angle-bracket destination <...>."""
    n = len(text)
    if bang + 1 >= n or text[bang + 1] != "[":
        return None
    close = text.find("]", bang + 2)
    if close == -1:
        return None
    alt = text[bang + 2:close]
    j = close + 1
    if j >= n or text[j] != "(":
        return None
    j += 1
    while j < n and text[j] in " \t":
        j += 1
    if j < n and text[j] == "<":
        gt = text.find(">", j + 1)
        if gt == -1:
            return None
        dest_start, dest_end = j + 1, gt
        dest = _unescape_dest(text[dest_start:dest_end])
        k = gt + 1
        while k < n and text[k] in " \t":
            k += 1
        if k < n and text[k] == '"':
            q = text.find('"', k + 1)
            if q == -1:
                return None
            k = q + 1
        while k < n and text[k] in " \t":
            k += 1
        if k >= n or text[k] != ")":
            return None
        return bang, k + 1, dest_start, dest_end, alt, dest
    depth = 0
    k = j
    dest_end = None
    full_end = None
    while k < n:
        ch = text[k]
        if ch == "\\" and k + 1 < n:
            k += 2  # escaped-символ — часть destination, без смены глубины
            continue
        if ch.isspace():
            m = re.match(r'[ \t]+"([^"]*)"[ \t]*\)', text[k:])
            if m:
                dest_end = k
                full_end = k + m.end()
                break
            break
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                dest_end = k
                full_end = k + 1
                break
            depth -= 1
        k += 1
    if dest_end is None:
        return None
    dest = _unescape_dest(text[j:dest_end])
    return bang, full_end, j, dest_end, alt, dest


def _fence_and_indent_spans(text):
    """Line-based CommonMark: (fence_spans, indent_line_spans).
    Фенс — отступ ≤3 пробела; закрывающий маркер — тот же символ, длина
    ≥ открывающей, после него только пробелы/табуляция. Indented code —
    отступ ≥4 только после пустой строки/начала документа или внутри уже
    открытого блока (не может прерывать абзац)."""
    fence_spans = []
    indent_spans = []
    offset = 0
    fence_char = None
    fence_len = 0
    previous_blank_or_start = True
    previous_was_indented_code = False
    for line in text.splitlines(keepends=True):
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.lstrip(" ")
        blank = stripped.strip() == ""
        if fence_char is not None:
            fence_spans.append((offset, offset + len(line)))
            if indent <= 3:
                m = re.match(r"(`{3,}|~{3,})[ \t]*$", stripped)
                if m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len:
                    fence_char = None
        elif indent >= 4:
            if blank:
                pass
            elif previous_blank_or_start or previous_was_indented_code:
                indent_spans.append((offset, offset + len(line)))
                previous_was_indented_code = True
            else:
                previous_was_indented_code = False
        else:
            previous_was_indented_code = False
            m = _FENCE_OPEN_RE.match(stripped)
            if m:
                marker, info = m.group(1), m.group(2) or ""
                if not (marker[0] == "`" and "`" in info):
                    fence_char, fence_len = marker[0], len(marker)
                    fence_spans.append((offset, offset + len(line)))
        previous_blank_or_start = blank
        offset += len(line)
    return fence_spans, indent_spans


def _escaped_backtick_positions(text):
    """Позиции backticks, экранированных нечётным количеством
    предшествующих backslashes (CommonMark: escaped backtick — обычная
    пунктуация, не delimiter)."""
    escaped = set()
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\":
            j = i
            while j < n and text[j] == "\\":
                j += 1
            run = j - i
            if j < n and text[j] == "`" and run % 2 == 1:
                escaped.add(j)  # backtick экранирован нечётным числом слэшей
            i = j + 1
        else:
            i += 1
    return escaped


def _code_span_spans(text, excluded):
    """CommonMark delimiter-run algorithm: span открывается run'ом N
    backticks и закрывается ближайшим следующим run'ом той же длины;
    более короткие runs внутри — содержимое. Runs внутри исключённых
    диапазонов (fence/indented code) не участвуют. Экранированные
    backticks (нечётное число предшествующих backslashes) — не delimiter:
    они разрывают runs и не парятся (Issue #10, дефект 4)."""
    escaped = _escaped_backtick_positions(text)
    runs = []
    for m in re.finditer(r"`+", text):
        s, e = m.span()
        if any(s < e2 and e > s2 for s2, e2 in excluded):
            continue
        # экранированные backticks разрывают run: собираем только
        # неэкранированные позиции
        positions = [pos for pos in range(s, e) if pos not in escaped]
        if not positions:
            continue
        # разбить на под-runs по границам экранированных backticks
        sub_runs = []
        run_start = positions[0]
        prev = positions[0] - 1
        for pos in positions[1:]:
            if pos != prev + 1:
                sub_runs.append((run_start, prev + 1, prev + 1 - run_start))
                run_start = pos
            prev = pos
        sub_runs.append((run_start, positions[-1] + 1,
                         positions[-1] + 1 - run_start))
        for sr in sub_runs:
            runs.append(sr)
    spans = []
    i = 0
    while i < len(runs) - 1:
        length = runs[i][2]
        j = i + 1
        while j < len(runs) and runs[j][2] != length:
            j += 1
        if j < len(runs):
            spans.append((runs[i][0], runs[j][1]))
            i = j + 1
        else:
            i += 1
    return spans


def _excluded_code_spans(text):
    """Диапазоны исходного текста, внутри которых image-токены
    игнорируются: фенсы, indented code (строки) и code spans."""
    fence_spans, indent_spans = _fence_and_indent_spans(text)
    code_spans = _code_span_spans(text, fence_spans + indent_spans)
    return fence_spans + indent_spans + code_spans


def _parse_definitions(text, excluded):
    """Словарь reference-определений `[label]: destination` (вне кода);
    ключ — label в нижнем регистре, значение — destination."""
    defs = {}
    offset = 0
    for line in text.splitlines(keepends=True):
        m = _REF_DEF_RE.match(line)
        if m:
            start, end = offset, offset + len(line)
            if not any(s <= start and end <= e for s, e in excluded):
                dest = m.group("angle") if m.group("angle") is not None else m.group("plain")
                defs[m.group("label").strip().lower()] = dest.strip()
        offset += len(line)
    return defs


def iter_image_destinations(text):
    """Yield (full_start, full_end, inner_start, inner_end, dest, mode, alt)
    для реальных image-ссылок вне кода, строго в порядке исходных позиций.

    mode: "inline" — inner_* выделяет destination внутри скобок (замена по
    нему сохраняет alt/title); "ref" — reference-style (full/collapsed/
    shortcut), разрешённая по определениям, заменяется весь токен на
    ![alt](server_url); "html" — raw HTML <img>, inner_* выделяет значение
    src (замена сохраняет все прочие атрибуты). Ссылка с неизвестным label
    пропускается (CommonMark рендерит её как текст)."""
    excluded = _excluded_code_spans(text) + non_tag_spans(text)
    defs = _parse_definitions(text, excluded)

    # Issue #11, дефект 1: span'ы ВСЕХ HTML start tags — отдельный набор
    # для исключения markdown-токенов внутри значений атрибутов тегов
    # (не входит в excluded, потому что html-кандидаты src/srcset должны
    # свободно проходить внутри своих тегов)
    html_spans = html_tag_spans(text)

    def excluded_at(start, end):
        return any(s <= start and end <= e for s, e in excluded)

    def in_html_tag(start, end):
        return any(s <= start and end <= e for s, e in html_spans)

    tokens = []

    # inline — ручной сканер со счётчиком глубины скобок и escapes
    for bang in (m.start() for m in re.finditer(r"!", text)):
        parsed = _scan_inline_image(text, bang)
        if not parsed:
            continue
        full_start, full_end, dest_start, dest_end, alt, dest = parsed
        if excluded_at(full_start, full_end):
            continue
        # markdown-токен внутри HTML start tag (в значении атрибута) —
        # не является настоящим изображением
        if in_html_tag(full_start, full_end):
            continue
        # protocol-relative "//host/x.png" — remote, не локальный путь
        if dest.startswith("//"):
            continue
        # явная схема (ftp:, mailto:, …) — не относительный filesystem path
        if _SCHEME_RE.match(dest):
            continue
        tokens.append((full_start, full_end, dest_start, dest_end, dest,
                       "inline", alt))

    for m in _REF_IMAGE_RE.finditer(text):
        if excluded_at(*m.span()):
            continue
        label = (m.group("label") or m.group("alt") or "").strip().lower()
        dest = defs.get(label)
        if not dest:
            continue
        dest = dest[1:-1] if dest.startswith("<") and dest.endswith(">") else dest
        tokens.append((m.start(), m.end(), m.start(), m.end(), dest,
                       "ref", m.group("alt")))

    for m in _SHORTCUT_IMAGE_RE.finditer(text):
        if excluded_at(*m.span()):
            continue
        label = m.group("alt").strip().lower()
        dest = defs.get(label)
        if not dest:
            continue
        dest = dest[1:-1] if dest.startswith("<") and dest.endswith(">") else dest
        tokens.append((m.start(), m.end(), m.start(), m.end(), dest,
                       "ref", m.group("alt")))

    # Дефект 4 (Issue #8) + Issue #10/#11: raw HTML img/source — единый
    # разборный слой html_scan (последовательная токенизация, комментарии/
    # raw-text/template исключены, HTML5 attribute grammar, srcset по
    # HTML-алгоритму). Локальный src обязан пройти preflight и получить
    # server URL (замена значения src внутри тега, decoded для
    # filesystem); remote/data:/protocol-relative — pass-through.
    for value_start, value_end, value_raw, _tag, _attr, is_remote in iter_img_src_candidates(text):
        if excluded_at(value_start, value_end):
            continue
        if is_remote:
            continue  # remote/data:/protocol-relative/продолжение data — pass-through
        # iter_img_src_candidates возвращает DECODED value (html.unescape
        # применён внутри) — используем как есть, без повторного decode
        tokens.append((value_start, value_end, value_start, value_end, value_raw,
                       "html", None))

    # строгий порядок по позиции; пересекающиеся/дублирующие матчи
    # отбрасываются (при равном начале приоритет у более длинного токена —
    # например inline-изображение вместо его shortcut-префикса)
    tokens.sort(key=lambda tk: (tk[0], -tk[1]))
    accepted = []
    last_end = -1
    for tk in tokens:
        if tk[0] < last_end:
            continue
        accepted.append(tk)
        last_end = tk[1]
    yield from accepted





def replace_image_destinations(text, url_for):
    """Возвращает текст с подставленными server-URL (позиционно, по токенам):
    inline — замена destination внутри скобок (alt/title сохраняются);
    reference-style — весь токен превращается в ![alt](server_url);
    html — замена ТОЛЬКО значения src внутри тега (все прочие атрибуты и
    байты тега сохраняются). Позиционная замена: одинаковые basename не
    пересекаются, код-блоки не затрагиваются, порядок по исходным позициям."""
    out = []
    last = 0
    for full_start, full_end, inner_start, inner_end, dest, mode, alt in iter_image_destinations(text):
        url = url_for(dest)
        if not url:
            continue
        if mode == "inline":
            out.append(text[last:inner_start])
            out.append(url)
            last = inner_end
        elif mode == "html":
            out.append(text[last:inner_start])
            out.append(url.replace('"', "%22"))
            last = inner_end
        else:
            out.append(text[last:full_start])
            out.append(f"![{alt}]({url})")
            last = full_end
    out.append(text[last:])
    return "".join(out)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _file_sha256(path: str) -> str:
    """Hash a file in bounded memory, including very large local images."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class SyncError(Exception):
    pass


class SyncResult(dict):
    @property
    def ok(self):
        return self.get("status") in ("created", "updated", "skipped")


def _yaml_raw_body(text):
    """Тело файла после YAML-разделителя `---` БЕЗ strip: python-frontmatter
    делает content.strip(), из-за чего отступ начала тела (например,
    indented code block с ```) терялся и scanner не видел истинные отступы.
    Контракт raw-body fidelity — только YAML frontmatter (формат README);
    JSON-frontmatter файлы продолжают использовать library-семантику."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r\n") == "---":
            return "".join(lines[i + 1:])
    return None


class Article:
    """Обёртка над .md файлом: frontmatter + путь."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.base_dir = os.path.dirname(self.path)
        with open(self.path, encoding="utf-8") as fh:
            raw_text = fh.read()
        self.post = frontmatter.load(self.path)
        # Единый source-of-truth тела (Issue #7): для YAML frontmatter —
        # raw-тело без strip (сохраняет отступы, значимые для Markdown);
        # для прочих форматов frontmatter — library-семантика post.content.
        yaml_body = _yaml_raw_body(raw_text)
        if yaml_body is not None:
            # нормализация: ведущие пустые строки тела принадлежат разделителю
            # "---\n\n" и восстанавливаются при записи (иначе тело пухнет на
            # каждом сохранении и content_hash никогда не совпадает)
            self.body = yaml_body.lstrip("\n")
            self.yaml_frontmatter = True
        else:
            self.body = self.post.content
            self.yaml_frontmatter = False

    @property
    def slug(self):
        return self.post.get("slug") or ""

    @property
    def title(self):
        return self.post.get("title") or ""

    def content_hash(self, title, excerpt):
        """Hash every user-controlled field that affects a Wagtail page.

        Local image bytes are included as well as Markdown paths, otherwise an
        edited image could be silently skipped while the article text is unchanged.
        """
        metadata_keys = (
            "slug", "year", "date", "tags", "category_ids", "categories",
            "seo_description", "main_image_id", "published",
        )
        local_images = []
        for rel_path, abs_path in self.local_images():
            try:
                digest = _file_sha256(abs_path) if abs_path else None
            except OSError:
                digest = None
            local_images.append({"path": rel_path, "sha256": digest})

        signature = {
            "title": title or "",
            "content": self.body,
            "excerpt": excerpt or "",
            "metadata": {key: self.post.get(key) for key in metadata_keys},
            "local_images": local_images,
        }
        encoded = json.dumps(
            signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        )
        return _sha256_text(encoded)

    def save(self):
        """Атомарная запись (M2): сериализация в память → temp-файл в том же
        каталоге → fsync → os.replace → fsync каталога. Сбой на любом шаге
        до подмены оставляет исходный файл байт-в-байт неизменным."""
        # Issue #7: файл = frontmatter-заголовок + raw-тело БЕЗ strip.
        # Заголовок строится на Post с пустым содержимым (фиксированный
        # разделитель "\n\n" ровно один раз) — тело не пересобирается и не
        # пухнет; отступы/пустые строки тела сохраняются байт-в-байт.
        header_post = frontmatter.Post("", handler=self.post.handler,
                                       **self.post.metadata)
        # dumps опускает разделитель "\n\n" при пустом содержимом —
        # добавляем явно: файл = "---\nyaml\n---" + "\n\n" + тело
        header = frontmatter.dumps(header_post).rstrip("\n")
        data = header + "\n\n" + self.body
        directory = os.path.dirname(self.path) or "."
        try:
            original_mode = os.stat(self.path).st_mode & 0o777
        except OSError:
            original_mode = None
        fd, tmp_path = tempfile.mkstemp(
            prefix=".wdp-save-", suffix=".md", dir=directory
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            if original_mode is not None:
                os.chmod(tmp_path, original_mode)
            os.replace(tmp_path, self.path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        try:  # fsync каталога — best effort (не все платформы поддерживают)
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    def local_images(self):
        """Локальные картинки в тексте: [(md_path, abs_path|None)].
        Путь внутри директории статьи; ../ и абсолютные за её пределами
        отбрасываются (защита от выноса произвольных файлов). Image-ссылки
        внутри код-блоков и inline code игнорируются (M4)."""
        base = os.path.realpath(self.base_dir)
        found = []
        for _fs, _fe, _is, _ie, rel, _mode, _alt in iter_image_destinations(self.body):
            if rel.lower().startswith(_LOCAL_SKIP):
                continue
            candidate = os.path.realpath(os.path.join(self.base_dir, rel))
            try:
                inside_article_dir = os.path.commonpath((base, candidate)) == base
            except ValueError:  # Different drives on Windows.
                inside_article_dir = False
            if not inside_article_dir:
                found.append((rel, None))
                continue
            found.append((rel, candidate if os.path.isfile(candidate) else None))
        return found


class WagtailAPI:
    """Тонкий клиент v3 API. Все вызовы синхронные.

    M6: ответы нормализуются — не-JSON/пустые тела и сетевые сбои
    превращаются в SyncError с операцией и HTTP-статусом; в текст ошибки
    никогда не попадают Authorization/token/query-секреты.
    """

    def __init__(self, api_url, token, timeout=120):
        self.api_url = api_url.rstrip("/")
        self._token = token
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.timeout = timeout

    def _redact(self, text):
        """Убирает configured Bearer token и authorization-like значения из
        диагностических фрагментов (сервер/WAF может отражать заголовки)."""
        if not text:
            return ""
        text = str(text)
        if self._token:
            text = text.replace(self._token, "[REDACTED_TOKEN]")
        text = re.sub(
            r"(?i)(authorization\s*[:=]\s*)\S+",
            r"\1[REDACTED]",
            text,
        )
        text = re.sub(
            r"(?i)(bearer\s+)[A-Za-z0-9._\-]+",
            r"\1[REDACTED]",
            text,
        )
        return text

    def _url(self, path):
        return f"{self.api_url}/{path.lstrip('/')}"

    def _request(self, method, url, operation, **kwargs):
        """Сетевой вызов с нормализацией timeout/connection ошибок в
        SyncError (с сохранением exception chaining)."""
        try:
            return self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise SyncError(
                f"{operation} → сетевая ошибка: {exc.__class__.__name__}"
            ) from exc

    def _json(self, resp, operation, ok=(200,)):
        """JSON-тело успешного ответа; иначе SyncError. Не-JSON тело
        (заглушки прокси/WAF) → SyncError с content-type и фрагментом
        ≤200 символов. Секреты в текст ошибки не включаются."""
        if resp.status_code not in ok:
            # Diagnostic excerpt: redacted + capped; строка не содержит
            # Authorization/token/query-секретов.
            excerpt = self._redact((resp.text or ""))[:200]
            raise SyncError(
                f"{operation} → HTTP {resp.status_code}: {excerpt!r}"
            )
        try:
            return resp.json()
        except ValueError as exc:
            content_type = resp.headers.get("Content-Type", "unspecified")
            excerpt = self._redact((resp.text or ""))[:200]
            raise SyncError(
                f"{operation} → HTTP {resp.status_code}: тело не является JSON "
                f"(content-type: {content_type}), фрагмент: {excerpt!r}"
            ) from exc

    def sites(self):
        resp = self._request("GET", self._url("sites/"), "sites/")
        return self._json(resp, "sites/").get("items", [])

    def pages(self, **params):
        resp = self._request("GET", self._url("pages/"), "pages/", params=params)
        return self._json(resp, "pages/")

    def categories(self):
        """Рубрики сайта (id, name, parent_id, level). Пусто, если у сайта их нет."""
        resp = self._request("GET", self._url("publisher-meta/categories/"), "categories/")
        return self._json(resp, "categories/").get("items", [])

    def tags(self, search=None, limit=200):
        """Теги сайта (id, name), опционально с поиском по подстроке."""
        resp = self._request(
            "GET", self._url("publisher-meta/tags/"), "tags/",
            params={"search": search, "limit": limit},
        )
        return self._json(resp, "tags/").get("items", [])

    def upload_image(self, path, year, slug, title):
        operation = f"upload {os.path.basename(path)}"
        with open(path, "rb") as fh:
            resp = self._request(
                "POST", self._url("publisher-images/"), operation,
                data={"title": title, "year": str(year), "slug": str(slug or "")},
                files={"file": (os.path.basename(path), fh)},
            )
        return self._json(resp, operation, ok=(200, 201))

    def create_page(self, payload, page_type, parent_id, publish):
        payload = dict(payload)
        meta = {"type": page_type, "parent_id": int(parent_id)}
        # API принимает action="publish"; отсутствие action = черновик
        if publish:
            meta["action"] = "publish"
        payload["meta"] = meta
        resp = self._request("POST", self._url("pages/"), "create page", json=payload)
        return self._page_response(resp, "создана", operation="create page")

    def update_page(self, page_id, payload, publish, page_type):
        payload = dict(payload)
        # meta.type обязателен: PATCH-схема собирается по типу страницы
        # (PageTypeInjectingBody), без него применяются только базовые поля
        meta = {"type": page_type}
        if publish:
            meta["action"] = "publish"
        payload["meta"] = meta
        resp = self._request(
            "PATCH", self._url(f"pages/{page_id}/"), f"update page {page_id}",
            json=payload,
        )
        return self._page_response(resp, "обновлена", operation=f"update page {page_id}")

    def unpublish_page(self, page_id):
        operation = f"unpublish {page_id}"
        resp = self._request(
            "POST", self._url(f"pages/{page_id}/actions/unpublish/"), operation
        )
        self._json(resp, operation, ok=(200, 201))
        return True

    def get_page(self, page_id, page_type="blog.BlogPage"):
        # page_type параметризован (Д66): чужой проект публикует в свой тип
        operation = f"get page {page_id}"
        resp = self._request(
            "GET", self._url(f"pages/{page_id}/"), operation,
            params={"type": page_type},
        )
        return self._json(resp, operation)

    def _page_response(self, resp, mode, operation):
        op_label = f"{operation} ({mode})"
        data = self._json(resp, op_label, ok=(200, 201))
        return {"id": data.get("id"), "mode": mode, "data": data}


class SyncEngine:
    def __init__(self, api: WagtailAPI, site_host: str, page_type: str = "blog.BlogPage"):
        self.api = api
        self.site_host = site_host
        self.theme = theme_for_host(site_host)
        self.page_type = page_type

    # ---------- картинки ----------

    def _rendered_local_srcs(self, body):
        """Arbiter (Issue #8/#10/#11): image-источники в HTML, созданном тем
        же Python-Markdown и теми же extensions, что и payload rendering —
        через ТОТ ЖЕ разборный слой html_scan, что и scanner; значения
        декодируются html.unescape (decoded путь рендерит браузер).
        Локальные (не remote/media/static/data:) src обязаны быть покрыты
        токенами."""
        html = md_lib.markdown(body, extensions=["extra", "sane_lists"])
        rendered = []
        for _vs, _ve, value_raw, _tag, _attr, is_remote in iter_img_src_candidates(html):
            if not is_remote:
                rendered.append(value_raw)  # уже decoded от html_scan
        return rendered

    def _preflight_local_images(self, article: Article, rendered_local):
        """M5, fail closed ДО любых API writes: каждая реальная локальная
        image-ссылка, которая РЕНДЕРИТСЯ в итоговый HTML (arbiter), должна
        указывать на существующий файл внутри каталога статьи. Remote
        HTTP(S)/media/static ссылки не проверяются — они намеренно не
        управляются publisher'ом. Нарушение → SyncError с путём и причиной;
        ни одна картинка не загружается, страница не создаётся и не
        обновляется."""
        base = os.path.realpath(article.base_dir)
        for rel, abs_path in article.local_images():
            if rel not in rendered_local:
                # не рендерится как изображение (код/escaped) — не токен
                continue
            if abs_path is not None:
                continue
            candidate = os.path.realpath(os.path.join(article.base_dir, rel))
            try:
                inside = os.path.commonpath((base, candidate)) == base
            except ValueError:
                inside = False
            if not inside:
                raise SyncError(
                    f"путь изображения вне каталога статьи — синхронизация "
                    f"прервана (fail closed): {rel} → {candidate}"
                )
            if not os.path.exists(candidate):
                raise SyncError(
                    f"локальный файл изображения отсутствует — синхронизация "
                    f"прервана (fail closed): {rel}"
                )
            raise SyncError(
                f"локальная ссылка не является регулярным файлом — "
                f"синхронизация прервана: {rel}"
            )

    def _resolve_images(self, article: Article, year, slug, log, rendered_local):
        """Загружает/переиспользует картинки, возвращает:
        content с серверными URL (только для payload) и карту изображений.
        Замена позиционная (по токенам): одинаковые базовые имена в разных
        каталогах не пересекаются, код-блоки не затрагиваются (M4/L7).
        Загружаются только изображения, реально рендерящиеся в итоговый
        HTML (arbiter-согласование, Issue #8)."""
        images_map = article.post.get("images") or {}
        new_map = {}
        uploaded = reused = 0

        seen_rels = set()
        for rel, abs_path in article.local_images():
            if rel in seen_rels:
                # повторная ссылка на тот же путь: запись уже посчитана/будет
                # получена в этой попытке — повторная загрузка недопустима
                reused += 1
                continue
            seen_rels.add(rel)

            if rel not in rendered_local:
                # не рендерится как изображение (код/escaped) — не токен
                continue

            entry = images_map.get(rel)
            file_hash = _file_sha256(abs_path) if abs_path else None

            if entry and entry.get("file_hash") == file_hash and entry.get("url"):
                # картинка не менялась — переиспользуем
                new_map[rel] = entry
                reused += 1
                continue

            title = os.path.splitext(os.path.basename(abs_path))[0]
            data = self.api.upload_image(abs_path, year, slug, title)
            entry = {
                "id": data["id"],
                "url": data["download_url"],
                "file_hash": file_hash,
            }
            new_map[rel] = entry
            uploaded += 1
            log(f"  ⬆️ загружено: {rel} → id {data['id']} ({year}/{slug or 'misc'})")

        def url_for(dest):
            entry = new_map.get(dest)
            return entry["url"] if entry else None

        payload_content = replace_image_destinations(article.body, url_for)
        return payload_content, new_map, {"uploaded": uploaded, "reused": reused}

    # ---------- основная операция ----------

    def sync(self, md_path, parent_id=None, publish=None, title=None, slug=None,
             year=None, force=False, log=print,
             category_ids=None, tags=None, main_image_id=None) -> SyncResult:
        article = Article(md_path)

        if not article.title and not title:
            raise SyncError("В frontmatter нет title и не передан --title")
        if not article.slug and not slug:
            raise SyncError(
                "slug обязателен (frontmatter slug: или --slug) — без него нельзя"
                " гарантировать стабильный URL статьи"
            )

        title = title or article.title
        slug = slug or article.slug
        year = str(year or article.post.get("year") or datetime.datetime.now().year)
        if publish is None:
            publish = bool(article.post.get("published", False))

        excerpt = article.post.get("excerpt") or ""

        # M5 (follow-up): префлайт ДО fast-path по content_hash — иначе статья,
        # синхронизированная прежней версией с content_hash при отсутствующем
        # файле, навсегда получала бы skipped без проверки (обход fail-closed).
        # Arbiter (Issue #8): множество локальных src, реально рендерящихся
        # тем же Python-Markdown, определяет, что именно проверяется и
        # загружается.
        rendered_local = set(self._rendered_local_srcs(article.body))
        uncovered = sorted(rendered_local - {rel for rel, _abs in article.local_images()})
        if uncovered:
            raise SyncError(
                "локальные изображения в итоговом HTML не распознаны сканером "
                "— синхронизация прервана (fail closed): "
                + ", ".join(uncovered[:5])
            )
        self._preflight_local_images(article, rendered_local)

        # Store the effective metadata in frontmatter too. Otherwise GUI-selected
        # tags/categories/main image can be sent once and then disappear from the
        # local sync state, while a metadata-only edit is wrongly skipped.
        article.post["title"] = title
        article.post["slug"] = slug
        article.post["year"] = str(year)
        article.post["published"] = bool(publish)
        if tags is not None:
            article.post["tags"] = list(tags)
        if category_ids is not None:
            article.post["category_ids"] = [int(c) for c in category_ids]
        if main_image_id is not None:
            article.post["main_image_id"] = int(main_image_id)

        new_hash = article.content_hash(title, excerpt)
        wagtail_id = article.post.get("wagtail_id")

        # Хэш-пропуск: неизменённую статью не отправляем вовсе
        if (
            not force
            and wagtail_id
            and article.post.get("content_hash") == new_hash
        ):
            log(f"= без изменений, синхронизация не требуется (id {wagtail_id})")
            return SyncResult(status="skipped", id=wagtail_id, mode="без изменений")

        payload_content, images_map, img_stats = self._resolve_images(
            article, year, slug, log, rendered_local
        )

        # ProseEditorField хранит HTML: конвертируем Markdown → HTML сами.
        # Серверные URL картинок уже подставлены в payload_content.
        payload = {
            "title": title,
            "slug": slug,
            "body": md_lib.markdown(payload_content, extensions=["extra", "sane_lists"]),
        }
        if excerpt:
            payload["excerpt"] = md_lib.markdown(excerpt, extensions=["extra"])
        if article.post.get("date"):
            payload["date_published"] = str(article.post.get("date"))

        # Теги: явное переопределение из GUI > frontmatter
        if tags is not None:
            payload["tags"] = list(tags)
        elif article.post.get("tags"):
            payload["tags"] = list(article.post.get("tags"))

        # Рубрики: GUI (ids) > frontmatter ids > frontmatter имена (резолв по сайту)
        if category_ids is not None:
            payload["categories"] = [int(c) for c in category_ids]
        elif article.post.get("category_ids"):
            payload["categories"] = [int(c) for c in article.post.get("category_ids")]
        elif article.post.get("categories"):
            names = list(article.post.get("categories"))
            payload["categories"] = self._resolve_category_names(names)
        if article.post.get("seo_description"):
            payload["seo_description"] = str(article.post.get("seo_description"))[:160]

        image_entries = [e for e in images_map.values() if e.get("id")]
        # Схема v3 принимает FK по имени _id
        if main_image_id is not None:
            payload["main_image_id"] = int(main_image_id)
        elif article.post.get("main_image_id"):
            payload["main_image_id"] = int(article.post.get("main_image_id"))
        elif image_entries:
            payload["main_image_id"] = image_entries[0]["id"]

        if wagtail_id:
            result = self.api.update_page(int(wagtail_id), payload, publish=publish, page_type=self.page_type)
            mode = "обновлена"
        else:
            if not parent_id:
                raise SyncError("Новая статья требует parent_id (раздел публикации)")
            result = self.api.create_page(payload, self.page_type, parent_id, publish=publish)
            mode = "создана"

        # Записываем состояние обратно в .md
        article.post["wagtail_id"] = result["id"]
        article.post["title"] = title
        article.post["slug"] = slug
        article.post["year"] = str(year)
        article.post["published"] = bool(publish)
        article.post["content_hash"] = new_hash
        article.post["images"] = images_map
        article.post["theme"] = self.theme
        article.post["synced_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        article.save()

        page_data = result.get("data") or {}
        url = page_data.get("meta", {}).get("html_url") or page_data.get("meta", {}).get("_html_url", "")
        if url:
            article.post["url"] = url
            article.save()

        return SyncResult(
            status="created" if mode == "создана" else "updated",
            id=result["id"],
            mode=mode,
            images=img_stats,
            url=url,
        )

    # ---------- вспомогательные операции ----------

    def _resolve_category_names(self, names):
        """Имена рубрик → id. Незнакомое имя — ошибка со списком доступных."""
        cats = self.api.categories()
        by_name = {c["name"]: c["id"] for c in cats}
        resolved, unknown = [], []
        for name in names:
            if name in by_name:
                resolved.append(by_name[name])
            else:
                unknown.append(name)
        if unknown:
            available = ", ".join(sorted(by_name)[:15])
            raise SyncError(
                f"Неизвестные рубрики: {', '.join(unknown)}. "
                f"Доступны (первые 15): {available}"
            )
        return resolved

    def pull_meta(self, md_path, log=print) -> SyncResult:
        """Обновляет мета-состояние .md из Wagtail (тело НЕ трогаем)."""
        article = Article(md_path)
        wagtail_id = article.post.get("wagtail_id")
        if not wagtail_id:
            raise SyncError("Статья не привязана к Wagtail (нет wagtail_id)")
        page = self.api.get_page(int(wagtail_id), page_type=self.page_type)
        meta = page.get("meta", {}) or {}
        article.post["title"] = page.get("title", article.title)
        article.post["slug"] = page.get("slug", article.slug)
        article.post["published"] = bool(meta.get("live"))
        url = meta.get("html_url") or meta.get("_html_url")
        if url:
            article.post["url"] = url
        article.post["synced_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        article.save()
        log(f"⬇️ мета обновлена из Wagtail (published: {article.post['published']})")
        return SyncResult(status="pulled", id=wagtail_id)

    def status(self, md_path) -> SyncResult:
        """Локальный статус без обращения к сети."""
        article = Article(md_path)
        if not article.post.get("wagtail_id"):
            return SyncResult(status="unbound", detail="не привязана (новая)")
        current = article.content_hash(article.title, article.post.get("excerpt") or "")
        if article.post.get("content_hash") == current:
            return SyncResult(status="synced", id=article.post["wagtail_id"],
                              detail="синхронизирована")
        return SyncResult(status="modified", id=article.post["wagtail_id"],
                          detail="изменена локально")
