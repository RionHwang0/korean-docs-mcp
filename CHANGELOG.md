# Changelog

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
