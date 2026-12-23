"""Read BuildKit index receipts and pin the mainline integration stack."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

INDEX = re.compile(r"sha256:[0-9a-f]{64}")
PROTECTED_ALIASES = {
    "candidate-capture-egress": "capture-egress-svc",
    "candidate-model-egress": "capture-egress-svc",
    "candidate-flare-renderer": "flare-protected",
    "candidate-flare-control": "flare-control",
    "candidate-flare-control-socket-init": "flare-control",
    "candidate-browser-renderer": "browser-svc",
    "candidate-browser-controller": "browser-svc",
    "candidate-scraper": "scraper-svc",
    "candidate-scraper-ingress": "scraper-svc",
    "candidate-scraper-state-control": "scraper-svc",
    "candidate-scraper-model-control": "scraper-svc",
    "candidate-scraper-socket-init": "scraper-svc",
    "candidate-service-auth-init": "scraper-svc",
}
OVERLAY_ONLY_IMAGES = {"flare-control", "flare-protected"}


def indexes(directory: Path, services: dict[str, str]) -> dict[str, str]:
    result = {}
    for service in services:
        value = (directory / service).read_text(encoding="ascii").strip()
        if not INDEX.fullmatch(value):
            raise ValueError(f"Invalid image receipt for {service}")
        result[service] = value
    return result


def overlay(
    directory: Path, services: dict[str, str], *, protected: bool = False
) -> dict:
    receipts = indexes(directory, services)
    if protected:
        aliases = PROTECTED_ALIASES
    else:
        aliases = {
            service: service
            for service in services
            if service not in OVERLAY_ONLY_IMAGES
        }
        aliases["browser-renderer-svc"] = "browser-svc"
        aliases["service-auth-init"] = "scraper-svc"
        aliases["flare-renderer-svc"] = "flare-protected"
        aliases["flare-control-svc"] = "flare-control"
        aliases["flare-control-socket-init"] = "flare-control"
    return {
        "services": {
            service: {
                "image": f"ghcr.io/groktopus/groktocrawl-{services[build]}@{receipts[build]}"
            }
            for service, build in aliases.items()
        }
    }


if __name__ == "__main__":
    from scripts.promote_release_images import IMAGES

    print(
        json.dumps(
            overlay(Path(sys.argv[1]), IMAGES, protected="--protected" in sys.argv[2:])
        )
    )
