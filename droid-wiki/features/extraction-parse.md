# Document extraction and parsing

Active contributors: Magnus Hedemark

## URL extraction

`POST /v2/extract` accepts URLs, a prompt and optional output schema; `agent-svc/agent/routes/extract.py` creates a job and `agent-svc/agent/worker.py` runs the extraction workflow. Source pages are fetched by scraper-svc, and the configured LLM produces structured output. This is distinct from parsing a user-uploaded file. Job status is retrieved through the extract status route; webhook behavior follows the job contract.

## Uploaded document parsing

`POST /v2/parse` is implemented in `agent-svc/agent/routes/parse.py`. Upload handling stages bytes in Valkey with owner scope, TTL and reservation checks, then calls internal parse-svc. Acknowledgement removes staged data only after the response indicates complete extraction; incomplete results retain the ability to retry within the staging lifetime. The parser service dispatches PDF, office, ebook, CSV and plain-text paths in `parse-svc/parse_svc/app.py`; PDF processing is pagewise with OCR fallback workers.

| Source | Responsibility |
|---|---|
| `agent-svc/agent/routes/extract.py` | URL extraction job API |
| `agent-svc/agent/worker.py` | Extraction worker and model call |
| `agent-svc/agent/routes/parse.py` | Upload staging, scoped parser proxy and acknowledgement |
| `parse-svc/parse_svc/app.py` | Format dispatch and parser response |
| `parse-svc/parse_svc/pagewise.py` | PDF page processing |
| `parse-svc/parse_svc/ocr_worker.py` | OCR fallback worker |
| `parse-svc/parse_svc/native_worker.py` | Native conversion worker |
| `parse-svc/parse_svc/checkpoints.py` | Parsing checkpoints |

Parser metadata includes coverage information; partial output must not be mistaken for a complete parse. See [Parse service](../services/parse-svc.md) and [Research and durable execution](research-durable-execution.md).
