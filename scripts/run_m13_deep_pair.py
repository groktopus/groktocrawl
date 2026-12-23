#!/usr/bin/env python3
"""Collect one paired, ungraded public-API measurement on disposable services."""

import argparse
import hashlib
import json
import os
import re
import stat
import time
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .prepare_m13_work_order import read_launch_manifest, read_launch_step

Arm = Literal["control", "treatment"]
_TERMINAL = {"cancelled", "completed", "failed"}
_ACTIVE = {"processing", "retry_scheduled"}
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_ACCOUNTING_REQUEST_TIMEOUT = 5


class RequestFields(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", frozen=True)
    objective: str = Field(min_length=1, max_length=100_000)
    total_credits: int = Field(ge=1, le=100)
    deadline_ms: int = Field(ge=1, le=300_000)


def _read_json(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    with client.stream(method, path, **kwargs) as response:
        response.raise_for_status()
        body = bytearray()
        for part in response.iter_bytes(chunk_size=65536):
            body.extend(part)
            if len(body) > _MAX_RESPONSE_BYTES:
                raise ValueError("response exceeds private receipt size limit")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    return result


def _verify_revision(client: httpx.Client, expected: str) -> None:
    runtime = _read_json(client, "GET", "/health").get("runtime")
    if not isinstance(runtime, dict):
        raise ValueError(
            "Authenticated runtime diagnostics are required for revision verification"
        )
    if runtime.get("revision") != expected:
        raise ValueError("disposable service does not report its allocated revision")


def write_receipt(path: Path, payload: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def deep_request(question: str, credits: int) -> dict:
    return {
        "prompt": question,
        "search_type": "deep",
        "stream": False,
        "force_fresh": True,
        "max_credits": credits,
    }


def _settle_admitted_job(client: httpx.Client, job_id: str) -> str | None:
    path = f"/v2/agent/{job_id}"
    # Cancellation may have raced a terminal job or succeeded without a reply.
    with suppress(ValueError, httpx.HTTPError):
        _read_json(client, "DELETE", path, timeout=_ACCOUNTING_REQUEST_TIMEOUT)
    try:
        state = _read_json(
            client, "GET", path, timeout=_ACCOUNTING_REQUEST_TIMEOUT
        ).get("status")
    except (ValueError, httpx.HTTPError):
        return None
    return state if isinstance(state, str) and state in _TERMINAL else None


def _measure(
    client: httpx.Client, directory: Path, arm: Arm, fields: RequestFields
) -> None:
    start = time.monotonic()
    deadline = start + fields.deadline_ms / 1000
    job_id = None
    result = None
    status = "unavailable"

    def request(method: str, path: str, **kwargs) -> dict:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("paired request budget exhausted")
        return _read_json(client, method, path, timeout=remaining, **kwargs)

    try:
        response = request(
            "POST",
            "/v2/agent",
            json=deep_request(fields.objective, fields.total_credits),
        )
        if response.get("success") is not True or not isinstance(
            response.get("id"), str
        ):
            raise ValueError("submission returned no accepted job")
        job_id = str(UUID(response["id"]))
        write_receipt(directory / f"{arm}.admitted.json", {"job_id": job_id})
        while True:
            polled = request("GET", f"/v2/agent/{job_id}")
            state = polled.get("status")
            if time.monotonic() > deadline:
                raise TimeoutError("job was observed after the deadline")
            if not isinstance(state, str):
                raise ValueError("unexpected deep job status")
            if state in _TERMINAL:
                status, result = state, polled
                break
            if state not in _ACTIVE:
                raise ValueError("unexpected deep job status")
            time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
    except (TimeoutError, httpx.TimeoutException):
        status = "deadline"
    except (ValueError, httpx.HTTPError):
        status = "submission_unconfirmed" if job_id is None else "poll_unavailable"

    receipt = {
        "job_id": job_id,
        "status": status,
        "elapsed_ms": round((time.monotonic() - start) * 1000),
        "terminal_response": result,
    }
    if job_id is not None and status in {"deadline", "poll_unavailable"}:
        # Keep the measured outcome and latency as observed at the trial boundary.
        # A later terminal state can settle the meter, but cannot supply a report.
        accounting_status = _settle_admitted_job(client, job_id)
        if accounting_status is not None:
            receipt["accounting_terminal_status"] = accounting_status
    write_receipt(directory / f"{arm}.json", receipt)


def run_pair(
    launch_dir: Path,
    launch_sha256: str,
    trial_id: str,
    control: httpx.Client,
    treatment: httpx.Client,
) -> None:
    manifest = read_launch_manifest(launch_dir, launch_sha256)
    incumbent = manifest["baseline_revision"]
    candidate = manifest["candidate_revision"]
    if (
        not all(
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value)
            for value in (incumbent, candidate)
        )
        or incumbent == candidate
    ):
        raise ValueError("deep pair needs distinct immutable revisions")
    raw, order = read_launch_step(
        launch_dir,
        manifest_sha256=launch_sha256,
        candidate_revision=candidate,
        trial_id=trial_id,
        step_number=3,
    )
    fields = RequestFields.model_validate_json(raw)
    _verify_revision(control, incumbent)
    _verify_revision(treatment, candidate)

    directory = launch_dir / "receipts" / f"deep-{trial_id}"
    # The private reservation survives any crash. A prior dispatch is ambiguous
    # until the saved admission and isolated job store have been reconciled.
    parent_fd = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(parent_fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError(
                "launch receipt directory must be private to its owner"
            )
        os.mkdir(directory.name, mode=0o700, dir_fd=parent_fd)
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)

    ordered: list[tuple[Arm, httpx.Client]] = [
        ("control", control),
        ("treatment", treatment),
    ]
    if order.mode == "targeted_followup":
        ordered.reverse()
    write_receipt(
        directory / "assignment.json",
        {
            "trial_id": trial_id,
            "launch_sha256": launch_sha256,
            "allocation_sha256": hashlib.sha256(raw).hexdigest(),
            "baseline_revision": incumbent,
            "candidate_revision": candidate,
            "order": [arm for arm, _ in ordered],
        },
    )
    for arm, client in ordered:
        _measure(client, directory, arm, fields)
    _verify_revision(control, incumbent)
    _verify_revision(treatment, candidate)
    write_receipt(directory / "verified.json", {"endpoint_revisions_verified": True})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch-dir", required=True, type=Path)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--trial", required=True)
    parser.add_argument("--control-port", required=True, type=int)
    parser.add_argument("--treatment-port", required=True, type=int)
    args = parser.parse_args()
    ports = (args.control_port, args.treatment_port)
    if ports[0] == ports[1] or not all(1 <= port <= 65535 for port in ports):
        parser.error("supply distinct loopback ports for the disposable services")
    try:
        with ExitStack() as stack:
            clients = []
            for arm, port in zip(("CONTROL", "TREATMENT"), ports, strict=True):
                key = os.environ.get(f"GROKTOCRAWL_M13_{arm}_API_KEY", "")
                if not key:
                    raise ValueError("an isolated API credential is missing")
                clients.append(
                    stack.enter_context(
                        httpx.Client(
                            base_url=f"http://127.0.0.1:{port}",
                            headers={"Authorization": f"Bearer {key}"},
                            timeout=10.0,
                            trust_env=False,
                            follow_redirects=False,
                        )
                    )
                )
            control, treatment = clients
            run_pair(
                args.launch_dir, args.launch_sha256, args.trial, control, treatment
            )
    except (OSError, ValueError, httpx.HTTPError) as error:
        parser.exit(
            2, f"Deep pair did not finish verification ({type(error).__name__}).\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
