"""Every supported format comes out as Markdown with merged table cells filled in."""

from pathlib import Path

import pytest

from korean_docs_mcp.documents import load_markdown, title_of

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("name", ["04_rowspan_groups.hwp", "04_rowspan_groups.hwpx"])
def test_hwp_merged_cells_are_repeated(name):
    md = load_markdown(FIXTURES / name)
    assert "| 교육 | AI 튜터 | 209 |" in md
    assert "| 디지털 | 데이터 댐 | 244 |" in md
    assert "<table" not in md


@pytest.mark.parametrize("name", ["plan.docx", "plan.pdf"])
def test_docx_and_pdf(name):
    md = load_markdown(FIXTURES / name)
    assert "| 교육 | AI 튜터 | 209 |" in md
    assert "| 복지 | 주거 급여 | 287 |" in md
    assert "시범 학교" in md
    assert "<table" not in md
    assert title_of(md, FIXTURES / name).replace(" ", "") == "2027년교육분야사업계획"


def test_xlsx():
    md = load_markdown(FIXTURES / "budget.xlsx")
    assert "| 교육 | AI 튜터 | 209 |" in md
    assert "| 복지 | 주거 급여 | 287 |" in md


def test_pptx_title_skips_slide_label():
    md = load_markdown(FIXTURES / "brief.pptx")
    assert "월 최대 20만 원" in md
    assert title_of(md, FIXTURES / "brief.pptx") == "청년 주거 지원 사업 개요"
