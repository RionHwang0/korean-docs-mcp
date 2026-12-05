# Changelog

## 0.3.0

- `verify_excel_claim` checks a figure in an indexed Excel workbook against its
  source cell, metric, unit and reporting period. The result includes the cells
  that support the verdict.
- `find_hwpx_cells` finds text in indexed HWPX tables and returns the source
  cell and its merged span. Pass the returned reference back to the tool to
  reopen that cell in the same version of the document.

## 0.2.0

- **PDF, DOCX, XLSX and PPTX.** PDF is read with unpdf, Office files with
  undoc; both, like unhwp for HWP/HWPX, keep tables as tables.
- **Merged table cells are filled in.** Tables are requested from the parsers
  as HTML (which keeps `rowspan`/`colspan`) and rewritten as Markdown tables
  with a merged cell's text in every row and column it spans, so a search hit
  on one row still names its group (`| 교육 | AI 튜터 | 209 |`). Layout tables
  (a single row, or a stack of full-width cells) become text, and a nested
  table follows the table that holds it. Formatting markup inside cells is
  dropped, which also stops bold markers from splitting words.
- **Optional semantic search** (`korean-docs-mcp[embeddings]`, `--embeddings`):
  a local multilingual model (multilingual-e5-large by default, through
  fastembed/ONNX) adds vectors to the same SQLite file. The keyword ranking is
  kept and the last quarter of the hits goes to semantic matches it missed:
  on KorQuAD this keeps Recall@1 at 0.896 and raises Recall@10 from 0.988 to
  0.995, where rank fusion (RRF) lowered Recall@1. Vectors are recomputed when
  the model changes and added to existing indexes on the next indexing run.
- `search` takes `mode` (`auto`, `keyword`, `vector`, `hybrid`) and reports
  the mode it used.
- New `remove_document` tool: takes a document, or every document under a
  folder, out of the index (files on disk are untouched).
- `list_documents` is paged (`limit`, `offset`, `total`, `next_offset`), and
  `read_document` takes `offset` to continue from a previous `next_offset`.
- Every tool declares MCP annotations (read-only, destructive, idempotent),
  every parameter has a schema description, and the descriptions say when to
  use each tool.
- Titles skip the `Slide N` label of presentations.
- The index format changed (version 2): an index from 0.1 is rebuilt on the
  next `index_documents` call.

## 0.1.1

- Listed in the official MCP Registry as `io.github.RionHwang0/korean-docs-mcp`
  (`server.json`, published from the release workflow). No code changes.

## 0.1.0

- MCP tools `index_documents`, `search`, `read_document`, `list_documents`.
- HWP and HWPX parsed to Markdown with unhwp; tables kept as Markdown tables.
- Chunks keep tables whole; long tables are split by rows with the header
  repeated. Titles skip press-release boilerplate (`보도 시점`, `배포`).
- SQLite FTS5 BM25 over Kiwi morpheme lexemes (kohybrid), title weighted x2.
  KorQuAD 1.0 Recall@1 0.896 vs 0.761 for FTS5's default tokenizer.
- Incremental indexing by modification time, size and SHA-256; deleted files
  are dropped from the index.
