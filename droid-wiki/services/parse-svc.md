# parse-svc

Active contributors: Magnus Hedemark

## Purpose

`parse-svc` converts uploaded documents and text formats into markdown plus metadata. The API route in agent-svc handles upload staging and scoped retrieval; parser execution is delegated to the internal parse service. `parse-svc/parse_svc/app.py` selects parsers by filename and content path, applies the configured input-size bound, and returns a structured success/error result.

## Parsing paths

PDF parsing is pagewise and supports OCR fallback; office documents, ebooks and CSV use the `firecrawl-anydoc` conversion library; supported plain-text formats can be passed through. PDF page extraction and OCR workers are split among `parse-svc/parse_svc/pagewise.py`, `parse-svc/parse_svc/native_worker.py` and `parse-svc/parse_svc/ocr_worker.py`. Table and checkpoint support live in `parse-svc/parse_svc/tables.py` and `parse-svc/parse_svc/checkpoints.py`. Coverage metadata distinguishes complete output from partial extraction.

| Source | Responsibility |
|---|---|
| `parse-svc/parse_svc/app.py` | Parse HTTP API, format dispatch and response model |
| `parse-svc/parse_svc/pagewise.py` | Page-oriented PDF processing |
| `parse-svc/parse_svc/native_worker.py` | Native document extraction worker |
| `parse-svc/parse_svc/ocr_worker.py` | OCR worker/fallback |
| `parse-svc/parse_svc/process.py` | Process and conversion orchestration |
| `parse-svc/parse_svc/checkpoints.py`, `parse-svc/parse_svc/tables.py` | Checkpointing and table handling |
| `agent-svc/agent/routes/parse.py` | Public upload, staging, ownership and parser proxy routes |

## Upload integration

The public `/v2/parse` flow is more than a direct multipart proxy: the agent route stages uploaded bytes with owner scope and TTL, forwards scoped requests, and acknowledges staged content only after complete parser output. This permits recovery of partial/interrupted work without exposing the internal parser as a public host service. See [Document extraction and parsing](../features/extraction-parse.md).
