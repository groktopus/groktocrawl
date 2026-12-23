"""Check both Docker Playwright installers without building or downloading."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("service", ["browser-svc", "scraper-svc"])
@pytest.mark.parametrize(
    ("build_arch", "target_arch", "node_options"),
    [
        ("amd64", "arm64", "--jitless"),
        ("arm64", "arm64", "unset"),
        ("amd64", "amd64", "unset"),
        ("arm64", "amd64", "unset"),
    ],
)
def test_playwright_installer_only_disables_jit_on_cross_built_arm64(
    service, build_arch, target_arch, node_options, tmp_path
):
    dockerfile = (ROOT / service / "Dockerfile").read_text()
    instructions = dockerfile.replace("\\\n", " ").splitlines()
    assert {
        "ARG BUILDARCH",
        "ARG TARGETARCH",
        "ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright",
    } <= set(instructions)
    assert not any(
        instruction.startswith("ENV ") and "NODE_OPTIONS" in instruction
        for instruction in instructions
    )
    install = next(
        line.removeprefix("RUN ")
        for line in instructions
        if line.startswith("RUN ") and "python -m playwright install chromium" in line
    )

    fake_python = tmp_path / "python"
    fake_python.write_text(
        '#!/bin/sh\nprintf \'%s %s\\n\' "${NODE_OPTIONS-unset}" "$*"\n'
    )
    fake_python.chmod(0o755)
    check = subprocess.run(
        ["/bin/sh", "-c", install],
        env={"PATH": str(tmp_path), "BUILDARCH": build_arch, "TARGETARCH": target_arch},
        capture_output=True,
        text=True,
        check=True,
    )
    assert check.stdout.splitlines() == [
        f"{node_options} -m playwright install chromium",
        f"{node_options} -m playwright install-deps chromium",
    ]
