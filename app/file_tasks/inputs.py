"""Read bounded virtual files without extracting archive paths to the filesystem."""
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile
import re
import stat
from threading import Lock

from defusedxml.ElementTree import fromstring

from app.file_tasks.storage import MB
from app.routers.upload import normalize_ai_photo

IMAGES = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif"}
OFFICE = {"xlsx", "docx", "pptx"}
HTML = {"html", "htm"}
SUFFIXES = IMAGES | OFFICE | HTML | {"txt", "md", "csv", "pdf", "zip"}
PDF_LOCK = Lock()  # PDFium is not thread safe.


class InvalidFile(ValueError):
    pass


def extension(name):
    return PurePosixPath(name).suffix[1:].lower()


def members(z, office=False):
    infos = z.infolist()
    if len(infos) > (2000 if office else 150) or sum(i.file_size for i in infos) > 100 * MB:
        raise InvalidFile("Слишком большой архив после распаковки. Максимум 100 МБ.")
    names = set()
    for i in infos:
        path = PurePosixPath(i.filename)
        if (path.is_absolute() or "\\" in i.filename or ".." in path.parts or i.flag_bits & 1
                or stat.S_ISLNK(i.external_attr >> 16) or i.filename in names):
            raise InvalidFile("Архив содержит небезопасные пути, дубликаты или пароль.")
        names.add(i.filename)
        if not i.is_dir() and "__MACOSX" not in path.parts and not path.name.startswith("."):
            yield i


def office_parts(data, ext):
    with ZipFile(BytesIO(data)) as z:
        names = [i.filename for i in members(z, True)]
        def xml(path):
            if z.getinfo(path).file_size > 12 * MB:
                raise InvalidFile("Слишком большой раздел документа.")
            return fromstring(z.read(path), forbid_dtd=True)

        def strings(root):
            return "".join(t.text or "" for t in root.iter() if t.tag.endswith("}t"))

        if ext == "xlsx":
            from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format
            from openpyxl.utils.datetime import from_excel, MAC_EPOCH, WINDOWS_EPOCH
            workbook = xml("xl/workbook.xml")
            properties = workbook.find("{*}workbookPr")
            mac = properties is not None and properties.get("date1904") in ("1","true")
            dates = set()
            if "xl/styles.xml" in names:
                styles = xml("xl/styles.xml")
                fmts = {int(f.get("numFmtId")):f.get("formatCode") for f in styles.findall("{*}numFmts/{*}numFmt")}
                for idx, style in enumerate(styles.findall("{*}cellXfs/{*}xf")):
                    code = int(style.get("numFmtId","0"))
                    if is_date_format(fmts.get(code,BUILTIN_FORMATS.get(code,""))):
                        dates.add(idx)
            shared = [strings(i) for i in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in names else []
            paths = [n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)]
            for path in sorted(paths, key=lambda n: int(re.search(r"\d+", n)[0])):
                lines = []
                for row in xml(path).findall(".//{*}row"):
                    cells = []
                    for cell in row.findall("{*}c"):
                        value = cell.findtext("{*}v") or strings(cell)
                        if cell.get("t") == "s":
                            value = shared[int(value)]
                        elif value and cell.get("t","n") == "n" and int(cell.get("s","0")) in dates:
                            value = from_excel(float(value), MAC_EPOCH if mac else WINDOWS_EPOCH).isoformat()
                        if not value and cell.find("{*}f") is not None:
                            value = "=" + (cell.findtext("{*}f") or "")
                        cells.append(f"{cell.get('r','')}={value}")
                    lines.append(" | ".join(cells))
                yield path, "\n".join(lines), None
        else:
            paths = ["word/document.xml"] if ext == "docx" else sorted(
                (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.search(r"\d+", n)[0]))
            for path in paths:
                yield path, "\n".join(strings(p) for p in xml(path).findall(".//{*}p")), None
        for path in names:
            if re.match(r"(word|ppt|xl)/media/", path) and extension(path) in IMAGES:
                yield path, "", normalize_ai_photo(z.read(path))


def pdf_parts(data):
    import pypdfium2 as pdf
    with PDF_LOCK, pdf.PdfDocument(data) as doc:
        if len(doc) > 100:
            raise InvalidFile("В PDF больше 100 страниц.")
        for i in range(len(doc)):
            page = doc[i]
            try:
                # Include diagrams and handwritten annotations even on text PDFs.
                bitmap = page.render(scale=1568 / max(page.get_size()))
                try:
                    out = BytesIO()
                    bitmap.to_pil().convert("RGB").save(out, "JPEG", quality=88)
                finally:
                    bitmap.close()
                yield f"стр. {i+1}", "", out.getvalue()
            finally:
                page.close()


def html_text(data):
    from lxml import etree

    if len(data) > MB or b"\x00" in data:
        raise InvalidFile("Нужен HTML до 1 МБ в UTF-8 или Windows-1251.")
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        source = data.decode("cp1251")
    parser = etree.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True)
    root = etree.fromstring(source.encode("utf-8"), parser)
    if root is None:
        raise InvalidFile("В HTML нет доступного текста.")

    blocks = {"article", "aside", "blockquote", "br", "div", "footer", "header", "hr",
              "li", "main", "ol", "p", "pre", "section", "table", "tr", "ul",
              "h1", "h2", "h3", "h4", "h5", "h6"}
    skip = {"head", "script", "style", "template", "iframe", "object", "svg", "canvas"}
    chunks = []

    def visit(node):
        tag = node.tag
        if (tag in skip or "hidden" in node.attrib or
                re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b",
                          node.get("style", ""), re.I)):
            return
        if tag in blocks:
            chunks.append("\n")
        if tag == "li":
            chunks.append("• ")
        if tag in {"td", "th"} and node.getprevious() is not None:
            chunks.append(" | ")
        if node.text:
            chunks.append(node.text)
        for child in node:
            visit(child)
            if child.tail and tag != "tr":
                chunks.append(child.tail)
        if tag in blocks:
            chunks.append("\n")

    visit(root)
    text = "\n".join(" ".join(line.split()) for line in "".join(chunks).splitlines() if line.strip())
    if not text.strip("• |\n"):
        raise InvalidFile("В HTML нет доступного текста. Сохраните открытую страницу в PDF.")
    return text


def parts(name, data):
    ext = extension(name)
    if ext in IMAGES:
        yield "", "", normalize_ai_photo(data)
    elif ext in OFFICE:
        yield from office_parts(data, ext)
    elif ext == "pdf":
        yield from pdf_parts(data)
    elif ext in HTML:
        yield "", html_text(data), None
    elif ext in {"txt", "md", "csv"}:
        if len(data) > MB or b"\x00" in data:
            raise InvalidFile("Нужен текстовый файл UTF-8 до 1 МБ.")
        yield "", data.decode("utf-8-sig"), None
    else:
        raise InvalidFile("Вложенный ZIP или неподдерживаемый тип файла.")


def expand(files):
    total = 0
    count = 0
    for name, data in files:
        if extension(name) == "zip":
            with ZipFile(BytesIO(data)) as z:
                entries = list(members(z))
                if not entries or len(entries) > 50:
                    raise InvalidFile("В ZIP должно быть от 1 до 50 файлов.")
                for item in entries:
                    count += 1
                    total += item.file_size
                    if count > 50 or total > 100 * MB:
                        raise InvalidFile("После распаковки допустимо до 50 файлов и 100 МБ.")
                    yield item.filename, z.read(item)
        else:
            total += len(data)
            count += 1
            if count > 50 or total > 100 * MB:
                raise InvalidFile("После распаковки допустимо до 50 файлов и 100 МБ.")
            yield name, data


def prepare(files):
    units = []
    chars = pixels_bytes = 0
    try:
        for index, (name, data) in enumerate(expand(files), 1):
            before = len(units)
            for label, text, photo in parts(name, data):
                if not text.strip() and not photo:
                    continue
                chars += len(text)
                pixels_bytes += len(photo or b"")
                if chars > 360000 or pixels_bytes > 80 * MB:
                    raise InvalidFile("Слишком много материала. Разделите его на несколько заданий.")
                for start in range(0, max(1, len(text)), 12000):
                    units.append((f"Файл {index} · {name[:160]} {label}", text[start:start+12000], photo))
                if len(units) > 100:
                    raise InvalidFile("За один раз можно разобрать до 100 страниц или фрагментов.")
            if len(units) == before:
                raise InvalidFile(f"Файл №{index} пуст или не содержит доступного текста и изображений.")
    except InvalidFile:
        raise
    except Exception as exc:
        raise InvalidFile("Не удалось открыть файл. Проверьте формат, целостность и отсутствие пароля.") from exc
    return units
