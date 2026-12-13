"""Чтение книг: TXT, FB2 (в т.ч. .fb2.zip), EPUB → название, автор, главы.

Все форматы сначала превращаются в поток элементов
('h', заголовок) | ('p', абзац) | ('break', None),
а потом общий сборщик режет этот поток на главы.
"""
import io
import re
import zipfile
from pathlib import Path

from lxml import etree
from lxml import html as lhtml

SUPPORTED = (".txt", ".fb2", ".fb2.zip", ".epub")

PART_RE = re.compile(r"^(часть|книга|том|part|book)\b", re.I)
TOP_RE = re.compile(r"^(пролог|эпилог|предисловие|послесловие|приложение|вступление|"
                    r"заключение|prologue|epilogue)\b", re.I)
CHAPTER_RE = re.compile(r"^(глава|chapter)\b", re.I)
ROMAN_RE = re.compile(r"^[IVXLC]{1,7}\.?(\s+\S.*)?$")
NUMBER_RE = re.compile(r"^\d{1,3}\.?$")

MIN_CHAPTER_CHARS = 100
FRAGMENT_CHARS = 8000


class BookError(Exception):
    """Ошибка, понятная пользователю."""


def detect_ext(filename):
    name = filename.lower()
    for ext in SUPPORTED:
        if name.endswith(ext):
            return ext
    return None


def read_book(path, filename):
    """Возвращает {'title', 'author', 'chapters': [{'title', 'paragraphs'}]}."""
    data = Path(path).read_bytes()
    ext = detect_ext(filename)
    if ext == ".txt":
        title, author, items = _read_txt(data)
    elif ext == ".fb2":
        title, author, items = _read_fb2(data)
    elif ext == ".fb2.zip":
        title, author, items = _read_fb2(_unzip_fb2(data))
    elif ext == ".epub":
        title, author, items = _read_epub(path)
    else:
        raise BookError("Этот формат пока не поддерживается. Подойдут TXT, FB2, FB2.ZIP и EPUB.")

    chapters = _build_chapters(items)
    if not chapters:
        raise BookError("Не получилось найти в файле текст книги.")
    if len(chapters) == 1:
        chapters = _split_fragments(chapters[0]["paragraphs"])
    _make_titles_unique(chapters)
    stem = re.sub(r"\.(txt|fb2|epub|zip)$", "", filename, flags=re.I)
    stem = re.sub(r"\.(txt|fb2|epub|zip)$", "", stem, flags=re.I)
    return {"title": title or stem, "author": author or "", "chapters": chapters}


# ---------- сборка глав ----------

def _clean(text):
    return " ".join(text.replace(" ", " ").replace(" ", " ").split())


def _build_chapters(items):
    chapters = []
    current = None
    heads = []
    part = None

    def make_title():
        nonlocal part
        parts = [h.rstrip(" .") for h in heads]
        if TOP_RE.match(parts[0]):
            part = None
        elif PART_RE.match(parts[0]):
            part = parts[0]
            return ". ".join(parts)
        if part:
            return ". ".join([part] + parts)
        return ". ".join(parts)

    for kind, text in items:
        if kind == "h":
            heads.append(text)
        elif kind == "break":
            current = None
        elif kind == "p":
            if heads or current is None:
                current = {"title": make_title() if heads else None, "paragraphs": []}
                chapters.append(current)
                heads = []
            current["paragraphs"].append(text)

    chapters = [c for c in chapters if sum(len(p) for p in c["paragraphs"]) >= MIN_CHAPTER_CHARS]
    for i, ch in enumerate(chapters, 1):
        if not ch["title"]:
            ch["title"] = f"Фрагмент {i}"
    return chapters


def _split_fragments(paragraphs):
    """Книга без оглавления режется на куски примерно одинакового размера."""
    chunks, current, size = [], [], 0
    for p in paragraphs:
        current.append(p)
        size += len(p)
        if size >= FRAGMENT_CHARS:
            chunks.append(current)
            current, size = [], 0
    if current:
        if chunks and size < FRAGMENT_CHARS / 3:
            chunks[-1].extend(current)
        else:
            chunks.append(current)
    return [{"title": f"Фрагмент {i}", "paragraphs": c} for i, c in enumerate(chunks, 1)]


def _make_titles_unique(chapters):
    seen = {}
    for ch in chapters:
        seen[ch["title"]] = seen.get(ch["title"], 0) + 1
    for i, ch in enumerate(chapters, 1):
        if seen[ch["title"]] > 1:
            ch["title"] = f"{i}. {ch['title']}"


# ---------- TXT ----------

def _decode(data):
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(enc)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # cp1251 и koi8-r оба декодируются «успешно»; выбираем тот,
    # где больше всего частых строчных русских букв.
    best, best_score = None, -1
    for enc in ("cp1251", "koi8_r", "cp866"):
        text = data.decode(enc, errors="replace")
        score = sum(text.count(c) for c in "оеаинтс")
        if score > best_score:
            best, best_score = text, score
    return best


def _is_heading(line):
    if len(line) > 80:
        return False
    return bool(PART_RE.match(line) or TOP_RE.match(line) or CHAPTER_RE.match(line)
                or ROMAN_RE.match(line) or NUMBER_RE.match(line))


def _txt_paragraphs(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    nonblank = [l for l in lines if l.strip()]
    if not nonblank:
        return []
    avg = sum(len(l) for l in nonblank) / len(nonblank)
    indented = sum(1 for l in nonblank if re.match(r"^(\s{2,}|\t)", l)) / len(nonblank)
    blank_ratio = (len(lines) - len(nonblank)) / len(nonblank)

    if avg < 100 and indented > 0.3:
        mode = "indent"  # строки перенесены, абзац начинается с отступа
    elif avg < 100 and blank_ratio > 0.3:
        mode = "blank"   # строки перенесены, абзацы разделены пустой строкой
    else:
        mode = "line"    # одна строка = один абзац

    paragraphs, buf = [], []

    def flush():
        if buf:
            paragraphs.append(_clean(" ".join(buf)))
            buf.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        starts_new = (mode == "line"
                      or (mode == "indent" and re.match(r"^(\s{2,}|\t)", line))
                      or stripped[0] in "—–"
                      or _is_heading(stripped))
        if starts_new:
            flush()
        buf.append(stripped)
        if mode == "line" or _is_heading(stripped):
            flush()
    flush()
    return paragraphs


def _read_txt(data):
    paragraphs = _txt_paragraphs(_decode(data))
    items = [("h" if _is_heading(p) else "p", p) for p in paragraphs]

    # Короткие строки до первого заголовка обычно название и автор.
    title = author = None
    first_head = next((i for i, (k, _) in enumerate(items) if k == "h"), None)
    if first_head is not None and 0 < first_head <= 3 and all(len(t) < 70 for _, t in items[:first_head]):
        title = items[0][1]
        if first_head >= 2:
            author = items[1][1]
        items = items[first_head:]
    return title, author, items


# ---------- FB2 ----------

def _unzip_fb2(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".fb2")]
        if not names:
            raise BookError("В архиве нет файла .fb2.")
        return z.read(names[0])


def _local(el):
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _read_fb2(data):
    parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(data, parser)
    if root is None:
        raise BookError("Файл FB2 повреждён.")

    title = author = None
    for el in root.iter():
        name = _local(el)
        if name == "title-info":
            for sub in el:
                if _local(sub) == "book-title" and not title:
                    title = _clean("".join(sub.itertext()))
                if _local(sub) == "author" and not author:
                    author = _clean(" ".join(t for t in (
                        "".join(x.itertext()) for x in sub
                        if _local(x) in ("first-name", "middle-name", "last-name")) if t))
            break

    items = []

    def walk(section):
        items.append(("break", None))
        for child in section:
            name = _local(child)
            if name == "title":
                head = _clean(" ".join("".join(p.itertext()) for p in child))
                if head:
                    items.append(("h", head))
            elif name == "section":
                walk(child)
                items.append(("break", None))
            elif name in ("p", "v", "subtitle", "text-author"):
                text = _clean("".join(child.itertext()))
                if text:
                    items.append(("p", text))
            elif name in ("poem", "stanza", "cite", "epigraph"):
                for el in child.iter():
                    if _local(el) in ("p", "v", "text-author"):
                        text = _clean("".join(el.itertext()))
                        if text:
                            items.append(("p", text))

    for body in root:
        if _local(body) != "body" or body.get("name") in ("notes", "comments", "footnotes"):
            continue
        for child in body:
            if _local(child) == "section":
                walk(child)
    return title, author, items


# ---------- EPUB ----------

BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "pre"}


def _read_epub(path):
    from ebooklib import ITEM_DOCUMENT, epub

    try:
        book = epub.read_epub(str(path), options={"ignore_ncx": True})
    except Exception as exc:
        raise BookError("Файл EPUB повреждён или защищён.") from exc

    def meta(field):
        values = book.get_metadata("DC", field)
        return _clean(values[0][0]) if values else None

    items = []
    for item_id, _ in book.spine:
        item = book.get_item_with_id(item_id)
        if item is None or item.get_type() != ITEM_DOCUMENT:
            continue
        try:
            doc = lhtml.fromstring(item.get_content())
        except (etree.ParserError, ValueError):
            continue
        total = len(_clean(doc.text_content()))
        linked = sum(len(_clean(a.text_content())) for a in doc.iter("{*}a", "a"))
        if total and linked / total > 0.6:
            continue  # оглавление: почти весь текст — ссылки
        items.append(("break", None))
        for el in doc.iter():
            tag = el.tag if isinstance(el.tag, str) else ""
            tag = tag.split("}")[-1].lower()
            if tag not in BLOCK_TAGS:
                continue
            if any(isinstance(c.tag, str) and c.tag.split("}")[-1].lower() in BLOCK_TAGS for c in el):
                continue  # берём только самые внутренние блоки
            text = _clean(el.text_content())
            if not text:
                continue
            if tag in ("h1", "h2", "h3") and len(text) <= 120:
                items.append(("h", text))
            else:
                items.append(("p", text))
    return meta("title"), meta("creator"), items
