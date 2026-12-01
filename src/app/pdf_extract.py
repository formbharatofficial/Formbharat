"""Read a PDF into page-numbered text.

A digital file is read with pdftotext when that program is installed.
Otherwise the page content streams are read directly. A page that has no
digital text is rendered, or its embedded image is passed to the existing
OCR reader. Nothing is inferred when both stages fail.
"""

import hashlib
import os
import re
import subprocess
import tempfile
import zlib

import pytesseract
from PIL import Image


_PAGE_BREAK = "\f"
_MIN_DIGITAL = 15
_EXTRA_SCRIPTS = []


def register_script(start, end):
    """Remember another writing system the reader may treat as readable text."""
    if isinstance(start, int) and isinstance(end, int) and 0 <= start <= end <= 0x10FFFF:
        _EXTRA_SCRIPTS.append((start, end))


def _readable_letter(character):
    if "A" <= character <= "Z" or "a" <= character <= "z":
        return True
    if "\u0900" <= character <= "\u097F":
        return True
    code = ord(character)
    return any(start <= code <= end for start, end in _EXTRA_SCRIPTS)


def _unreadable_character(character):
    code = ord(character)
    if code < 32 or 0x7F <= code <= 0x9F:
        return True
    if "\uE000" <= character <= "\uF8FF" or character == "\ufffd":
        return True
    return character.isalpha() and not _readable_letter(character)


def _encoding_quality(pages):
    seen = 0
    odd = 0
    for page in pages:
        for character in page.get("text") or "":
            if character.isspace() or character.isdigit() or character in ".,;:/-()[]'\"|":
                continue
            seen += 1
            if _unreadable_character(character):
                odd += 1
    if seen >= 20 and odd / seen > 0.08:
        return {
            "review": True,
            "reason": "Part of the text uses characters the Hindi and English reader could not decode.",
        }
    return {"review": False, "reason": ""}


def _failure(source, reason):
    return {
        "ok": False,
        "source": source,
        "digest": "",
        "method": "",
        "pages": [],
        "failure": reason,
    }


def _digest(path):
    reader = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(65536)
            if not block:
                break
            reader.update(block)
    return reader.hexdigest()


def _program(name):
    """Find a PDF tool already installed, without changing the system."""
    import shutil

    found = shutil.which(name)
    if found:
        return found
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    for folder in (
        os.path.join(program_files, "Git", "mingw64", "bin"),
        os.path.join(program_files, "poppler", "Library", "bin"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "FormBharat", "poppler"),
    ):
        for candidate in (os.path.join(folder, name + ".exe"), os.path.join(folder, name)):
            if os.path.isfile(candidate):
                return candidate
    return name


def _run(command):
    try:
        return subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return error


def _digital_pages(path):
    completed = _run([_program("pdftotext"), "-layout", "-enc", "UTF-8", path, "-"])
    if isinstance(completed, Exception):
        return None, "pdftotext_unavailable"
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        return None, detail[:240] or "pdftotext_failed"
    text = completed.stdout.decode("utf-8", errors="replace")
    chunks = text.split(_PAGE_BREAK)
    if chunks and chunks[-1] == "":
        chunks = chunks[:-1]
    if not chunks:
        chunks = [text]
    return chunks, ""


def _pdf_objects(data):
    objects = {}
    cursor = 0
    token = re.compile(rb"(\d+)\s+\d+\s+obj\b")
    while cursor < len(data):
        match = token.search(data, cursor)
        if not match:
            break
        start = match.end()
        stream_at = data.find(b"stream", start)
        endobj = data.find(b"endobj", start)
        if stream_at != -1 and (endobj == -1 or stream_at < endobj):
            header = data[start:stream_at]
            length_match = re.search(rb"/Length\s+(\d+)", header)
            body_start = stream_at + len(b"stream")
            if data[body_start:body_start + 2] == b"\r\n":
                body_start += 2
            elif data[body_start:body_start + 1] in (b"\n", b"\r"):
                body_start += 1
            if length_match:
                after = body_start + int(length_match.group(1))
                endobj = data.find(b"endobj", after)
            else:
                endstream = data.find(b"endstream", body_start)
                endobj = data.find(b"endobj", endstream if endstream != -1 else body_start)
        if endobj == -1:
            break
        objects[int(match.group(1))] = data[start:endobj]
        cursor = endobj + len(b"endobj")
    return objects


def _decode_stream(chunk):
    marker = chunk.find(b"stream")
    if marker < 0:
        return chunk, b"", []
    header = chunk[:marker]
    start = marker + len(b"stream")
    if chunk[start:start + 2] == b"\r\n":
        start += 2
    elif chunk[start:start + 1] in (b"\n", b"\r"):
        start += 1
    length = re.search(rb"/Length\s+(\d+)", header)
    if length:
        raw = chunk[start:start + int(length.group(1))]
    else:
        stop = chunk.find(b"endstream", start)
        raw = chunk[start:stop if stop >= 0 else len(chunk)].rstrip(b"\r\n")
    filters = re.findall(rb"/Filter\s*/(\w+)", header)
    listed = re.search(rb"/Filter\s*\[([^\]]*)\]", header)
    if listed:
        filters = re.findall(rb"/(\w+)", listed.group(1))
    for name in filters:
        if name == b"FlateDecode":
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                return header, b"", filters
    return header, raw, filters


def _literal(text, start):
    pieces = []
    index = start + 1
    while index < len(text):
        character = text[index]
        if character == "\\":
            index += 1
            if index >= len(text):
                break
            escaped = text[index]
            mapping = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
            if escaped in mapping:
                pieces.append(mapping[escaped])
            elif escaped in "01234567":
                digits = escaped
                while len(digits) < 3 and index + 1 < len(text) and text[index + 1] in "01234567":
                    index += 1
                    digits += text[index]
                pieces.append(chr(int(digits, 8)))
            else:
                pieces.append(escaped)
        elif character == ")":
            return "".join(pieces), index + 1
        else:
            pieces.append(character)
        index += 1
    return "".join(pieces), index


def _as_text(raw):
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    text = raw.decode("latin-1", errors="replace")
    encoded = text.encode("latin-1", errors="replace")
    try:
        decoded = encoded.decode("utf-8")
    except UnicodeDecodeError:
        return text
    if any("\u0900" <= character <= "\u097F" for character in decoded):
        return decoded
    return text


def _array_text(body):
    pieces = []
    index = 0
    while index < len(body):
        if body[index] == "(":
            literal, index = _literal(body, index)
            pieces.append(_as_text(literal.encode("latin-1", errors="replace")))
            continue
        if body[index] == "<":
            end = body.find(">", index)
            if end < 0:
                break
            hexbody = re.sub(r"[^0-9A-Fa-f]", "", body[index + 1:end])
            if len(hexbody) % 2:
                hexbody += "0"
            pieces.append(_as_text(bytes.fromhex(hexbody)) if hexbody else "")
            index = end + 1
            continue
        index += 1
    return "".join(pieces)


def _bracket_end(text, start):
    depth = 0
    index = start
    while index < len(text):
        if text[index] == "(":
            _literal_text, index = _literal(text, index)
            continue
        if text[index] == "[":
            depth += 1
        elif text[index] == "]":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def _number_run(text, index):
    match = re.match(r"[+-]?(?:\d+\.?\d*|\.\d+)", text[index:])
    if not match:
        return None, index
    return float(match.group(0)), index + match.end()


def _join_line(parts):
    pieces = []
    cursor = None
    for x_pos, size, text in sorted(parts, key=lambda item: item[0]):
        width = max(len(text), 1) * max(size, 1) * 0.42
        if cursor is not None and x_pos > cursor + max(size, 1) * 0.16:
            pieces.append(" ")
        pieces.append(text)
        cursor = x_pos + width
    line = "".join(pieces)
    line = re.sub(r"(\d{2}\.\d{2})\s*\.\s*(\d{4})", r"\1.\2", line)
    line = re.sub(r"(\d{2}\.\d{2})\s*\.\s*(\d{3})\s+(\d)\b", r"\1.\2\3", line)
    line = re.sub(r"(?<!\d)(\d)\s+(\d\.\d{2}\.\d{4})", r"\1\2", line)
    return " ".join(line.split())


def _lines_from_runs(runs):
    ordered = sorted(
        (item for item in runs if item[3].strip()),
        key=lambda item: (-round(item[0], 1), item[1]),
    )
    lines = []
    current_y = None
    current = []
    for y_pos, x_pos, size, text in ordered:
        if current_y is None or abs(y_pos - current_y) > 2.5:
            if current:
                lines.append(_join_line(current))
            current = [(x_pos, size, text)]
            current_y = y_pos
        else:
            current.append((x_pos, size, text))
    if current:
        lines.append(_join_line(current))
    return "\n".join(line for line in lines if line)


def _content_text(raw, fonts=None):
    if not raw or raw.startswith(b"\xff\xd8"):
        return ""
    data = raw.decode("latin-1", errors="replace")
    runs = []
    x_pos = 0.0
    y_pos = 0.0
    size = 12.0
    font_name = ""
    cmaps = fonts or {}

    def show(text):
        mapped = _apply_cmap(text, cmaps.get(font_name))
        if not mapped:
            return
        runs.append((y_pos, x_pos, size, mapped))

    index = 0
    while index < len(data):
        character = data[index]
        if character == "B" and data.startswith("BT", index) and (index == 0 or not data[index - 1].isalnum()):
            x_pos = 0.0
            y_pos = 0.0
            index += 2
            continue
        if character == "/" and re.match(r"/[A-Za-z][A-Za-z0-9+_.-]*\s", data[index:index + 40]):
            font = re.match(
                r"/([A-Za-z][A-Za-z0-9+_.-]*)\s+[+-]?(?:\d+\.?\d*|\.\d+)\s+Tf\b",
                data[index:],
            )
            if font:
                font_name = font.group(1)
                size = float(font.group(0).split()[1]) or size
                index += font.end()
                continue
        if character in "0123456789+-." and (index == 0 or data[index - 1].isspace()):
            window = data[index:index + 48]
            if "Tm" in window or "Td" in window or "TD" in window:
                values = []
                cursor = index
                while len(values) < 6:
                    if cursor < len(data) and data[cursor].isspace():
                        cursor += 1
                        continue
                    value, cursor = _number_run(data, cursor)
                    if value is None:
                        break
                    values.append(value)
                    if cursor < len(data) and data[cursor].isspace():
                        cursor += 1
                operator = re.match(r"(Tm|Td|TD)\b", data[cursor:])
                if operator and len(values) == 6 and operator.group(1) == "Tm":
                    x_pos, y_pos = values[4], values[5]
                    index = cursor + operator.end()
                    continue
                if operator and len(values) >= 2 and operator.group(1) in {"Td", "TD"}:
                    x_pos += values[-2]
                    y_pos += values[-1]
                    index = cursor + operator.end()
                    continue
        if data[index] == "[":
            end = _bracket_end(data, index)
            if end > 0 and re.match(r"\s*TJ\b", data[end + 1:end + 8]):
                text = _array_text(data[index + 1:end])
                if text:
                    show(text)
                    x_pos += max(len(text), 1) * max(size, 1) * 0.45
                index = end + 1
                continue
        if data[index] == "(":
            literal, index = _literal(data, index)
            if re.match(r"\s*Tj\b", data[index:index + 6]):
                text = _as_text(literal.encode("latin-1", errors="replace"))
                if text:
                    show(text)
                    x_pos += max(len(text), 1) * max(size, 1) * 0.45
            continue
        if data[index] == "<" and not data.startswith("<<", index):
            end = data.find(">", index)
            if end < 0:
                break
            if re.match(r"\s*Tj\b", data[end + 1:end + 7]):
                hexbody = re.sub(r"[^0-9A-Fa-f]", "", data[index + 1:end])
                if len(hexbody) % 2:
                    hexbody += "0"
                text = _as_text(bytes.fromhex(hexbody)) if hexbody else ""
                if text:
                    show(text)
                    x_pos += max(len(text), 1) * max(size, 1) * 0.45
            index = end + 1
            continue
        index += 1
    return _lines_from_runs(runs)


def _page_numbers(objects):
    for chunk in objects.values():
        header, _raw, _filters = _decode_stream(chunk)
        if b"/Type /Pages" not in header and b"/Type/Pages" not in header:
            continue
        kids = re.search(rb"/Kids\s*\[(.*?)\]", header, re.S)
        if kids:
            return [int(number) for number in re.findall(rb"(\d+)\s+0\s+R", kids.group(1))]
    return []


def _content_refs(header):
    match = re.search(rb"/Contents\s*(\[[^\]]*\]|\d+\s+0\s+R)", header)
    if not match:
        return []
    return [int(number) for number in re.findall(rb"(\d+)\s+0\s+R", match.group(1))]


def _image_refs(header):
    match = re.search(rb"/XObject\s*<<(.*?)>>", header, re.S)
    if not match:
        return []
    return [int(number) for number in re.findall(rb"(\d+)\s+0\s+R", match.group(1))]


def _jpeg(header, raw, filters):
    if b"/Image" not in header:
        return b""
    if b"DCTDecode" in filters or raw.startswith(b"\xff\xd8"):
        return raw
    return b""


def _cmap(raw):
    text = raw.decode("latin-1", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    mapping = {}

    def remember(source, destination):
        if not source:
            return
        mapping[source] = destination

    for block in re.finditer(r"beginbfchar(.*?)endbfchar", text, re.S):
        for source, destination in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block.group(1)):
            remember(bytes.fromhex(source), _chars_from_hex(destination))
    for block in re.finditer(r"beginbfrange(.*?)endbfrange", text, re.S):
        for source, finish, destination in re.findall(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>",
            block.group(1),
        ):
            start_code = int(source, 16)
            end_code = int(finish, 16)
            width = max(len(source) // 2, 1)
            base = int(destination, 16)
            for offset, code in enumerate(range(start_code, end_code + 1)):
                remember(code.to_bytes(width, "big"), chr(base + offset))
    return mapping


def _chars_from_hex(value):
    raw = bytes.fromhex(value)
    if len(raw) >= 2 and len(raw) % 2 == 0:
        return raw.decode("utf-16-be", errors="replace")
    return raw.decode("latin-1", errors="replace")


def _apply_cmap(text, mapping):
    if not mapping or not text:
        return text
    raw = text.encode("latin-1", errors="replace")
    pieces = []
    index = 0
    matched = False
    while index < len(raw):
        pair = raw[index:index + 2]
        if pair in mapping:
            pieces.append(mapping[pair])
            matched = True
            index += 2
            continue
        one = raw[index:index + 1]
        if one in mapping:
            pieces.append(mapping[one])
            matched = True
            index += 1
            continue
        pieces.append(chr(raw[index]))
        index += 1
    if matched or not raw:
        return "".join(pieces)
    if any(len(key) != 2 or key[:1] != b"\x00" for key in mapping):
        return "".join(pieces)
    low = {bytes([key[1]]): value for key, value in mapping.items()}
    if not any(bytes([item]) in low for item in raw):
        return "".join(pieces)
    return "".join(low.get(bytes([item]), chr(item)) for item in raw)


def _expand_object_streams(decoded):
    added = {}
    for header, raw, _filters in list(decoded.values()):
        compact = re.sub(rb"\s+", b"", header)
        if b"/ObjStm" not in compact or not raw:
            continue
        count_match = re.search(rb"/N\s*(\d+)", header)
        first_match = re.search(rb"/First\s*(\d+)", header)
        if not count_match or not first_match:
            continue
        count = int(count_match.group(1))
        first = int(first_match.group(1))
        if first > len(raw):
            continue
        numbers = [int(item) for item in raw[:first].decode("latin-1", errors="replace").split() if item.isdigit()]
        offsets = []
        for index in range(0, min(len(numbers), count * 2), 2):
            offsets.append((numbers[index], numbers[index + 1] if index + 1 < len(numbers) else 0))
        for position, (number, offset) in enumerate(offsets):
            start = first + offset
            end = first + offsets[position + 1][1] if position + 1 < len(offsets) else len(raw)
            if number not in decoded and number not in added and 0 <= start < end <= len(raw):
                added[number] = raw[start:end]
    for number, body in added.items():
        decoded[number] = _decode_stream(body)


def _is_pages(header):
    compact = re.sub(rb"\s+", b"", header)
    return b"/Type/Pages" in compact


def _is_page(header):
    compact = re.sub(rb"\s+", b"", header)
    return b"/Type/Page" in compact and b"/Type/Pages" not in compact


def _collect_pages(decoded):
    roots = [
        number for number, (header, _raw, _filters) in decoded.items()
        if _is_pages(header) and b"/Parent" not in header
    ]
    if not roots:
        roots = [number for number, (header, _raw, _filters) in decoded.items() if _is_pages(header)]
    pages = []
    seen = set()

    def walk(number):
        if number in seen or number not in decoded:
            return
        seen.add(number)
        header = decoded[number][0]
        if _is_page(header):
            pages.append(number)
            return
        if not _is_pages(header):
            return
        kids = re.search(rb"/Kids\s*\[(.*?)\]", header, re.S)
        if not kids:
            return
        for kid in re.findall(rb"(\d+)\s+0\s+R", kids.group(1)):
            walk(int(kid))

    for root in roots:
        walk(root)
    return pages


def _resource_header(header, decoded):
    """Follow one indirect resource dictionary. Inline resources stay as they are."""
    match = re.search(rb"/Resources\s+(\d+)\s+0\s+R", header or b"")
    if not match:
        return header or b""
    resource = decoded.get(int(match.group(1)), (b"", b"", []))[0]
    return resource or header or b""


def _font_cmaps(header, decoded):
    header = header or b""
    indirect = re.search(rb"/Font\s+(\d+)\s+0\s+R", header)
    inline = re.search(rb"/Font\s*<<(.*?)>>", header, re.S)
    if indirect and not inline:
        header = decoded.get(int(indirect.group(1)), (b"", b"", []))[0]
        inline = re.search(rb"/Font\s*<<(.*?)>>", header or b"", re.S)
    if not inline:
        return {}
    cmaps = {}
    for name, number in re.findall(rb"/([A-Za-z][A-Za-z0-9+_.-]*)\s+(\d+)\s+0\s+R", inline.group(1)):
        font_header = decoded.get(int(number), (b"", b"", []))[0]
        link = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", font_header)
        if not link:
            descendant = re.search(rb"/DescendantFonts\s*\[\s*(\d+)\s+0\s+R", font_header)
            if descendant:
                font_header = decoded.get(int(descendant.group(1)), (b"", b"", []))[0]
                link = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", font_header)
        if not link:
            continue
        cmaps[name.decode("ascii", errors="ignore")] = _cmap(decoded.get(int(link.group(1)), (b"", b"", []))[1])
    return cmaps


def _builtin_document(path):
    try:
        data = open(path, "rb").read()
    except OSError:
        return None
    if not data.startswith(b"%PDF"):
        return None
    objects = _pdf_objects(data)
    decoded = {number: _decode_stream(chunk) for number, chunk in objects.items()}
    _expand_object_streams(decoded)
    pages = []
    for number in _collect_pages(decoded):
        header, _raw, _filters = decoded.get(number, (b"", b"", []))
        texts = []
        images = []
        fonts = _font_cmaps(_resource_header(header, decoded), decoded)
        for content in _content_refs(header):
            _content_header, raw, _content_filters = decoded.get(content, (b"", b"", []))
            texts.append(_content_text(raw, fonts))
        for image in _image_refs(header):
            image_header, raw, filters = decoded.get(image, (b"", b"", []))
            jpeg = _jpeg(image_header, raw, filters)
            if jpeg:
                images.append(jpeg)
        pages.append({"text": "\n".join(part for part in texts if part), "images": images})
    return pages or None


def _ocr_file(path):
    """Read one rendered page.

    The shared reader uses Hindi and English together. On a page with no
    Hindi letters, an English reading is kept when it differs, because the
    combined model can change a Latin digit.
    """
    from app.document_ocr import _ocr_language, ocr_image

    primary = ocr_image(path)
    if _ocr_language() == "eng" or any("\u0900" <= character <= "\u097F" for character in primary):
        return primary
    image = Image.open(path).convert("L")
    if max(image.size) < 1200:
        image = image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
    try:
        english = pytesseract.image_to_string(image, lang="eng").strip()
    except Exception:
        return primary
    return english or primary


def _ocr_bytes(blob):
    handle = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
    try:
        handle.write(blob)
        handle.close()
        return _ocr_file(handle.name)
    finally:
        try:
            os.remove(handle.name)
        except OSError:
            pass


def _alphanumeric(text):
    return len(re.findall(r"[A-Za-z0-9\u0900-\u097F]", text or ""))


def _ocr_pages(path):
    with tempfile.TemporaryDirectory() as tmp:
        prefix = os.path.join(tmp, "page")
        completed = _run([_program("pdftoppm"), "-jpeg", "-r", "200", path, prefix])
        if isinstance(completed, Exception) or completed.returncode != 0:
            return None, "ocr_failed"
        images = sorted(
            os.path.join(tmp, name)
            for name in os.listdir(tmp)
            if name.endswith(".jpg")
        )
        if not images:
            return None, "ocr_failed"
        pages = []
        for image in images:
            try:
                pages.append(_ocr_file(image))
            except Exception:
                return None, "ocr_failed"
        return pages, ""


def _kind(line):
    text = " ".join(line.split())
    if not text:
        return ""
    if re.search(r"\bannexure\b", text, re.IGNORECASE):
        return "annexure"
    if re.match(r"^\d+(?:\.\d+)+[\s.)]", text) or re.match(r"^\d+\)\s+", text):
        return "paragraph"
    if "|" in text or re.search(r"\S\s{2,}\S\s{2,}\S", line):
        return "table"
    letters = re.findall(r"[A-Za-z]", text)
    if letters and sum(character.isupper() for character in letters) >= max(3, int(len(letters) * 0.7)) and len(text) <= 80:
        return "heading"
    if re.match(r"^\d+\.\d+\s+\S", text) and len(text) <= 80:
        return "heading"
    return "line"


def _pages_from(chunks):
    pages = []
    for index, chunk in enumerate(chunks or [], start=1):
        body = str(chunk or "").replace("\x00", "").strip()
        pages.append({
            "page": index,
            "text": body,
            "blocks": structure_page(index, body),
        })
    return pages


def structure_page(page_number, text):
    """Classify each line without joining a later rule into an earlier one."""
    blocks = []
    section = ""
    for raw in str(text or "").splitlines():
        kind = _kind(raw)
        if not kind:
            continue
        text_line = " ".join(raw.split())
        if kind == "paragraph":
            section = text_line.split()[0]
        elif kind == "heading":
            section = text_line
        blocks.append({
            "page": page_number,
            "kind": kind,
            "section": text_line if kind == "heading" else section,
            "text": text_line,
        })
    return blocks


def extract_pdf(path):
    """Return page text for one PDF, or an explicit failure."""
    source = os.path.abspath(path) if isinstance(path, str) else ""
    if not isinstance(path, str) or not path.strip():
        return _failure("", "path_missing")
    if not os.path.isfile(path):
        return _failure(source, "file_missing")
    try:
        digest = _digest(path)
    except OSError:
        return _failure(source, "file_unreadable")
    chunks, problem = _digital_pages(path)
    builtin = _builtin_document(path)
    method = "digital"
    if chunks is None or sum(_alphanumeric(chunk) for chunk in chunks) < _MIN_DIGITAL:
        if builtin and sum(_alphanumeric(page["text"]) for page in builtin) >= _MIN_DIGITAL:
            chunks = [page["text"] for page in builtin]
            problem = ""
        else:
            scanned, ocr_problem = _ocr_pages(path)
            if scanned is None and builtin:
                scanned = []
                for page in builtin:
                    pieces = []
                    for image in page["images"]:
                        try:
                            pieces.append(_ocr_bytes(image))
                        except Exception:
                            scanned = None
                            ocr_problem = "ocr_failed"
                            break
                    if scanned is None:
                        break
                    scanned.append("\n".join(piece for piece in pieces if piece))
            if scanned and sum(_alphanumeric(chunk) for chunk in scanned) >= 4:
                chunks = scanned
                method = "ocr"
                problem = ""
            elif builtin and sum(_alphanumeric(page["text"]) for page in builtin) >= 4:
                chunks = [page["text"] for page in builtin]
                method = "digital"
                problem = ""
            else:
                reason = ocr_problem or problem or "no_text"
                if builtin and any(page["images"] for page in builtin) and not ocr_problem:
                    reason = "scanned_pdf_unreadable"
                failed = _failure(source, reason)
                failed["digest"] = digest
                return failed
    pages = _pages_from(chunks)
    if not any(page["text"] for page in pages):
        failed = _failure(source, "no_text")
        failed["digest"] = digest
        failed["method"] = method
        return failed
    quality = _encoding_quality(pages)
    if quality["review"] and method != "ocr":
        scanned, _ocr_problem = _ocr_pages(path)
        replacement = _pages_from(scanned)
        replacement_quality = _encoding_quality(replacement)
        readable = sum(_alphanumeric(page["text"]) for page in replacement)
        if readable >= _MIN_DIGITAL and not replacement_quality["review"] and any(page["text"] for page in replacement):
            pages = replacement
            method = "ocr"
            quality = replacement_quality
    if quality["review"]:
        failed = _failure(source, "unreadable_encoding")
        failed["digest"] = digest
        failed["method"] = method
        failed["quality"] = quality
        return failed
    return {
        "ok": True,
        "source": source,
        "digest": digest,
        "method": method,
        "pages": pages,
        "failure": "",
        "quality": quality,
    }
