# LightRAG output verification

Contract: [output destination specification](../specs/output-destinations.spec.md). Decision record: [ADR-0085](../adr/0085-add-opt-in-output-destination-adapters.md).

| Boundary | Evidence |
| --- | --- |
| Scheduled and standalone capture | Service tests call the public agent and scrape routes with controlled discovery and scraping. Two scheduled requests inherit deployment defaults, emit job-ID filenames, and share one unchanged source document. The source-disabled destination receives only reports. Unauthorized routing and explicit suppression are exercised. |
| Streaming and durable provenance | Tests exercise the public Answer SSE route and a rejected stream. A rendered durable report fixture verifies artifact-ID filenames, parent run IDs, and evidence snapshot digests at export. |
| Queue and extension | An isolated Valkey server exercises capacity, deduplication, expired claim fencing, persisted retry, and rejection of retargeted entries. A stalled queue fixture exercises the admission bound. A second test adapter uses the common document and dispatcher. |
| Live receiver contract | A disposable LightRAG v1.5.9rc1 server accepted the real adapter request with authenticated text and a stable `file_sources` value, returned a same-file conflict that the adapter recognized, and rejected an invalid key. The model endpoint was isolated on loopback. No polling or production indexing was exercised. |

Producer regression checks cover the legacy agent worker, streaming and synchronous answer behavior, crawl route behavior, and job recovery. The dedicated fixtures exercise the destination handoff at the agent, standalone scrape, Answer SSE, and durable report rendering boundaries. A live provider-backed scheduled run and a production deployment were outside this qualification.

The initial Docker test overlay installed locked Starlette beside the newer
FastAPI from the image, which failed to import. Both runtime workflows now
export the root application dependencies together with the test group.
Inspection of the locked export confirms that it includes the compatible
FastAPI 0.137.2 and Starlette 1.3.1 pair.

Delivery can be disabled by removing destination configuration. An operator changing a receiver's endpoint should use a new name or drain that receiver first. Records admitted to an earlier endpoint are never sent to its replacement.
