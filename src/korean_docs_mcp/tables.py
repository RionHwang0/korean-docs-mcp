"""Turn HTML tables into Markdown tables in which merged cells are filled in.

The parsers can write a table with merged cells either as a Markdown table,
where a merged cell's text sits in its first cell and the cells it spans are
empty, or as an HTML table with ``rowspan``/``colspan``. Neither suits search:
a row under a vertical merge (``| | AI 튜터 | 209 |``) no longer says which
group it belongs to, and HTML is noisy to index and to read in a short chunk.

So the parsers are asked for HTML, and every table is rewritten here as a
Markdown table with a merged cell's text repeated in each position it covers:

    | 교육 | 디지털 교과서 | 495 |
    | 교육 | AI 튜터 | 209 |

Tables used for layout rather than data are written as text, the way the
parsers' own Markdown mode does: a table with a single row, or one whose every
row is a single cell spanning the full width. A table nested in a cell is
written after the table that holds it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import List, Optional


@dataclass
class _Cell:
    text: List[str] = field(default_factory=list)
    rowspan: int = 1
    colspan: int = 1

    def value(self) -> str:
        joined = "".join(self.text)
        parts = [" ".join(part.split()) for part in joined.split("\n")]
        return "<br>".join(part for part in parts if part)


@dataclass
class _Table:
    rows: List[List[_Cell]] = field(default_factory=list)
    nested: List["_Table"] = field(default_factory=list)


def _span(value: Optional[str]) -> int:
    try:
        return max(1, min(int(value or 1), 1000))
    except ValueError:
        return 1


class _TableParser(HTMLParser):
    """Parses one ``<table>`` element, nested tables included."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: List[_Table] = []
        self.cells: List[Optional[_Cell]] = []
        self.root: Optional[_Table] = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table":
            table = _Table()
            if self.stack:
                self.stack[-1].nested.append(table)
            else:
                self.root = table
            self.stack.append(table)
            self.cells.append(None)
        elif not self.stack:
            return
        elif tag == "tr":
            self.stack[-1].rows.append([])
            self.cells[-1] = None
        elif tag in ("td", "th"):
            table = self.stack[-1]
            if not table.rows:
                table.rows.append([])
            cell = _Cell(rowspan=_span(attrs.get("rowspan")), colspan=_span(attrs.get("colspan")))
            table.rows[-1].append(cell)
            self.cells[-1] = cell
        elif tag == "br":
            self._text("\n")
        elif tag in ("p", "div", "li") and self.cells and self.cells[-1] is not None:
            if self.cells[-1].text:
                self._text("\n")

    def handle_startendtag(self, tag, attrs):
        if tag == "br":
            self._text("\n")
        else:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "table" and self.stack:
            self.stack.pop()
            self.cells.pop()
        elif tag in ("td", "th") and self.cells:
            self.cells[-1] = None

    def handle_data(self, data):
        self._text(data)

    def _text(self, text: str) -> None:
        if self.cells and self.cells[-1] is not None:
            self.cells[-1].text.append(text)


def _escape(text: str) -> str:
    return text.replace("|", "\\|")


def _render(table: _Table) -> str:
    rows = [row for row in table.rows if row]
    blocks: List[str] = []
    if rows:
        blocks.append(_render_rows(rows))
    for nested in table.nested:
        rendered = _render(nested)
        if rendered:
            blocks.append(rendered)
    return "\n\n".join(block for block in blocks if block)


def _render_rows(rows: List[List[_Cell]]) -> str:
    # Place every cell on the grid; a merge fills every position it covers.
    grid: List[List[Optional[str]]] = []
    for row_index, row in enumerate(rows):
        while len(grid) <= row_index:
            grid.append([])
        column = 0
        for cell in row:
            while column < len(grid[row_index]) and grid[row_index][column] is not None:
                column += 1
            value = cell.value()
            for r in range(row_index, min(row_index + cell.rowspan, len(rows))):
                while len(grid) <= r:
                    grid.append([])
                line = grid[r]
                if len(line) < column + cell.colspan:
                    line.extend([None] * (column + cell.colspan - len(line)))
                for c in range(column, column + cell.colspan):
                    line[c] = value
            column += cell.colspan
    width = max((len(line) for line in grid), default=0)
    if width == 0:
        return ""
    grid = [line + [None] * (width - len(line)) for line in grid]

    # Layout tables: one row, or a stack of full-width cells -> text.
    full_width = all(len(row) == 1 and row[0].colspan >= width for row in rows)
    if len(rows) == 1 or full_width:
        texts: List[str] = []
        for line in grid:
            seen: List[str] = []
            for value in line:
                if value and (not seen or seen[-1] != value):
                    seen.append(value)
            if seen:
                texts.append(" ".join(seen))
        return "\n\n".join(texts)

    out = []
    for index, line in enumerate(grid):
        out.append("| " + " | ".join(_escape(value or "") for value in line) + " |")
        if index == 0:
            out.append("|" + " --- |" * width)
    return "\n".join(out)


def html_table_to_markdown(html: str) -> str:
    parser = _TableParser()
    parser.feed(html)
    parser.close()
    return _render(parser.root) if parser.root else ""


_TABLE_TAG = re.compile(r"<(/?)table\b[^>]*>", re.IGNORECASE)


def replace_html_tables(markdown: str) -> str:
    """Rewrite every top-level ``<table>…</table>`` in ``markdown`` as Markdown."""
    pieces: List[str] = []
    depth = 0
    start = 0
    last = 0
    for match in _TABLE_TAG.finditer(markdown):
        closing = match.group(1) == "/"
        if not closing:
            if depth == 0:
                start = match.start()
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                pieces.append(markdown[last:start])
                converted = html_table_to_markdown(markdown[start:match.end()])
                pieces.append(f"\n\n{converted}\n\n" if converted else "\n\n")
                last = match.end()
    pieces.append(markdown[last:])
    return re.sub(r"\n{3,}", "\n\n", "".join(pieces))
