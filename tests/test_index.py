import os
import shutil
import time
from pathlib import Path

import pytest

from korean_docs_mcp.index import DocumentIndex

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def folder(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copy(FIXTURES / "04_rowspan_groups.hwpx", docs / "budget.hwpx")
    shutil.copy(FIXTURES / "02_simple_table.hwp", docs / "quarterly.hwp")
    (docs / "notes.md").write_text(
        "# 청년 주거 지원 회의\n\n청년의 주거비 부담을 줄이기 위한 지원 방안을 논의했다.\n", encoding="utf-8"
    )
    (docs / "old.txt").write_bytes("국가예산은 매년 국회에서 확정된다.".encode("cp949"))
    (docs / "image.png").write_bytes(b"\x89PNG")
    hidden = docs / ".cache"
    hidden.mkdir()
    (hidden / "skip.md").write_text("숨김 폴더 문서", encoding="utf-8")
    return docs


@pytest.fixture
def index(tmp_path):
    idx = DocumentIndex(tmp_path / "index.sqlite3")
    yield idx
    idx.close()


def names(hits):
    return [Path(h.path).name for h in hits]


def test_indexes_supported_files_only(index, folder):
    report = index.index_folder(folder)
    assert len(report.indexed) == 4
    assert report.failed == []
    assert {Path(d["path"]).name for d in index.documents()} == {"budget.hwpx", "quarterly.hwp", "notes.md", "old.txt"}


def test_search_matches_inflected_forms(index, folder):
    index.index_folder(folder)
    # "청년을" / "주거비" style variations still reach the noun lexemes.
    assert names(index.search("청년들의 주거를"))[0] == "notes.md"
    # cp949 text file is decoded, and 국가예산 is split into 국가 + 예산.
    assert "old.txt" in names(index.search("예산"))


def test_search_returns_tables_whole(index, folder):
    index.index_folder(folder)
    hit = index.search("AI 튜터 예산")[0]
    assert Path(hit.path).name == "budget.hwpx"
    assert hit.text.startswith("| 분야 | 사업명 |")
    assert "| AI 튜터 | 209 |" in hit.text


def test_match_all_and_folder_filter(index, folder, tmp_path):
    index.index_folder(folder)
    assert index.search("청년 버섯", match_all=True) == []
    assert index.search("청년 버섯")
    other = tmp_path / "other"
    other.mkdir()
    (other / "a.md").write_text("청년 정책 메모", encoding="utf-8")
    index.index_folder(other)
    assert set(names(index.search("청년", path_prefix=str(other)))) == {"a.md"}


def test_incremental_update_and_removal(index, folder):
    index.index_folder(folder)
    report = index.index_folder(folder)
    assert report.unchanged == 4 and not report.indexed and not report.updated

    note = folder / "notes.md"
    note.write_text("# 탄소중립 회의\n\n온실가스 감축 목표를 점검했다.\n", encoding="utf-8")
    future = time.time() + 5
    os.utime(note, (future, future))
    (folder / "old.txt").unlink()

    report = index.index_folder(folder)
    assert [Path(p).name for p in report.updated] == ["notes.md"]
    assert [Path(p).name for p in report.removed] == ["old.txt"]
    assert names(index.search("탄소중립")) == ["notes.md"]
    assert index.search("부담") == []


def test_touched_but_identical_file_is_not_reparsed(index, folder):
    index.index_folder(folder)
    future = time.time() + 5
    os.utime(folder / "budget.hwpx", (future, future))
    report = index.index_folder(folder)
    assert report.unchanged == 4 and not report.updated


def test_broken_file_is_reported_not_fatal(index, folder):
    (folder / "broken.hwp").write_bytes(b"not an hwp file")
    report = index.index_folder(folder)
    assert [Path(f["path"]).name for f in report.failed] == ["broken.hwp"]
    assert len(report.indexed) == 4


def test_document_and_chunk_offsets(index, folder):
    index.index_folder(folder)
    path = str(folder / "notes.md")
    doc = index.document(path)
    assert doc["title"] == "청년 주거 지원 회의"
    assert doc["markdown"].startswith("# 청년 주거 지원 회의")
    assert index.chunk_offset(path, 0) == 0
    assert index.chunk_offset(path, 99) is None
    assert index.document(str(folder / "missing.md")) is None


def test_index_survives_reopen(tmp_path, folder):
    db = tmp_path / "persist.sqlite3"
    first = DocumentIndex(db)
    first.index_folder(folder)
    first.close()
    second = DocumentIndex(db)
    assert len(second.documents()) == 4
    assert second.index_folder(folder).unchanged == 4
    second.close()
