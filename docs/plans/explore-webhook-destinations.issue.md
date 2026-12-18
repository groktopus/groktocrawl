# Explore the relationship between webhooks and output destinations

**Type:** Discovery

GroktoCrawl has webhook consumers for async jobs, monitors, and durable research. The proposed output destination system gives operators another way to deliver published content. Determine what relationship between those features would best serve self-hosters and existing webhook consumers.

## Investigation

- Inventory each producer and document who selects the URL, what is sent, how signing and validation work, and how retries, restart recovery, and delivery status behave. Start with [the job sender](../../agent-svc/agent/webhook.py), [monitor delivery](../../agent-svc/agent/monitor.py), and [durable research callbacks](../guides/durable-research.md).
- Compare viable options, including independent systems, shared internal components, and a webhook destination adapter. For each, document external compatibility, effects on already queued deliveries, operator experience, network trust boundaries, and maintenance cost.
- Trace three scenarios through each option. A caller requests a legacy completion callback, a monitor reports a change, and a scheduled research report goes to a self-hoster's custom receiver.

## Completion criteria

- The issue contains a source-backed inventory and a comparison tied to the three scenarios.
- The comparison records incompatible changes, any migration burden, unknowns, and a recommendation for maintainer review.
- Implementation and adoption decisions belong to a later decision record. This investigation can proceed independently of the LightRAG release.
