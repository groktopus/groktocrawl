"""Synthetic loopback provider used only by the public hosted image job."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

marker = "AURORA_INVITATION_ONLY"
preliminary = "The announcement describes the Aurora library as generally available."
original_url = "https://fixtures.example.com/aurora/announcement"
check_url = "https://fixtures.example.com/aurora/eligibility"
proposal = {
    "claim": "The synthetic Aurora library release is generally available.",
    "relevance": "Eligibility determines who can use the release.",
    "alternatives": ["The release is invitation-only."],
    "disconfirming_or_narrowing_evidence": "Find eligibility restrictions in the release notes.",
    "obligation": {
        "authority": "Official synthetic release notes",
        "temporal_scope": "The current release",
        "applicability": "All users",
        "independence": "The release publisher is the source",
    },
}
requests_by_arm = {"fixture": []}


def fixture(arm):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send_json(self, payload):
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == "/search":
                query = parse_qs(parsed.query).get("q", [""])[0]
                expected_query = (
                    f"{proposal['claim']} {proposal['disconfirming_or_narrowing_evidence']}"
                )
                url = check_url if query == expected_query else original_url
                requests_by_arm[arm].append(("search", url))
                self.send_json(
                    {
                        "engines": [{"results": 1}],
                        "results": [
                            {
                                "url": url,
                                "title": "Aurora fixture",
                                "content": "Aurora release documentation",
                            }
                        ],
                    }
                )
            else:
                self.send_json({"status": "ok", "playwright": False})

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if self.path == "/scrape":
                url = payload["url"]
                if url == "https://fixtures.example.com/aurora/shadow-only-error":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"Malformed synthetic scraper response")
                    return
                assert url in (original_url, check_url)
                content = (
                    f"{marker}. The release is a private preview, and enrollment is limited to selected users. "
                    "The public release notes expressly exclude general availability."
                    if url == check_url
                    else preliminary
                )
                requests_by_arm[arm].append(("scrape", url))
                self.send_json(
                    {
                        "success": True,
                        "data": {
                            "markdown": content,
                            "source": "fixture",
                            "metadata": {
                                "title": "Aurora release notes",
                                "sourceURL": url,
                            },
                        },
                    }
                )
                return
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            system = payload["messages"][0]["content"]
            user = payload["messages"][-1]["content"]
            model = payload["model"]
            if "claim-challenge-proposals/1" in system:
                stage = "challenge_planner"
                result = {
                    "schema_version": "claim-challenge-proposals/1",
                    "proposals": [proposal],
                }
            elif "claim-challenge-verdict/1" in system:
                stage = "challenge_verifier"
                assert model == "fixture-verifier"
                packet = json.loads(user)
                decisive = [
                    item["span_id"]
                    for item in packet["evidence"]
                    if marker in item["text"]
                ]
                result = {
                    "schema_version": "claim-challenge-verdict/1",
                    "verdict": "contradicted" if decisive else "insufficient",
                    "evidence_span_ids": decisive,
                    "contradiction_span_ids": decisive,
                    "confidence": 97,
                    "reason": "The eligibility note settles the availability question."
                    if decisive
                    else "An announcement alone provides insufficient evidence.",
                }
            elif "Use the provided passage IDs" in system:
                stage = "fixed_control"
                packet = json.loads(user)
                assert set(packet) == {"claim", "obligation", "evidence"}
                result = (
                    "The announcement supports a provisional availability claim only."
                )
            elif "topics array" in user:
                stage = "gap"
                result = {"topics": ["fixture ordinary gap"]}
            elif "research planning agent" in system or "focused_queries" in system:
                stage = "planner"
                result = {
                    "focused_queries": ["fixture ordinary plan"],
                    "research_strategy": "deep",
                    "reasoning": "fixture",
                }
            else:
                stage = "synthesis"
                result = preliminary + " [1]"
            requests_by_arm[arm].append((stage, model))
            self.send_json(
                {
                    "model": model,
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(result)
                                if isinstance(result, dict)
                                else result
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            )

    return Handler


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8085), fixture("fixture")).serve_forever()
