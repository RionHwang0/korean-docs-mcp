# Excel에서 연간 매출을 확인하고 HWPX에서 인용한 셀 다시 열기

Microsoft의 2025년 손익계산서에는 같은 줄에 매출액이 두 개 있습니다. 둘 다 2025년 수치입니다. 어느 쪽을 연간 매출로 인용할 수 있을까요? `korean-docs-mcp`로 기간 머리글까지 확인한 다음, 식품의약품안전처 HWPX에서 문구 하나를 찾아 원래 표의 병합 셀로 돌아가 봅니다.

## 명령 하나로 결과 확인하기

[uv](https://docs.astral.sh/uv/getting-started/installation/) 설치 후 터미널에서 실행하세요. 예제는 공개 문서 두 개를 임시 폴더에 내려받고, PyPI의 `korean-docs-mcp==0.3.0`을 실제 MCP 서버로 실행합니다. 모델 계정이나 API 키 없이 동작합니다. 처음에는 한국어 분석 모델을 포함해 약 130MB를 설치합니다. [예제 소스](../examples/source_cells.py)

```sh
uv run --python 3.12 --script https://raw.githubusercontent.com/RionHwang0/korean-docs-mcp/main/examples/source_cells.py
```

### 1. 같은 회계연도의 분기 매출과 연간 매출 구분하기

예제는 `Income Statements` 시트의 두 금액을 각각 **2025 회계연도 12개월 매출**이라고 가정하고 `verify_excel_claim`에 넣습니다. 단위는 백만 달러입니다. [Microsoft 손익계산서](https://www.microsoft.com/en-us/Investor/earnings/FY-2025-Q4/income-statements) · [원본 Excel](https://cdn-dynmedia-1.microsoft.com/is/content/microsoftcorp/FinancialStatementFY25q4)

| 금액 셀 | 금액 | 기간을 보여 주는 셀 | 연간 매출이라는 주장 |
| --- | ---: | --- | --- |
| B12 | 76,441 | B6 · Three Months Ended June 30, | `mismatch` · 6월 말까지 3개월 |
| F12 | 281,724 | F6 · Twelve Months Ended June 30, | `match` · 6월 말까지 12개월 |

### 2. HWPX 인용문에서 병합 셀로 돌아가기

예제는 식약처 보도자료에서 `표시기준 및 가이드라인`을 찾습니다. `find_hwpx_cells`가 돌려주는 원문은 **상담창구, 표시기준 및 가이드라인**입니다. 위치는 섹션 0의 네 번째 표, 1행 2열이고 셀은 2행 × 2열에 걸쳐 있습니다. 예제는 반환된 `hwpx:…/0/4/1/2` 참조로 셀을 다시 열어 내용과 위치가 같은지 확인합니다. 참조에는 파일의 SHA-256이 들어 있어 같은 판본에서 인용을 확인할 수 있습니다. [식약처 보도자료](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156792368) · [원본 HWPX](https://www.korea.kr/common/download.do?fileId=198603216&tblKey=GMN)

## Claude나 Cursor에서 직접 질문하기

위의 원본 파일 두 개를 `korean-docs-demo`라는 폴더에 저장하세요. Excel 파일 이름은 `msft-fy25-q4.xlsx`, HWPX는 `food-label.hwpx`로 저장합니다. Claude Code에서는 아래 명령으로 서버를 등록하고 새 세션을 여세요. Claude Desktop과 Cursor용 설정은 README에 있습니다. [클라이언트별 설정](../README.md#setup)

```sh
claude mcp add korean-docs -- uvx korean-docs-mcp@0.3.0
```

첫 질문의 경로를 실제 폴더의 절대 경로로 바꾸세요.

1. “`/절대/경로/korean-docs-demo`를 색인하고 두 파일이 있는지 확인해 줘.”
2. “Excel의 Income Statements 시트에서 B12의 76,441과 F12의 281,724를 각각 2025 회계연도 연간 총매출로 인용할 수 있어? verify_excel_claim으로 값, 백만 달러 단위, 12개월 조건을 검사하고 기간 머리글의 셀 주소를 보여 줘.”
3. “HWPX에서 ‘표시기준 및 가이드라인’을 포함한 표 셀을 찾아 줘. 받은 참조로 셀을 다시 열고 원문, 표 번호, 행·열, 병합 크기를 알려 줘.”

자기 문서에서 예상과 다른 결과가 나오면 공개 가능한 머리글이나 표 구조, 입력한 주장, 기대한 결과와 실제 판정을 남겨 주세요. 민감한 값은 가상 값으로 바꿔도 됩니다. [재현 사례 남기기](https://github.com/RionHwang0/korean-docs-mcp/issues/new)
