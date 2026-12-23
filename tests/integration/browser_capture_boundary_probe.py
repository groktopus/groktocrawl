"""Check the renderer boundary from its controller container.

The script uses only the local browser API and data URLs. It makes no public
network requests and fails unless the renderer can render a local fixture while
unable to reach the controller over loopback or the Compose service name.
"""

from __future__ import annotations

import os

import httpx

API = os.environ.get("BROWSER_BOUNDARY_API", "http://candidate-browser-controller:8012")
CONTROLLER_SOCKET = os.environ.get(
    "BROWSER_BOUNDARY_SOCKET", "/run/browser-control/controller.sock"
)
BLOCKED_TARGETS = (
    "http://127.0.0.1:8012/health",
    f"{API}/health",
)


def _is_gateway_denial(response: object, target: str) -> bool:
    if not isinstance(response, dict) or response.get("success") is not True:
        return False
    result = response.get("result")
    return (
        isinstance(result, dict)
        and result.get("url") == target
        and result.get("http_status") == 403
        and result.get("content_type") == "text/plain"
        and not any(
            key in result for key in ("status", "active_sessions", "process_capacity")
        )
    )


def main() -> None:
    transport = httpx.HTTPTransport(uds=CONTROLLER_SOCKET or None, retries=0)
    with httpx.Client(
        transport=transport, base_url=API, trust_env=False, timeout=45.0
    ) as client:
        # Establish that the target is a real, healthy API endpoint from the
        # controller's trusted side before proving the renderer cannot reach it.
        health = client.get("/health")
        health.raise_for_status()
        if health.json().get("status") != "ok":
            raise RuntimeError("controller health fixture is not healthy")
        created = client.post("/browsers", json={"ttl": 60})
        created.raise_for_status()
        session_id = created.json()["id"]
        try:
            local = client.post(
                f"/browsers/{session_id}/execute",
                json={
                    "action": "navigate",
                    "url": "data:text/html,%3Ctitle%3Elocal-fixture%3C/title%3E",
                },
            )
            local.raise_for_status()
            local_result = local.json()
            if (
                not local_result.get("success")
                or local_result["result"].get("title") != "local-fixture"
            ):
                raise RuntimeError("local browser fixture did not render")
            script = client.post(
                f"/browsers/{session_id}/execute",
                json={"action": "executeScript", "script": "document.title"},
            )
            script.raise_for_status()
            result = script.json()
            if (
                not result.get("success")
                or result["result"].get("script_result") != "local-fixture"
            ):
                raise RuntimeError("local browser script did not read the fixture")

            loopback, controller = BLOCKED_TARGETS
            attempted = client.post(
                f"/browsers/{session_id}/execute",
                json={"action": "navigate", "url": loopback},
            )
            if attempted.status_code != 400:
                raise RuntimeError(
                    "browser API did not reject direct loopback navigation"
                )
            attempted = client.post(
                f"/browsers/{session_id}/execute",
                json={"action": "navigate", "url": controller},
            )
            attempted.raise_for_status()
            if not _is_gateway_denial(attempted.json(), controller):
                raise RuntimeError("renderer reached its controller API")
        finally:
            client.delete(f"/browsers/{session_id}")
    print("protected_browser_boundary=pass")


if __name__ == "__main__":
    main()
