from pathlib import Path

from korean_docs_mcp.documents import chunk_markdown, plain_text, title_of

TABLE = "\n".join(
    ["| 분야 | 사업명 | 예산 |", "| :--- | :--- | :--- |"]
    + [f"| 분야{i} | 사업{i} | {i * 10} |" for i in range(40)]
)


def test_table_is_its_own_chunk():
    markdown = f"# 2027년 예산\n\n머리말 문단입니다.\n\n{TABLE[:200].rsplit(chr(10), 1)[0]}\n\n맺음말 문단입니다.\n"
    chunks = chunk_markdown(markdown, max_chars=2000)
    table_chunks = [c for c in chunks if c.text.startswith("|")]
    assert len(table_chunks) == 1
    assert "머리말" not in table_chunks[0].text and "맺음말" not in table_chunks[0].text
    assert all(c.heading == "2027년 예산" for c in chunks)


def test_long_table_repeats_header():
    chunks = chunk_markdown(TABLE, max_chars=300)
    assert len(chunks) > 1
    for chunk in chunks:
        lines = chunk.text.splitlines()
        assert lines[0] == "| 분야 | 사업명 | 예산 |"
        assert lines[1].startswith("| :---")
        assert len(chunk.text) <= 300
    rows = [line for c in chunks for line in c.text.splitlines()[2:]]
    assert len(rows) == 40


def test_paragraphs_are_grouped_up_to_limit():
    paragraphs = [f"{i}번째 문단은 정책 내용을 설명합니다." for i in range(30)]
    chunks = chunk_markdown("\n\n".join(paragraphs), max_chars=200)
    assert len(chunks) > 3
    assert all(len(c.text) <= 200 for c in chunks)
    assert "".join(c.text for c in chunks).count("문단") == 30


def test_offsets_point_into_document():
    markdown = "# 제목\n\n첫 문단.\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n\n끝 문단.\n"
    for chunk in chunk_markdown(markdown):
        assert markdown[chunk.start:].lstrip().startswith(chunk.text.splitlines()[0])


def test_title_skips_press_release_boilerplate():
    markdown = (
        "![image](assets/BIN0001.bmp) 보도자료\n\n"
        "**보도 시점** **배포 즉시** **배포** **2026. 4. 16.(목)**\n\n"
        "**농촌진흥청, 가축분뇨발효액 기준 0.2% 조정 추진**\n\n"
        "- 전문가 회의 결과 반영\n"
    )
    assert title_of(markdown, Path("x.hwp")) == "농촌진흥청, 가축분뇨발효액 기준 0.2% 조정 추진"


def test_title_falls_back_to_file_name():
    assert title_of("| a | b |\n| --- | --- |\n", Path("/tmp/회의록.hwpx")) == "회의록"


def test_plain_text_drops_markup():
    text = plain_text("**굵게**<br>줄바꿈 ![image](assets/a.png)\n| 가 | 나 |\n| :--- | :--- |")
    assert "**" not in text and "assets" not in text and "|" not in text and "---" not in text
    assert "굵게" in text and "줄바꿈" in text
