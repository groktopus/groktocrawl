"""Run the actual database bootstrap shell against disposable files."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from common.portal_credentials import provision_owner

ROOT = Path(__file__).resolve().parents[2]


def test_concurrent_owner_provisioning_and_restart(tmp_path):
    target = tmp_path / "owner"
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(provision_owner, [target] * 8))
    first = target.read_bytes()
    assert len(first) == 64 and not target.stat().st_mode & 0o077
    provision_owner(target)
    assert target.read_bytes() == first
    target.write_bytes(b"broken")
    with pytest.raises(RuntimeError, match="Restore"):
        provision_owner(target)
    assert target.read_bytes() == b"broken"


def bootstrap(root, external=False):
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    command = services["research-postgres"]["command"][0]
    script = command.replace("$$", "$").replace("/run/research-credentials", str(root))
    entry = root / "docker-entrypoint.sh"
    entry.write_text(
        '#!/bin/sh\ntest "$1" = postgres && test -s "$POSTGRES_PASSWORD_FILE"\n'
    )
    entry.chmod(0o700)
    data = root / "data"
    data.mkdir(exist_ok=True)
    return subprocess.run(
        ["/bin/sh", "-ec", script],
        env={
            "PATH": f"{root}:{os.defpath}",
            "OPERATOR_PASSWORD": "provided" if external else "",
            "POSTGRES_PASSWORD_FILE": str(root / "operator"),
            "PGDATA": str(data),
        },
        capture_output=True,
        check=False,
    )


def test_database_restarts_preserve_credentials_and_never_guess(tmp_path):
    assert bootstrap(tmp_path).returncode == 0
    password = tmp_path / "password"
    key = password.read_bytes()
    assert len(key) == 64 and not password.stat().st_mode & 0o077
    (tmp_path / "data/PG_VERSION").write_text("17")
    result = bootstrap(tmp_path)
    assert result.returncode == 0 and password.read_bytes() == key
    assert key not in result.stdout + result.stderr
    password.unlink()
    assert bootstrap(tmp_path).returncode != 0
    assert not password.exists()


def test_operator_file_never_falls_back_to_generated_password(tmp_path):
    assert bootstrap(tmp_path, external=True).returncode != 0
    (tmp_path / "operator").write_text("a" * 64)
    assert bootstrap(tmp_path, external=True).returncode == 0
    assert not (tmp_path / "password").exists()


def test_broken_portal_key_disables_delegation_without_stopping_agent(tmp_path):
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    command = services["agent-svc"]["command"][0]
    start = command.index("if ! python -m common.portal_credentials")
    end = command.index("fi\n", start) + 3
    shell = command[start:end]
    subprocess.run(
        [
            "/bin/sh",
            "-ec",
            "python() { return 1; }\n"
            + shell
            + 'test -z "$PORTAL_RESEARCH_OWNER_TOKEN_FILE"\n'
            + 'test "$FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS" = false',
        ],
        env={"PORTAL_RESEARCH_OWNER_TOKEN_FILE": str(tmp_path / "owner")},
        check=True,
    )
