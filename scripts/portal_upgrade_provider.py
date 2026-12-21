#!/usr/bin/env python3
"""Private, deterministic HTTP providers for the published-port upgrade rehearsal."""

import json
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

SOURCE = "https://portal-rehearsal.example/documentation"
TEXT = (
    "The demonstration library opens at nine on weekdays. The reference schedule "
    "lists general reading room hours, and visitors can consult the same schedule "
    "at the library entrance. The demonstration is a fixed synthetic document."
)


def complete(messages):
    try:
        request = json.loads(messages[-1]["content"])
    except (ValueError, TypeError):
        request = None
    if not isinstance(request, dict):
        return "The demonstration library opens at nine on weekdays [1]."
    if request.get("planning"):
        return {
            "reasoning": "Use the controlled reference schedule.",
            "research_strategy": "deep",
            "focused_queries": [request["objective"]],
        }
    if "sources" in request and "objective" in request:
        line = request["sources"][0]["lines"][0]["text"].rstrip()
        return {
            "schema_version": "research-construction/4",
            "evidence": [{"source_index": 1, "start_line": 1, "end_line": 1}],
            "claims": [
                {
                    "text": f"The captured reference schedule states: {line}",
                    "qualifiers": ["Single synthetic reference schedule"],
                    "temporal_scope": "historical",
                    "supported_by": [1],
                    "contradicted_by": [],
                }
            ],
            "answer_claim_index": 1,
            "answer_status": "answered",
            "conflicts": [],
        }
    if "checks" in request:
        return {
            "schema_version": "model-review-batch/1",
            "decisions": [
                {
                    "check_index": check["check_index"],
                    "outcome": "supported"
                    if check["check_type"] == "assessment"
                    else "pass",
                    "reason": "Synthetic rehearsal response.",
                }
                for check in request["checks"]
            ],
        }
    return {
        "schema_version": "model-review-decision/1",
        "input_digest": request["input_digest"],
        "outcome": "supported" if request["check_type"] == "assessment" else "pass",
        "reason": "Synthetic rehearsal response.",
    }


class Provider(BaseHTTPRequestHandler):
    counts: Counter[str] = Counter()

    def log_message(self, *_args):
        return

    def reply(self, status, value, media_type="application/json"):
        body = json.dumps(value).encode() if media_type == "application/json" else value
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in {"/", "/health"}:
            self.reply(200, {"status": "ok"})
        elif path == "/counts":
            self.reply(200, self.counts)
        elif path == "/search":
            self.counts["search"] += 1
            self.reply(
                200,
                {
                    "results": [
                        {"url": SOURCE, "title": "Reference schedule", "content": TEXT}
                    ],
                    "number_of_results": 1,
                    "engines": [{"name": "rehearsal", "results": 1}],
                },
            )
        elif path == "/v1/models":
            self.reply(200, {"data": [{"id": "upgrade-rehearsal"}]})
        else:
            self.reply(404, {})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/scrape" and data.get("url") == SOURCE:
            self.counts["capture"] += 1
            self.reply(
                200,
                {
                    "success": True,
                    "data": {
                        "url": SOURCE,
                        "markdown": TEXT,
                        "preserved_html": f"<p>{TEXT}</p>",
                        "preserved_url": SOURCE,
                        "metadata": {"title": "Reference schedule"},
                    },
                },
            )
        elif self.path == "/v1/chat/completions":
            self.counts["model"] += 1
            try:
                content = complete(data["messages"])
            except (KeyError, IndexError, TypeError, ValueError):
                self.counts["invalid_model_request"] += 1
                self.reply(422, {"error": "Unsupported rehearsal model request"})
                return
            if not isinstance(content, str):
                content = json.dumps(content)
            if data.get("stream"):
                frames = [
                    {
                        "choices": [
                            {"delta": {"content": content}, "finish_reason": None}
                        ]
                    },
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ]
                encoded = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
                self.reply(
                    200, (encoded + "data: [DONE]\n\n").encode(), "text/event-stream"
                )
            else:
                self.reply(
                    200,
                    {
                        "model": "upgrade-rehearsal",
                        "choices": [
                            {"message": {"content": content}, "finish_reason": "stop"}
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                    },
                )
        else:
            self.reply(404, {})


if __name__ == "__main__":
    with HTTPServer(("0.0.0.0", 8090), Provider) as server:
        server.serve_forever()
