"""Load documents as Markdown and split them into search chunks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .tables import replace_html_tables

HWP_SUFFIXES = {".hwp", ".hwpx"}
OFFICE_SUFFIXES = {".docx", ".xlsx", ".pptx"}
PDF_SUFFIXES = {".pdf"}
TEXT_SUFFIXES = {".md", ".markdown", ".txt"}
PARSED_SUFFIXES = HWP_SUFFIXES | OFFICE_SUFFIXES | PDF_SUFFIXES
SUPPORTED_SUFFIXES = PARSED_SUFFIXES | TEXT_SUFFIXES


def is_supported(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_SUFFIXES and not path.name.startswith((".", "~$"))


_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def _parse(path: Path) -> str:
    """Markdown from the parser for this format, with tables as HTML.

    Asking for HTML tables keeps ``rowspan``/``colspan``, which
    :func:`replace_html_tables` turns back into Markdown with merged cells
    filled in.
    """
    suffix = path.suffix.lower()
    if suffix in HWP_SUFFIXES:
        import unhwp

        options = unhwp.RenderOptions(table_fallback="html")
        with unhwp.parse(str(path), render_options=options) as result:
            return result.markdown
    if suffix in OFFICE_SUFFIXES:
        import undoc

        return undoc.parse_file(str(path)).to_markdown(table_fallback="html", include_images=False)
    import unpdf

    return unpdf.to_markdown(str(path), render_options={"table_fallback": "html"})


def load_markdown(path: Path) -> str:
    """Return the document as Markdown.

    HWP/HWPX (unhwp), DOCX/XLSX/PPTX (undoc) and PDF (unpdf) tables keep
    their rows and columns, and merged cells are repeated in every row and
    column they span. Embedded images are dropped: the parsers reference image
    files that are not extracted, and the links only add noise for a reader or
    a search.
    """
    suffix = path.suffix.lower()
    if suffix in PARSED_SUFFIXES:
        markdown = replace_html_tables(_parse(path))
        markdown = _IMAGE.sub("", markdown)
        return re.sub(r"\n{3,}", "\n\n", markdown).strip() + "\n"
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


@dataclass
class Chunk:
    ordinal: int
    text: str
    heading: Optional[str]
    start: int  # character offset of the chunk in the document's Markdown


_HEADING = re.compile(r"^#{1,6}\s+(.*)")
_TABLE_ROW = re.compile(r"^\s*\|")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}")


def _blocks(markdown: str):
    """Yield (start_offset, block_text, kind) for paragraphs, headings and tables."""
    lines = markdown.splitlines(keepends=True)
    offset = 0
    current: List[str] = []
    current_start = 0
    current_kind = None

    def flush():
        nonlocal current, current_kind
        if current:
            text = "".join(current).strip()
            if text:
                yield_list.append((current_start, text, current_kind))
        current = []
        current_kind = None

    yield_list: list = []
    for line in lines:
        is_table = bool(_TABLE_ROW.match(line))
        is_blank = not line.strip()
        if is_blank:
            flush()
        elif is_table:
            if current_kind != "table":
                flush()
                current_start, current_kind = offset, "table"
            current.append(line)
        else:
            if current_kind == "table":
                flush()
            if _HEADING.match(line):
                flush()
                yield_list.append((offset, line.strip(), "heading"))
            else:
                if not current:
                    current_start, current_kind = offset, "text"
                current.append(line)
        offset += len(line)
    flush()
    return yield_list


def _split_table(text: str, max_chars: int) -> List[str]:
    """Split a long Markdown table into pieces that each repeat the header rows."""
    rows = text.splitlines()
    header = rows[:2] if len(rows) > 1 and _TABLE_SEPARATOR.match(rows[1]) else rows[:1]
    body = rows[len(header):]
    pieces, current = [], list(header)
    for row in body:
        if len("\n".join(current + [row])) > max_chars and len(current) > len(header):
            pieces.append("\n".join(current))
            current = list(header)
        current.append(row)
    pieces.append("\n".join(current))
    return pieces


def chunk_markdown(markdown: str, max_chars: int = 1200) -> List[Chunk]:
    """Group blocks into chunks of up to ``max_chars``.

    Tables are never mixed into the middle of a text chunk: a table starts a
    new chunk, and a table longer than ``max_chars`` is split by rows with its
    header repeated, so every piece can be read on its own. Each chunk records
    the nearest Markdown heading above it.
    """
    chunks: List[Chunk] = []
    heading: Optional[str] = None
    buffer: List[str] = []
    buffer_start = 0
    buffer_heading: Optional[str] = None

    def emit(text: str, start: int, head: Optional[str]):
        chunks.append(Chunk(len(chunks), text, head, start))

    def flush():
        nonlocal buffer
        if buffer:
            emit("\n\n".join(buffer), buffer_start, buffer_heading)
        buffer = []

    for start, text, kind in _blocks(markdown):
        if kind == "heading":
            flush()
            heading = _HEADING.match(text).group(1).strip() or heading
            buffer, buffer_start, buffer_heading = [text], start, heading
            continue
        if kind == "table":
            flush()
            for piece in _split_table(text, max_chars) if len(text) > max_chars else [text]:
                emit(piece, start, heading)
            continue
        if buffer and len("\n\n".join(buffer + [text])) > max_chars:
            flush()
        if not buffer:
            buffer_start, buffer_heading = start, heading
        if len(text) > max_chars:
            # A very long paragraph: cut at sentence ends where possible.
            for piece in _split_long_text(text, max_chars):
                flush()
                buffer, buffer_start, buffer_heading = [piece], start, heading
            continue
        buffer.append(text)
    flush()
    return chunks


def _split_long_text(text: str, max_chars: int) -> List[str]:
    sentences = re.split(r"(?<=[.!?。])\s+|(?<=다\.)\s*", text)
    pieces, current = [], ""
    for sentence in sentences:
        if not sentence:
            continue
        if current and len(current) + len(sentence) + 1 > max_chars:
            pieces.append(current)
            current = ""
        while len(sentence) > max_chars:
            pieces.append(sentence[:max_chars])
            sentence = sentence[max_chars:]
        current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


def plain_text(markdown: str) -> str:
    """Strip Markdown markup so only words reach the tokenizer."""
    text = _IMAGE.sub(" ", markdown)
    text = re.sub(r"(?i)<br\s*/?>", " ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"^\s*\|?\s*:?-{3,}.*$", " ", text, flags=re.M)  # table separators
    text = text.replace("\\*", "*").replace("**", " ").replace("|", " ")
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.M)
    return re.sub(r"[ \t]+", " ", text)


# Lines that open Korean press releases and notices but are never the title.
_BOILERPLATE = re.compile(r"보도\s*(시점|일시|자료)|동정\s*자료|배포\s*(즉시|일시)|^\s*배포|^\d{4}\.\s*\d|^붙\s*임|^참고|^Slide \d+$")


def title_of(markdown: str, path: Path) -> str:
    """Best guess at the document title, falling back to the file name.

    Prefers the first Markdown heading or fully bold line (how HWP titles are
    usually rendered), skipping press-release boilerplate such as
    ``보도 시점``/``배포``. Otherwise the first plain line long enough to be a title.
    """
    fallback = None
    for i, line in enumerate(markdown.splitlines()):
        if i > 60:
            break
        stripped = line.strip()
        if not stripped or _TABLE_ROW.match(stripped):
            continue
        text = " ".join(plain_text(stripped).split()).strip(" -•◦○□")
        if len(text) < 6 or _BOILERPLATE.search(text):
            continue
        is_title_like = bool(_HEADING.match(stripped)) or (
            stripped.startswith("**") and stripped.endswith("**")
        )
        if is_title_like:
            return text[:120]
        if fallback is None and len(text) >= 8:
            fallback = text[:120]
    return fallback or path.stem
