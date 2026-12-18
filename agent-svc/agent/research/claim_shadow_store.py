"""Private, append-only evidence bundles for disposable claim challenge runs."""

import os
import secrets
import stat
from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator

from ..experimental.knowledge import text_digest
from ..experimental.knowledge_context import StrictRecord
from .claim_baseline import BaselineAllocation, BaselinePreparation
from .claim_report import assess_claim
from .claim_shadow import Arm, ShadowJob, ShadowRun

_MAX_RECEIPT_BYTES = 40 * 1024 * 1024


class ShadowReceiptBundle(StrictRecord):
    schema_version: Literal["claim-shadow-bundle/1"] = "claim-shadow-bundle/1"
    job: ShadowJob
    result: ShadowRun

    @model_validator(mode="after")
    def restore_bindings(self) -> Self:
        if self.job.arm != self.result.arm:
            raise ValueError("shadow result belongs to a different arm")
        captures = {c.snapshot_id: c for c in self.job.baseline_captures}
        if self.result.followup is not None:
            for capture in self.result.followup.captures:
                if capture.snapshot_id in captures:
                    raise ValueError("shadow capture reused an existing identity")
                captures[capture.snapshot_id] = capture
        if any(
            text_digest(capture.text) != capture.digest for capture in captures.values()
        ):
            raise ValueError("shadow capture does not match its digest")
        packets = self.result.prepared_packets
        if packets and (
            self.job.arm != "fixed_packet"
            or self.result.assessments
            or self.result.followup is not None
            or self.result.plan is None
            or self.result.model_attempts_reserved
            != len(packets) + int(not self.result.used_shared_plan)
            or self.result.model_attempts_reserved > self.job.budget.model_attempts
            or len(packets) > 2
        ):
            raise ValueError("invalid fixed-packet preparation")
        for item in self.result.assessments:
            if item.packet.input_digest() != item.attempt.input_digest:
                raise ValueError("shadow verdict does not match its packet")
            if assess_claim(item.packet, item.attempt) != item.finding:
                raise ValueError(
                    "shadow finding does not match its recorded assessment"
                )
        for packet in [*packets, *(item.packet for item in self.result.assessments)]:
            if (packet.scope_id, packet.research_id, packet.policy_version) != (
                self.job.scope_id,
                self.job.research_id,
                self.job.policy_version,
            ):
                raise ValueError("shadow assessment crosses its job boundary")
            for evidence in packet.evidence:
                retained = captures.get(evidence.content_ref.snapshot_id)
                if retained is None:
                    raise ValueError("shadow packet refers to a missing capture")
                evidence.verify_retained_text(retained.text)
        return self


def _filename(scope_id: str, research_id: str, kind: str) -> str:
    # Hash individual identity segments so no delimiter can join two tuples.
    key = text_digest(text_digest(scope_id) + text_digest(research_id) + kind)
    return f"{key}.json"


def _open_private_directory(directory: Path) -> int:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        os.close(fd)
        raise PermissionError("shadow receipt directory must be private to its owner")
    return fd


def write_shadow_receipt(
    directory: Path,
    job: ShadowJob,
    result: ShadowRun,
    *,
    preparation: bool = False,
) -> Path:
    """Write a single private bundle atomically, preserving any prior receipt."""
    bundle = ShadowReceiptBundle(job=job, result=result)
    data = bundle.model_dump_json().encode("utf-8")
    return _publish_receipt(directory, _shadow_filename(job, preparation), data)


def _publish_receipt(directory: Path, filename: str, data: bytes) -> Path:
    if len(data) > _MAX_RECEIPT_BYTES:
        raise ValueError("shadow receipt exceeds its storage allowance")
    temporary = f".receipt-{secrets.token_hex(16)}"
    directory_fd = _open_private_directory(directory)
    try:
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode=0o600,
            dir_fd=directory_fd,
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(
                temporary, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd
            )
        finally:
            os.unlink(temporary, dir_fd=directory_fd)
    finally:
        os.close(directory_fd)
    return directory / filename


def read_shadow_receipt(
    directory: Path,
    *,
    scope_id: str,
    research_id: str,
    arm: Arm,
    preparation: bool = False,
) -> ShadowReceiptBundle:
    """Read an owned receipt and validate the scope and exact evidence bindings."""
    kind = "fixed-packet-preparation" if preparation else arm
    data = _read_receipt(directory, _filename(scope_id, research_id, kind))
    bundle = ShadowReceiptBundle.model_validate_json(data)
    job = bundle.job
    if (job.scope_id, job.research_id, job.arm) != (scope_id, research_id, arm):
        raise ValueError("shadow receipt belongs to another job")
    if bundle.result.prepared_packets and not preparation:
        raise ValueError("packet preparation cannot stand in for an assessed arm")
    return bundle


def _shadow_filename(job: ShadowJob, preparation: bool) -> str:
    if preparation and job.arm != "fixed_packet":
        raise ValueError("only the fixed arm prepares packets")
    kind = "fixed-packet-preparation" if preparation else job.arm
    return _filename(job.scope_id, job.research_id, kind)


def _read_receipt(directory: Path, filename: str) -> bytes:
    directory_fd = _open_private_directory(directory)
    try:
        fd = os.open(
            filename,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise PermissionError("shadow receipt must be a private regular file")
            data = handle.read(_MAX_RECEIPT_BYTES + 1)
    finally:
        os.close(directory_fd)
    if len(data) > _MAX_RECEIPT_BYTES:
        raise ValueError("shadow receipt exceeds its storage allowance")
    return data


def write_baseline_preparation(
    directory: Path, preparation: BaselinePreparation
) -> Path:
    allocation = preparation.allocation
    return _publish_receipt(
        directory,
        _filename(allocation.scope_id, allocation.research_id, "baseline"),
        preparation.model_dump_json().encode("utf-8"),
    )


def read_baseline_preparation(
    directory: Path, allocation: BaselineAllocation
) -> BaselinePreparation:
    raw = _read_receipt(
        directory, _filename(allocation.scope_id, allocation.research_id, "baseline")
    )
    preparation = BaselinePreparation.model_validate_json(raw)
    if preparation.allocation != allocation:
        raise ValueError("baseline receipt belongs to a different allocation")
    job, first = preparation.ordinary_job, preparation.first_pass
    if job is not None and (
        job.arm != "ordinary_followup"
        or (job.scope_id, job.research_id, job.policy_version, job.objective)
        != (
            allocation.scope_id,
            allocation.research_id,
            allocation.policy_version,
            allocation.objective,
        )
        or first is None
        or job.baseline_captures != first.captures
    ):
        raise ValueError(
            "prepared comparison is not bound to retained first-pass input"
        )
    if allocation.reuse_combined_first_pass and (
        job is None
        or not job.baseline_captures
        or any(
            text_digest(capture.text) != capture.digest
            for capture in job.baseline_captures
        )
    ):
        raise ValueError("combined first-pass receipt has no intact captures")
    return preparation


def reserve_baseline_dispatch(directory: Path, allocation: BaselineAllocation) -> None:
    _reserve(
        directory, _filename(allocation.scope_id, allocation.research_id, "baseline")
    )


def reserve_shadow_dispatch(
    directory: Path,
    job: ShadowJob,
    *,
    preparation: bool = False,
) -> None:
    """Fsync an exclusive trial intent before any provider dispatch."""
    _reserve(directory, _shadow_filename(job, preparation))


def _reserve(directory: Path, filename: str) -> None:
    directory_fd = _open_private_directory(directory)
    try:
        try:
            os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("shadow receipt already exists")
        fd = os.open(
            f".{filename}.started",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode=0o600,
            dir_fd=directory_fd,
        )
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
