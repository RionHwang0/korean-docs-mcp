from korean_docs_mcp.tables import html_table_to_markdown, replace_html_tables


def rows(markdown):
    return [line for line in markdown.splitlines() if line.startswith("|")]


def test_vertical_merge_is_repeated():
    html = (
        "<table><tr><th>분야</th><th>사업명</th></tr>"
        "<tr><td rowspan='3'>교육</td><td>디지털 교과서</td></tr>"
        "<tr><td>AI 튜터</td></tr><tr><td>교원 연수</td></tr>"
        "<tr><td>복지</td><td>돌봄 지원</td></tr></table>"
    )
    assert rows(html_table_to_markdown(html)) == [
        "| 분야 | 사업명 |",
        "| --- | --- |",
        "| 교육 | 디지털 교과서 |",
        "| 교육 | AI 튜터 |",
        "| 교육 | 교원 연수 |",
        "| 복지 | 돌봄 지원 |",
    ]


def test_horizontal_and_block_merges():
    html = (
        "<table><tr><td>구분</td><td colspan=2>2027년</td></tr>"
        "<tr><td>예산</td><td>10</td><td>12</td></tr></table>"
    )
    assert rows(html_table_to_markdown(html))[0] == "| 구분 | 2027년 | 2027년 |"
    block = (
        "<table><tr><td rowspan=2 colspan=2>A</td><td>b</td></tr>"
        "<tr><td>c</td></tr><tr><td>d</td><td>e</td><td>f</td></tr></table>"
    )
    assert rows(html_table_to_markdown(block)) == [
        "| A | A | b |",
        "| --- | --- | --- |",
        "| A | A | c |",
        "| d | e | f |",
    ]


def test_span_past_the_table_is_clipped():
    html = "<table><tr><td rowspan=9>A</td><td>b</td></tr><tr><td>c</td></tr></table>"
    assert rows(html_table_to_markdown(html)) == ["| A | b |", "| --- | --- |", "| A | c |"]


def test_cell_text_markup_and_pipes():
    html = (
        "<table><tr><td>항목</td><td>내용</td></tr>"
        "<tr><td><strong>신청</strong>&nbsp;자격</td><td>만 19~34세<br>무주택 | 청년</td></tr></table>"
    )
    assert rows(html_table_to_markdown(html))[2] == "| 신청 자격 | 만 19~34세<br>무주택 \\| 청년 |"


def test_layout_tables_become_text():
    single_row = "<table><tr><td>보도 시점</td><td>배포 즉시</td></tr></table>"
    assert html_table_to_markdown(single_row) == "보도 시점 배포 즉시"
    stacked = "<table><tr><td colspan=3>첫째 줄</td></tr><tr><td colspan=3>둘째 줄</td></tr></table>"
    assert html_table_to_markdown(stacked) == "첫째 줄\n\n둘째 줄"


def test_nested_table_follows_its_holder():
    html = (
        "<table><tr><td>바깥</td><td>칸<table><tr><td>안1</td><td>안2</td></tr>"
        "<tr><td>a</td><td>b</td></tr></table></td></tr>"
        "<tr><td>x</td><td>y</td></tr></table>"
    )
    md = html_table_to_markdown(html)
    assert md.index("| 바깥 |") < md.index("| 안1 | 안2 |")
    assert "| a | b |" in md


def test_replace_keeps_surrounding_text():
    markdown = "# 제목\n\n앞 문단\n\n<table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>\n\n뒤 문단\n"
    out = replace_html_tables(markdown)
    assert "<table" not in out
    assert out.index("앞 문단") < out.index("| a | b |") < out.index("뒤 문단")
