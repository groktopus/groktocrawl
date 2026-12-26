"""Exercise the pinned CLI against loopback with a fake credential."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import droid_nous_review as review

requests: list[tuple[str, str | None, str | None]] = []
MODEL = "fixture-review"
reply = '{"findings":[{"path":"sample.py","summary":"Division by zero."}]}'
reject = False


class FakeLiteLLM(BaseHTTPRequestHandler):
    def log_message(self, *_: object) -> None:
        pass

    def do_POST(self) -> None:
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests.append(
            (self.path, payload.get("model"), self.headers.get("Authorization"))
        )
        if reject:
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"fixture rejection"}}')
            return
        self.send_response(200)
        if payload.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in [
                ({"role": "assistant", "content": reply}, None),
                ({}, "stop"),
            ]:
                chunk = {
                    "id": "fixture",
                    "created": 1,
                    "object": "chat.completion.chunk",
                    "model": MODEL,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {
                    "id": "fixture",
                    "object": "chat.completion",
                    "created": 1,
                    "model": MODEL,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                }
            ).encode()
        )


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), FakeLiteLLM) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base_url = f"http://127.0.0.1:{server.server_port}/v1"
            binary = Path(sys.argv[1]).resolve()
            for prompt in ("candidate pass", "validator pass"):
                assert review.checked_review(
                    review.run_droid(binary, prompt, "fixture-key", base_url, MODEL),
                    {"sample.py"},
                )
            assert (
                requests == [("/v1/chat/completions", MODEL, "Bearer fixture-key")] * 2
            ), requests
            reject = True
            try:
                review.run_droid(
                    binary, "negative test", "fixture-key", base_url, MODEL
                )
            except subprocess.CalledProcessError:
                pass
            else:
                raise AssertionError("provider rejection did not fail closed")
            assert len(requests) >= 3
            print(
                "Both passes used the explicit custom model; authentication rejection failed closed."
            )
        finally:
            server.shutdown()
