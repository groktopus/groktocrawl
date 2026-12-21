"""Read BuildKit index receipts and pin the mainline integration stack."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

INDEX = re.compile(r"sha256:[0-9a-f]{64}")


def indexes(directory: Path, services: dict[str, str]) -> dict[str, str]:
    result = {}
    for service in services:
        value = (directory / service).read_text(encoding="ascii").strip()
        if not INDEX.fullmatch(value):
            raise ValueError(f"Invalid image receipt for {service}")
        result[service] = value
    return result


def overlay(directory: Path, services: dict[str, str]) -> dict:
    receipts = indexes(directory, services)
    return {
        "services": {
            service: {
                "image": f"ghcr.io/groktopus/groktocrawl-{suffix}@{receipts[service]}"
            }
            for service, suffix in services.items()
            if service not in {"capture-egress-svc", "flare-control", "flare-protected"}
        }
    }


if __name__ == "__main__":
    from scripts.promote_release_images import IMAGES

    print(json.dumps(overlay(Path(sys.argv[1]), IMAGES)))
