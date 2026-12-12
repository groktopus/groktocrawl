"""Restore an authenticated, settled prefix of the same free-search launch."""

import hashlib
import json
import re
import stat
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from m13_capped_search_policy import FREE_WEB_ENGINE, FREE_WEB_SEARCH_LIMIT

MAX_PREFIX_BYTES = 128 * 1024 * 1024


def load(path):
    return json.loads(path.read_bytes())


def trial_id(row):
    return f"{row['case_id']}-{row['repetition']:02d}"


def restore(root, manifest, launch_sha, path, admitted):
    with TemporaryDirectory(prefix=".settled-free-prefix.", dir=root) as temporary:
        staged = Path(temporary)
        retained = restore_into(staged, manifest, launch_sha, path, admitted)
        for name in ("trial-status", "trials"):
            (staged / name).rename(root / name)
    return retained


def restore_into(root, manifest, launch_sha, path, admitted):
    recovery = admitted.get("recover_components", False)
    if type(recovery) is not bool:
        raise ValueError("Invalid free-search component recovery policy")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_uid != root.stat().st_uid
        or info.st_size > MAX_PREFIX_BYTES
    ):
        raise ValueError("A bounded owner-private prefix is required")
    with path.open("rb") as file:
        if (
            hashlib.file_digest(file, "sha256").hexdigest()
            != admitted["archive_sha256"]
        ):
            raise ValueError("Free-search prefix digest differs from the policy")
        file.seek(0)
        count = admitted["terminal_pairs"]
        if type(count) is not int or not 0 < count < len(manifest["trials"]):
            raise ValueError("Free-search prefix length is invalid")
        retained = manifest["trials"][:count]
        pair_ids = {trial_id(row) for row in retained}
        if len(pair_ids) != count:
            raise ValueError("The prefix has repeated trial identities")
        journals = {
            f"{pair}.{suffix}.json"
            for pair in pair_ids
            for suffix in ("intent", "result")
        }
        journals.add("runner-terminal.private.json")
        seen = set()
        with tarfile.open(fileobj=file, mode="r:") as archive:
            members = archive.getmembers()
            for entry in members:
                member_path = PurePosixPath(entry.name)
                parts = member_path.parts
                permitted = (
                    parts in (("trials",), ("trial-status",))
                    or (
                        len(parts) >= 2
                        and parts[0] == "trials"
                        and parts[1] in pair_ids
                    )
                    or (
                        len(parts) == 2
                        and parts[0] == "trial-status"
                        and (
                            parts[1] in journals
                            or re.fullmatch(
                                r"prior-terminal(?:-[0-9]{2}(?:-recovered)?)?\.private\.json",
                                parts[1],
                            )
                        )
                    )
                )
                if (
                    member_path.is_absolute()
                    or ".." in parts
                    or member_path in seen
                    or not permitted
                    or not (entry.isfile() or entry.isdir())
                ):
                    raise ValueError("Unexpected member in the retained prefix")
                seen.add(member_path)
                entry.mode = 0o700 if entry.isdir() else 0o600
            if sum(entry.size for entry in members) > MAX_PREFIX_BYTES:
                raise ValueError("Expanded free-search prefix is too large")
            archive.extractall(root, filter="data")

    observed = root / "trial-status"
    terminal_path = observed / "runner-terminal.private.json"
    terminal = load(terminal_path)
    expected_outcomes = {"receipt_collected": count}
    if recovery:
        expected_outcomes = {
            "receipt_collected": count - 1,
            "terminal_evidence_incomplete": 1,
        }
    stop = terminal["stop_reason"]
    allowed_stops = (
        {"alternate_serving_unavailable"}
        if recovery
        else {
            "alternate_discovery_unavailable",
            "alternate_serving_unavailable",
            "component_recovery_complete",
        }
    )
    if (
        terminal["launch_sha256"] != launch_sha
        or terminal["brave_attempts"] != 0
        or stop not in allowed_stops
        or terminal["trial_outcomes"] != expected_outcomes
    ):
        raise ValueError("Only a settled zero-Brave route stop can be continued")
    attempts = 0
    unavailable = False
    for row in retained:
        pair = trial_id(row)
        last = pair == trial_id(retained[-1])
        outcome = (
            "terminal_evidence_incomplete" if recovery and last else "receipt_collected"
        )
        if load(observed / f"{pair}.intent.json") != {
            "trial": pair,
            "launch_sha256": launch_sha,
        } or load(observed / f"{pair}.result.json") != {
            "trial": pair,
            "outcome": outcome,
        }:
            raise ValueError("Retained trial journal does not match the launch")
        trial = root / "trials" / pair
        receipts = trial / "receipts" / f"deep-{pair}"
        assignment = load(receipts / "assignment.json")
        expected = {
            "trial_id": pair,
            "launch_sha256": launch_sha,
            "allocation_sha256": row["allocation_sha256"],
            "candidate_revision": manifest["candidate_revision"],
            "baseline_revision": manifest["baseline_revision"],
        }
        if any(assignment.get(k) != v for k, v in expected.items()) or load(
            receipts / "verified.json"
        ) != {"endpoint_revisions_verified": True}:
            raise ValueError("Retained endpoints do not match the launch")
        settled = settled_pair_searches(trial, pair)
        attempts += sum(len(rows) for rows in settled.values())
        if last:
            if recovery:
                interrupted_component(trial, pair)
            if stop == "component_recovery_complete" and load(
                trial / "prior-component-attempt" / "recovery-result.json"
            ) != {
                "trial": pair,
                "launch_sha256": launch_sha,
                "outcome": "receipt_collected",
            }:
                raise ValueError("Component recovery lacks its terminal record")
            unavailable = any(
                not delivered
                for rows in settled.values()
                for delivered in rows.values()
            )
    if (
        not unavailable
        or attempts != admitted["settled_free_attempts"]
        or attempts + 7 * (len(manifest["trials"]) - count) + (3 if recovery else 0)
        > FREE_WEB_SEARCH_LIMIT
    ):
        raise ValueError(
            "Retained usage does not match the admitted free-search budget"
        )
    historical = observed.glob("prior-terminal*.private.json")
    for path in historical:
        previous = load(path)
        older = previous["trial_outcomes"].get("receipt_collected", 0)
        if (
            previous["launch_sha256"] != launch_sha
            or previous["brave_attempts"] != 0
            or not 0 < older < count
        ):
            raise ValueError("Retained stop history does not match the settled prefix")
    suffix = "-recovered" if stop == "component_recovery_complete" else ""
    destination = observed / f"prior-terminal-{count:02d}{suffix}.private.json"
    if destination.exists():
        raise ValueError("Duplicate free-search terminal record")
    terminal_path.rename(destination)
    return retained


def settled_pair_searches(trial, pair):
    windows = {
        "components": (trial / "component-meter" / "search", 3),
        **{
            arm: (trial / "meter" / arm / "search", 2)
            for arm in ("control", "treatment")
        },
    }
    settled = {}
    for arm, (directory, limit) in windows.items():
        entries = list(directory.iterdir())
        names = {f.name for f in entries}
        tokens = {
            name.removesuffix(".intent.json")
            for name in names
            if name.endswith(".intent.json")
        }
        if (
            any(not f.is_file() or f.is_symlink() for f in entries)
            or any(not re.fullmatch(r"[a-f0-9]{32}", token) for token in tokens)
            or names
            != {
                f"{token}.{suffix}"
                for token in tokens
                for suffix in ("intent.json", "json")
            }
            or len(tokens) > limit
        ):
            raise ValueError("Free-search requests are ambiguous or exceed the window")
        result = {}
        for token in sorted(tokens):
            intent = load(directory / f"{token}.intent.json")
            receipt = load(directory / f"{token}.json")
            delivered = receipt["delivered"]
            if (
                intent != {"endpoint": FREE_WEB_ENGINE}
                or type(delivered) is not bool
                or receipt["upstream_status"] != 200
                or receipt["failure_kind"]
                != (None if delivered else "provider_unavailable")
            ):
                raise ValueError(
                    "Free-search receipt is not an explicit settled response"
                )
            result[token] = delivered
        settled[f"{pair}:{arm}"] = result
    return settled


def interrupted_component(trial, pair):
    """Identify a settled preparation with no dispatched component searches or comparisons."""
    directory = trial / "component-meter"
    if (
        (trial / "prior-component-attempt").exists()
        or {path.name for path in directory.iterdir()} != {"model", "search"}
        or any((directory / "search").iterdir())
        or not any(
            not delivered
            for arm, entries in settled_pair_searches(trial, pair).items()
            if arm.rsplit(":", 1)[1] != "components"
            for delivered in entries.values()
        )
    ):
        raise ValueError(
            "Recovery requires a settled serving refusal and an untouched search window"
        )

    receipts = trial / "receipts"
    preparation = [
        marker
        for marker in receipts.iterdir()
        if marker.name not in {f"deep-{pair}", f"combined-{pair}"}
    ]
    if (
        len(preparation) != 1
        or not re.fullmatch(r"\.[0-9a-f]{64}\.json\.started", preparation[0].name)
        or not preparation[0].is_file()
        or preparation[0].stat().st_size != 0
    ):
        raise ValueError(
            "The interrupted preparation already produced decision evidence"
        )
    if any(
        load(receipts / f"deep-{pair}" / f"{arm}.json")["status"] != "completed"
        for arm in ("control", "treatment")
    ):
        raise ValueError(
            "The retained serving comparison must have completed both arms"
        )

    model = directory / "model"
    files = {path.name for path in model.iterdir()}
    intents = {
        name.removesuffix(".intent.json")
        for name in files
        if name.endswith(".intent.json")
    }
    if len(intents) != 1 or files != {
        f"{token}.{suffix}" for token in intents for suffix in ("intent.json", "json")
    }:
        raise ValueError("The interrupted preparation has unaccounted model requests")
    (token,) = intents
    intent = load(model / f"{token}.intent.json")
    response = load(model / f"{token}.json")
    if (
        not re.fullmatch(r"[0-9a-f]{32}", token)
        or response.get("upstream_status") != 200
        or response.get("delivered") is not True
        or response.get("requested_model") != intent["model"]
        or any(
            type(response.get(field)) is not int or response[field] < 0
            for field in ("input_tokens", "output_tokens")
        )
    ):
        raise ValueError("The first preparation has no settled model receipt")
    return preparation[0]
